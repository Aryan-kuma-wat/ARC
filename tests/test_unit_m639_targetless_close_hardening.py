"""
ARC M6.3.9 — Targetless Close Semantic Hardening Tests.

100% offline/mock-first public-pipeline tests verifying:
1. Targetless close ("close", "shut down", "shutdown", "stop") fails closed across empty context,
   stored active_app, last_opened_app, focus-derived active_app, conflicting foreground, missing resolver,
   and resolver exception — with zero AppCloser / WindowCloseAction / Executor calls and zero ContextStore leakage.
2. "close tab" fails closed as unsupported/unaddressable across empty/notepad/chrome/last_opened/missing-resolver/
   resolver-exception/Gemini CLOSE_TAB — with zero AppCloser / WindowCloseAction calls.
3. Preservation of valid explicit app close ("close Notepad", "close Chrome"), contextual window close
   ("close it" after focus, "close this window"), contextual failure zero-fallback, dev freeze BLOCKED precedence,
   allow_close=False enforcement, and HMAC close authorization.
"""

import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from action_registry import ActionRegistry
from actions import WindowCloseAction
from app_resolver import AppResolver
from arc_engine import ArcEngine
from context_resolver import ContextResolver
from gemini_reasoner import GeminiReasoner, parse_and_validate_proposal
from intent_parser import IntentParser
from models import (
    Context,
    ExecutionStatus,
    FailureCategory,
    Intent,
    ProposalStatus,
    ReasoningProposal,
    ResolutionStatus,
    WindowDisplayState,
    WindowInfo,
)
from planner import Planner
from reasoner import BaseReasoner
from window_resolver import MockWindowResolver, WindowResolverError


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _M639SpyResolver(MockWindowResolver):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail_ops = {}

    def _maybe_raise(self, op_name: str):
        exc = self.fail_ops.get(op_name)
        if exc is not None:
            raise exc

    def enumerate_windows(self):
        self._maybe_raise("enumerate_windows")
        return super().enumerate_windows()

    def get_window_by_hwnd(self, hwnd: int):
        self._maybe_raise("get_window_by_hwnd")
        return super().get_window_by_hwnd(hwnd)

    def get_foreground_window(self):
        self._maybe_raise("get_foreground_window")
        return super().get_foreground_window()

    def set_foreground_window(self, hwnd: int) -> bool:
        self.calls.append(("focus", hwnd))
        return super().set_foreground_window(hwnd)

    def minimize_window(self, hwnd: int) -> bool:
        self.calls.append(("minimize", hwnd))
        return super().minimize_window(hwnd)

    def maximize_window(self, hwnd: int) -> bool:
        self.calls.append(("maximize", hwnd))
        return super().maximize_window(hwnd)

    def restore_window(self, hwnd: int) -> bool:
        self.calls.append(("restore", hwnd))
        return super().restore_window(hwnd)

    def close_window(self, hwnd: int) -> bool:
        self.calls.append(("close", hwnd))
        return super().close_window(hwnd)

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        self.calls.append(("move", hwnd, x, y))
        return super().move_window(hwnd, x, y)

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        self.calls.append(("resize", hwnd, width, height))
        return super().resize_window(hwnd, width, height)


class _InjectingReasoner(BaseReasoner):
    def __init__(self, proposal: ReasoningProposal):
        self._proposal = proposal

    def propose(self, request):
        return self._proposal


class TestM639TargetlessCloseHardening(unittest.TestCase):
    """Public-pipeline & boundary tests for targetless close and close-tab hardening."""

    def _make_wr(self, fg_notepad=True):
        wr = _M639SpyResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=fg_notepad, process_name="notepad.exe",
        ))
        wr.add_window(WindowInfo(
            hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=not fg_notepad, process_name="chrome.exe",
        ))
        return wr

    def _assert_zero_side_effects_failed(self, eng, cmd, mock_close, mock_launch, wr=None, snap=None, allow_unsupported=False):
        res = eng.process_command_to_result(cmd)
        self.assertEqual(res.status, ExecutionStatus.FAILED, f"{cmd!r} -> {res.status}: {res.message}")
        self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertEqual(res.action_results, [])
        if allow_unsupported:
            self.assertIn("unsupported", res.message.lower())
        else:
            self.assertIn("missing close target", res.message.lower())

        msg = eng.process_command(cmd)
        if allow_unsupported:
            self.assertIn("unsupported", msg.lower())
        else:
            self.assertIn("missing close target", msg.lower())

        mock_close.assert_not_called()
        mock_launch.assert_not_called()
        if wr is not None:
            self.assertEqual(wr.calls, [])
        if snap is not None:
            ctx = eng.context_store.get_context()
            self.assertEqual(
                (ctx.active_app, ctx.last_opened_app, ctx.active_app_from_focus),
                snap,
            )

    def test_01_targetless_close_commands_fail_closed_across_all_context_and_resolver_states(self):
        cases = (
            ("empty_context", None, None, False, True, None),
            ("active_app_notepad", "notepad", None, False, True, None),
            ("last_opened_notepad", None, "notepad", False, True, None),
            ("after_arc_focus_notepad", "notepad", None, True, True, None),
            ("chrome_fg_notepad_ctx", "notepad", None, False, False, None),
            ("missing_resolver", "notepad", "notepad", False, True, "no_wr"),
            ("resolver_exception", "notepad", None, False, True, "exc"),
        )
        for label, act_app, last_app, from_focus, fg_np, wr_mode in cases:
            for cmd in ("close", "shut down", "shutdown", "stop"):
                with self.subTest(case=label, cmd=cmd), \
                     patch.dict(os.environ, _clean_env(), clear=True), \
                     patch("app_closer.AppCloser.close_app") as mock_close, \
                     patch("executor.Executor.execute_app") as mock_launch:
                    wr = None if wr_mode == "no_wr" else self._make_wr(fg_notepad=fg_np)
                    if wr_mode == "exc" and wr is not None:
                        wr.fail_ops["get_foreground_window"] = WindowResolverError("boom")
                    eng = ArcEngine(window_resolver=wr, allow_close=True, allow_focus=True)
                    eng.state = ArcEngine.STATE_ACTIVE
                    ctx = eng.context_store._context
                    ctx.active_app = act_app
                    ctx.last_opened_app = last_app
                    ctx.active_app_from_focus = from_focus
                    snap = (ctx.active_app, ctx.last_opened_app, ctx.active_app_from_focus)

                    self._assert_zero_side_effects_failed(eng, cmd, mock_close, mock_launch, wr=wr, snap=snap)

    def test_02_no_active_window_default_synthesized_in_registry_context_or_planner(self):
        reg = ActionRegistry()
        cr = ContextResolver()
        planner = Planner(window_resolver=self._make_wr())

        for g in ("CLOSE", "CLOSE_APP", "CLOSE_TAB"):
            self.assertEqual(reg.create_action(Intent(goal=g, entities={})), [])
            _, res = cr.resolve(Intent(goal=g, entities={}), Context(active_app="notepad", last_opened_app="chrome"))
            self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
            plan = planner.create_plan(Intent(goal=g, entities={}))
            self.assertFalse(plan.is_valid)
            self.assertEqual(plan.actions, [])

        # Even injected targetless CLOSE or CLOSE_TAB proposal fails before Planner/ExecutionEngine
        wr = self._make_wr()
        for prop_goal, raw_cmd in (("CLOSE", "close"), ("CLOSE_TAB", "close tab")):
            with patch.dict(os.environ, _clean_env(), clear=True), \
                 patch("app_closer.AppCloser.close_app") as mock_close:
                eng = ArcEngine(
                    reasoner=_InjectingReasoner(ReasoningProposal(
                        status=ProposalStatus.PROPOSED,
                        proposed_intents=[Intent(goal=prop_goal, entities={})],
                    )),
                    window_resolver=wr,
                    allow_close=True,
                )
                eng.state = ArcEngine.STATE_ACTIVE
                eng.context_store._context.active_app = "notepad"
                res = eng.process_command_to_result(raw_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertEqual(wr.calls, [])
                mock_close.assert_not_called()

    def test_03_close_tab_fails_closed_as_unsupported_across_all_contexts_and_gemini(self):
        # Schema validator rejects Gemini CLOSE_TAB proposal
        prop = parse_and_validate_proposal(json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_TAB", "entities": {}}],
        }))
        self.assertEqual(prop.status, ProposalStatus.INVALID)

        tab_cases = (
            ("empty_context", None, None, "wr"),
            ("active_app_notepad", "notepad", None, "wr"),
            ("active_app_chrome", "chrome", None, "wr"),
            ("last_opened_chrome", None, "chrome", "wr"),
            ("missing_resolver", "chrome", "chrome", "no_wr"),
            ("resolver_exception", "chrome", None, "exc"),
        )
        for label, act_app, last_app, wr_mode in tab_cases:
            with self.subTest(case=label), \
                 patch.dict(os.environ, _clean_env(), clear=True), \
                 patch("app_closer.AppCloser.close_app") as mock_close, \
                 patch("executor.Executor.execute_app") as mock_launch:
                wr = None if wr_mode == "no_wr" else self._make_wr(fg_notepad=False)
                if wr_mode == "exc" and wr is not None:
                    wr.fail_ops["get_foreground_window"] = OSError("boom")
                eng = ArcEngine(window_resolver=wr, allow_close=True)
                eng.state = ArcEngine.STATE_ACTIVE
                ctx = eng.context_store._context
                ctx.active_app = act_app
                ctx.last_opened_app = last_app
                snap = (ctx.active_app, ctx.last_opened_app, ctx.active_app_from_focus)

                self._assert_zero_side_effects_failed(
                    eng, "close tab", mock_close, mock_launch, wr=wr, snap=snap, allow_unsupported=True
                )
                if wr is not None:
                    # Entire browser window stayed open
                    self.assertIsNotNone(wr.get_window_by_hwnd(102))

        # Direct Gemini CLOSE_TAB injection against ArcEngine fails closed
        wr2 = self._make_wr(fg_notepad=False)
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_close:
            eng2 = ArcEngine(
                reasoner=_InjectingReasoner(ReasoningProposal(
                    status=ProposalStatus.PROPOSED,
                    proposed_intents=[Intent(goal="CLOSE_TAB", entities={"target": "chrome"})],
                )),
                window_resolver=wr2,
                allow_close=True,
            )
            herm_res_tab = AppResolver(
                trusted_roots=(),
                app_index={},
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            eng2.app_resolver = herm_res_tab
            eng2.planner.app_resolver = herm_res_tab
            eng2.state = ArcEngine.STATE_ACTIVE
            res2 = eng2.process_command_to_result("get rid of that tab")
            self.assertEqual(res2.status, ExecutionStatus.FAILED)
            self.assertIn("unsupported", res2.message.lower())
            self.assertEqual(wr2.calls, [])
            mock_close.assert_not_called()

    def test_04_preserve_valid_explicit_app_and_contextual_window_close(self):
        wr = self._make_wr(fg_notepad=False)
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed app")) as mock_close, \
             patch("observer.Observer.is_process_running", return_value=False):
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE

            self.assertEqual(eng.process_command_to_result("close Notepad").status, ExecutionStatus.SUCCESS)
            self.assertEqual(eng.process_command_to_result("close Chrome").status, ExecutionStatus.SUCCESS)
            self.assertEqual([c[0][0] for c in mock_close.call_args_list], ["notepad", "chrome"])
            mock_close.reset_mock()

            # Focus Notepad -> "close it" closes HWND 101 via WindowCloseAction
            self.assertEqual(eng.process_command_to_result("focus Notepad").status, ExecutionStatus.SUCCESS)
            wr.calls.clear()
            self.assertEqual(eng.process_command_to_result("close it").status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("close", 101)])
            mock_close.assert_not_called()

            # "close this window" closes Chrome foreground HWND 102
            wr.set_foreground_hwnd(102)
            wr.calls.clear()
            self.assertEqual(eng.process_command_to_result("close this window").status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("close", 102)])
            mock_close.assert_not_called()

            # Contextual failure never falls back to AppCloser
            eng.context_store._context.active_app = "notepad"
            res_fail = eng.process_command_to_result("close this window")
            self.assertEqual(res_fail.status, ExecutionStatus.FAILED)
            mock_close.assert_not_called()

    def test_05_dev_freeze_allow_close_and_hmac_boundaries_preserved(self):
        wr = self._make_wr()
        # 1. ANTIGRAVITY_AGENT freeze takes precedence -> BLOCKED
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}), \
             patch("app_closer.AppCloser.close_app") as mock_close:
            eng_frz = ArcEngine(window_resolver=wr, allow_close=True)
            eng_frz.state = ArcEngine.STATE_ACTIVE
            for cmd in ("close", "shut down", "shutdown", "stop", "close tab", "close Notepad", "close it"):
                r = eng_frz.process_command_to_result(cmd)
                self.assertEqual(r.status, ExecutionStatus.BLOCKED, cmd)
                self.assertEqual(r.failure_category, FailureCategory.SAFETY_BLOCKED)
            mock_close.assert_not_called()
            self.assertEqual(wr.calls, [])

        # 2. allow_close=False remains enforced for close Notepad & close it
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_close:
            eng_deny = ArcEngine(window_resolver=wr)
            eng_deny.state = ArcEngine.STATE_ACTIVE
            for cmd in ("close Notepad", "close it"):
                r = eng_deny.process_command_to_result(cmd)
                self.assertEqual(r.status, ExecutionStatus.FAILED)
                self.assertIn("not authorized", r.message.lower())
            mock_close.assert_not_called()
            self.assertEqual(wr.calls, [])

        # 3. Direct WindowCloseAction HMAC grant requirement intact
        with patch.dict(os.environ, _clean_env(), clear=True):
            wc = WindowCloseAction(target="Untitled - Notepad", window_resolver=wr, match_mode="title")
            self.assertTrue(wc.validate()[0])
            ok_d, _, data_d = wc.execute()
            self.assertFalse(ok_d)
            self.assertEqual(data_d.get("status"), "AUTHORIZATION_REQUIRED")
            self.assertEqual(wr.calls, [])


if __name__ == "__main__":
    unittest.main()
