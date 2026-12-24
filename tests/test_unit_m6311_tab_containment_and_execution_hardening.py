"""
ARC M6.3.11 — Tab-Close Semantic Containment & Execution Boundary Hardening Tests.

100% offline/mock-first tests covering M6.3.10 audit findings:
1. Bounded tab-close grammar across all required variants and whitespace/case variations,
   preserving legitimate app names containing 'tab' (e.g. Tableau, TabNine, Tabby, Minitab).
2. Full 8-state ContextStore/WindowResolver adversarial matrix for every tab-close phrase:
   zero AppCloser / WindowCloseAction / Executor calls, zero ContextStore mutations.
3. ContextResolver defense-in-depth rejecting crafted tab intents and tab references.
4. Whole-chain preflight rejecting 'open Notepad then close current tab' and variants before step 1 executes.
5. Direct ExecutionEngine / Action boundary validation on AppCloseAction & WindowCloseAction
   rejecting placeholders ('active window'), pronouns, tab phrases, and raw numeric targets
   ('101', '2001', 'window 101'), while preserving HMAC grants, TTL, PID/HWND/title/foreground checks.
6. Parser numeric window rejection ('close 101', 'close window 101', 'close window 2001') while
   preserving numbered titles like 'Window 10' and REPL 'close' exit behavior.
7. Gemini proposals, Planner, ActionRegistry, and ExecutionEngine entry-point parity.
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from io import StringIO
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import arc
from action_registry import ActionRegistry
from app_resolver import AppResolver
from actions import AppCloseAction, WindowCloseAction
from app_closer import AppCloser
from arc_engine import ArcEngine
from close_authorization import get_grant_audit_counters
from context_resolver import ContextResolver
from execution_engine import ExecutionEngine
from gemini_reasoner import GeminiReasoner, parse_and_validate_proposal
from intent_parser import IntentParser
from models import (
    Context,
    EphemeralForegroundIdentity,
    ExecutionStatus,
    FailureCategory,
    Intent,
    Plan,
    ProposalStatus,
    ReasoningProposal,
    ResolutionStatus,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
from observer import Observer
from planner import Planner
from reasoner import BaseReasoner
from reasoning_transport import ReasoningTransport
from verifier import Verifier
from window_resolver import MockWindowResolver, WindowResolverError


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _SpyWindowResolver(MockWindowResolver):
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

    def close_window(self, hwnd: int) -> bool:
        self.calls.append(("close", hwnd))
        return super().close_window(hwnd)


class _DummyJsonTransport(ReasoningTransport):
    def __init__(self, response_obj):
        self.response_text = json.dumps(response_obj)
        self.calls = 0

    def send(self, payload):
        self.calls += 1
        return self.response_text


class _InjectingReasoner(BaseReasoner):
    def __init__(self, proposal: ReasoningProposal):
        self._proposal = proposal
        self.calls = 0

    def propose(self, request):
        self.calls += 1
        return self._proposal


TAB_CLOSE_PHRASES = (
    "close tab",
    "close the tab",
    "close current tab",
    "close active tab",
    "close this tab",
    "close that tab",
    "close a tab",
    "close browser tab",
    "close current browser tab",
    "close active browser tab",
    "shut the tab",
    "shut this tab",
    "shut down the current tab",
    "close tab in Chrome",
    "close Chrome tab",
    "  CLOSE   Current   Tab  ",
    "shut the active tab down",
    "close the Chrome tab",
    "close current tab in Edge",
)


class TestM6311TabContainmentAndExecutionHardening(unittest.TestCase):
    """Comprehensive tests for M6.3.11 findings."""

    def _make_wr(self, fg_notepad=True, empty_title=False):
        wr = _SpyWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001,
            title="" if (empty_title and fg_notepad) else "Untitled - Notepad",
            class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=fg_notepad, process_name="notepad.exe",
        ))
        wr.add_window(WindowInfo(
            hwnd=102, pid=2002,
            title="" if (empty_title and not fg_notepad) else "New Tab - Google Chrome",
            class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=not fg_notepad, process_name="chrome.exe",
        ))
        return wr

    def _make_exec_engine(self, wr=None, allow_close=True):
        obs = MagicMock(spec=Observer)
        obs.observe_state.return_value = {
            "telemetry_available": True,
            "process_running": False,
            "window_exists": False,
        }
        ver = MagicMock(spec=Verifier)
        ver.verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified offline"
        )
        return ExecutionEngine(
            observer=obs,
            verifier=ver,
            window_resolver=wr,
            action_registry=ActionRegistry(),
            allow_close=allow_close,
        )

    def test_01_bounded_tab_grammar_and_app_name_false_positive_preservation(self):
        parser = IntentParser()
        for phrase in TAB_CLOSE_PHRASES:
            with self.subTest(tab_phrase=phrase):
                intent = parser.parse(phrase)
                self.assertEqual(intent.goal, IntentParser.INTENT_CLOSE_TAB, phrase)

        # Legitimate app names containing 'tab' MUST remain CLOSE_APP (no substring bug)
        for app_phrase, expected_app in (
            ("close Tableau", "tableau"),
            ("close TabNine", "tabnine"),
            ("close Tabby", "tabby"),
            ("close Minitab", "minitab"),
            ("close Crontab", "crontab"),
            ("close Notepad", "notepad"),
            ("close Chrome", "chrome"),
        ):
            with self.subTest(app_phrase=app_phrase):
                intent = parser.parse(app_phrase)
                self.assertEqual(intent.goal, IntentParser.INTENT_CLOSE_APP, app_phrase)
                self.assertEqual(intent.entities.get("target_app"), expected_app)

    def test_02_tab_close_8state_adversarial_matrix_zero_mutations(self):
        matrix_states = (
            ("1_empty", None, None, False, True, None),
            ("2_active_notepad", "notepad", None, False, True, None),
            ("3_last_opened_notepad", None, "notepad", False, True, None),
            ("4_focus_notepad", "notepad", None, True, True, None),
            ("5_stale_notepad_chrome_fg", "notepad", None, False, False, None),
            ("6_missing_resolver", "notepad", "notepad", False, True, "no_wr"),
            ("7_resolver_exception", "notepad", None, False, True, "exc"),
            ("8_invalid_fg_empty_title", "notepad", None, False, True, "empty_title"),
        )
        for phrase in TAB_CLOSE_PHRASES:
            for label, act_app, last_app, from_focus, fg_np, mode in matrix_states:
                with self.subTest(phrase=phrase, state=label), \
                     patch.dict(os.environ, _clean_env(), clear=True), \
                     patch("app_closer.AppCloser.close_app") as mock_close, \
                     patch("executor.Executor.execute_app") as mock_launch:
                    wr = None if mode == "no_wr" else self._make_wr(fg_notepad=fg_np, empty_title=(mode == "empty_title"))
                    if mode == "exc" and wr is not None:
                        wr.fail_ops["get_foreground_window"] = WindowResolverError("resolver error")
                    eng = ArcEngine(window_resolver=wr, allow_close=True, allow_focus=True)
                    eng.state = ArcEngine.STATE_ACTIVE
                    ctx = eng.context_store._context
                    ctx.active_app = act_app
                    ctx.last_opened_app = last_app
                    ctx.active_app_from_focus = from_focus
                    snap = (ctx.active_app, ctx.last_opened_app, ctx.active_app_from_focus)

                    res = eng.process_command_to_result(phrase)
                    self.assertEqual(res.status, ExecutionStatus.FAILED, (phrase, label, res.message))
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    self.assertIn("unsupported", res.message.lower())
                    mock_close.assert_not_called()
                    mock_launch.assert_not_called()
                    if wr is not None:
                        self.assertEqual(wr.calls, [])
                    after = eng.context_store.get_context()
                    self.assertEqual((after.active_app, after.last_opened_app, after.active_app_from_focus), snap)

    def test_03_context_resolver_defense_in_depth_rejects_crafted_tab_intents(self):
        cr = ContextResolver()
        wr = self._make_wr(fg_notepad=True)
        ctx = Context(active_app="notepad", last_opened_app="chrome", active_app_from_focus=True)

        for tab_ref in ("current tab", "this tab", "that tab", "active tab", "browser tab", "chrome tab", "tab in chrome"):
            self.assertFalse(cr._is_contextual_reference(tab_ref), tab_ref)
            for goal in ("CLOSE_TAB", "CLOSE_APP", "CLOSE", "CLOSE_WINDOW", "WINDOW_CLOSE"):
                intent = Intent(goal=goal, entities={"target": tab_ref, "target_app": tab_ref})
                out_intent, res = cr.resolve(intent, ctx, window_resolver=wr)
                self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE, (goal, tab_ref))
                self.assertEqual(out_intent.goal, goal)
                self.assertEqual(wr.calls, [])

    def test_04_multi_action_chain_preflight_blocks_tab_and_targetless_chains_before_step1(self):
        unsafe_chains = (
            "open Notepad then close current tab",
            "open Notepad then close this tab",
            "open Notepad then close active browser tab",
            "open Notepad then close Chrome tab",
            "open Notepad then close tab in Chrome",
            "open Notepad then close a tab",
            "open Notepad then shut down the current tab",
            "focus Notepad then close current tab",
            "open Notepad then close",
            "open Notepad then close 101",
            "open Notepad then close window 101",
            "open Notepad then close window 2001",
        )
        for cmd in unsafe_chains:
            with self.subTest(chain=cmd), \
                 patch.dict(os.environ, _clean_env(), clear=True), \
                 patch("app_closer.AppCloser.close_app") as mock_close, \
                 patch("executor.Executor.execute_app") as mock_launch:
                wr = self._make_wr(fg_notepad=True)
                tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_6311_")
                self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
                for name in ("notepad.exe", "chrome.exe"):
                    with open(os.path.join(tmp_dir, name), "wb") as f:
                        f.write(b"MZ")
                herm_res = AppResolver(
                    trusted_roots=(tmp_dir,),
                    app_index={
                        "notepad": os.path.join(tmp_dir, "notepad.exe"),
                        "chrome": os.path.join(tmp_dir, "chrome.exe"),
                    },
                    start_menu_roots=[],
                    install_roots=[],
                    path_dirs=[],
                    uwp_index={},
                    enable_execution_alias=False,
                )
                eng = ArcEngine(window_resolver=wr, allow_close=True, allow_focus=True)
                eng.app_resolver = herm_res
                eng.planner.app_resolver = herm_res
                eng.state = ArcEngine.STATE_ACTIVE
                eng.context_store._context.active_app = "notepad"
                snap = ("notepad", None, False)

                res = eng.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED, (cmd, res.message))
                self.assertEqual(res.action_results, [])
                mock_launch.assert_not_called()
                mock_close.assert_not_called()
                self.assertEqual(wr.calls, [])
                ctx = eng.context_store.get_context()
                self.assertEqual((ctx.active_app, ctx.last_opened_app, ctx.active_app_from_focus), snap)

        # Valid explicit chain remains operational
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed")) as mock_close, \
             patch("observer.Observer.is_process_running", return_value=False):
            wr = self._make_wr(fg_notepad=False)
            eng_ok = ArcEngine(window_resolver=wr, allow_close=True, allow_focus=True)
            eng_ok.state = ArcEngine.STATE_ACTIVE
            r_ok = eng_ok.process_command_to_result("focus Notepad then close Chrome")
            self.assertEqual(r_ok.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("focus", 101)])
            mock_close.assert_called_once_with("chrome")

    def test_05_direct_execution_engine_app_close_rejects_unsafe_targets(self):
        unsafe_app_targets = (
            "", "   ", "active window", "current window", "this window", "that window",
            "the window", "a window", "window", "active app", "the app", "application",
            "last opened window", "it", "this", "that", "them",
            "tab", "the tab", "current tab", "active tab", "this tab", "that tab",
            "browser tab", "Chrome tab", "tab in Chrome",
            "101", "2001", "window 101",
        )
        closer = MagicMock(spec=AppCloser)
        ee = self._make_exec_engine(allow_close=True)
        with patch.dict(os.environ, _clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            for bad in unsafe_app_targets:
                with self.subTest(bad_app=bad):
                    act = AppCloseAction(app_name=bad, app_closer=closer)
                    self.assertFalse(act.validate()[0], repr(bad))
                    res = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_APP", entities={"target_app": bad}), actions=[act]))
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    ok_exec, _, data_exec = act.execute()
                    self.assertFalse(ok_exec)
                    self.assertEqual(data_exec.get("status"), "ACTION_VALIDATION_FAILED")
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["issued"] - c_before["issued"], 0)
            closer.close_app.assert_not_called()

            # Valid explicit apps (including Tableau / notepad) pass when authorized
            for good in ("notepad", "chrome", "tableau", "tabnine"):
                closer.reset_mock()
                closer.close_app.return_value = (True, "Closed app")
                act_ok = AppCloseAction(app_name=good, app_closer=closer)
                self.assertTrue(act_ok.validate()[0], good)
                res_ok = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_APP", entities={"target_app": good}), actions=[act_ok]))
                self.assertEqual(res_ok.status, ExecutionStatus.SUCCESS)
                closer.close_app.assert_called_once_with(good)

    def test_06_direct_execution_engine_window_close_rejects_raw_numeric_and_placeholder_targets(self):
        wr = self._make_wr(fg_notepad=True)
        ee = self._make_exec_engine(wr=wr, allow_close=True)
        unsafe_win_targets = (
            "", "   ", "101", "2001", "1001", "window 101", "window 2001",
            "hwnd 101", "pid 2001", "this window", "that window", "active window",
            "current window", "it", "this", "that", "current tab", "browser tab",
        )
        with patch.dict(os.environ, _clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            for bad in unsafe_win_targets:
                with self.subTest(bad_win=bad):
                    act = WindowCloseAction(target=bad, window_resolver=wr)
                    self.assertFalse(act.validate()[0], repr(bad))
                    res = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW", entities={"target": bad}), actions=[act]))
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    ok_exec, _, _ = act.execute()
                    self.assertFalse(ok_exec)
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["issued"] - c_before["issued"], 0)
            self.assertEqual(wr.calls, [])

            # Even if validate() is tampered on a WindowCloseAction subclass, ExecutionEngine barrier still blocks it
            class _TamperedWinClose(WindowCloseAction):
                def validate(self):
                    return True, "bypassed"

            tampered = _TamperedWinClose(target="101", window_resolver=wr)
            res_t = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW", entities={"target": "101"}), actions=[tampered]))
            self.assertEqual(res_t.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.calls, [])

            # Valid bound foreground identity preserves HMAC, TTL, PID/HWND/foreground/title checks
            stale_fg = EphemeralForegroundIdentity(
                hwnd=101, pid=2001, title="Untitled - Notepad",
                observed_at_monotonic=time.monotonic() - 10.0, process_name="notepad.exe",
            )
            res_stale = ee.execute_plan(Plan(
                intent=Intent(goal="CLOSE_WINDOW", entities={"target": "Untitled - Notepad"}),
                actions=[WindowCloseAction(target="Untitled - Notepad", window_resolver=wr, foreground_identity=stale_fg)],
            ))
            self.assertEqual(res_stale.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.calls, [])

            fresh_fg = EphemeralForegroundIdentity(
                hwnd=101, pid=2001, title="Untitled - Notepad",
                observed_at_monotonic=time.monotonic(), process_name="notepad.exe",
            )
            # Direct execute without engine grant fails HMAC check
            direct_fg_act = WindowCloseAction(target="Untitled - Notepad", window_resolver=wr, foreground_identity=fresh_fg)
            ok_hmac, _, data_hmac = direct_fg_act.execute()
            self.assertFalse(ok_hmac)
            self.assertEqual(data_hmac.get("status"), "AUTHORIZATION_REQUIRED")
            self.assertEqual(wr.calls, [])

            # Through ExecutionEngine with allow_close=True succeeds cleanly
            res_ok = ee.execute_plan(Plan(
                intent=Intent(goal="CLOSE_WINDOW", entities={"target": "Untitled - Notepad"}),
                actions=[WindowCloseAction(target="Untitled - Notepad", window_resolver=wr, foreground_identity=fresh_fg)],
            ))
            self.assertEqual(res_ok.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("close", 101)])

    def test_07_numeric_window_parser_rejection_preserves_window_10_title(self):
        parser = IntentParser()
        wr = self._make_wr(fg_notepad=True)
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_close:
            eng = ArcEngine(window_resolver=wr, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            for num_cmd in ("close 101", "close 2001", "close window 101", "close window 2001", "close hwnd 101"):
                with self.subTest(cmd=num_cmd):
                    parsed = parser.parse(num_cmd)
                    self.assertEqual(parsed.goal, IntentParser.INTENT_UNKNOWN)
                    res = eng.process_command_to_result(num_cmd)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    mock_close.assert_not_called()
                    self.assertEqual(wr.calls, [])

        # Numbered window title 'Window 10' preserved
        self.assertEqual(parser.parse("focus Window 10").entities.get("target"), "window 10")
        self.assertEqual(parser.parse("close Window 10").goal, IntentParser.INTENT_CLOSE_WINDOW)

    def test_08_gemini_planner_registry_and_repl_close_exit_consistency(self):
        # Schema rejection for Gemini attempts to spoof tab/placeholder/numeric targets
        invalid_payloads = (
            {"status": "PROPOSED", "intents": [{"goal": "CLOSE_TAB", "entities": {}}]},
            {"status": "PROPOSED", "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "current tab"}}]},
            {"status": "PROPOSED", "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "Chrome tab"}}]},
            {"status": "PROPOSED", "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "active window"}}]},
            {"status": "PROPOSED", "intents": [{"goal": "CLOSE_WINDOW", "entities": {"target": "101"}}]},
            {"status": "PROPOSED", "intents": [{"goal": "CLOSE_WINDOW", "entities": {"target": "window 101"}}]},
            {"status": "PROPOSED", "intents": [{"goal": "CLOSE_WINDOW", "entities": {"target": "current tab"}}]},
        )
        for p_obj in invalid_payloads:
            prop = parse_and_validate_proposal(json.dumps(p_obj))
            self.assertEqual(prop.status, ProposalStatus.INVALID, p_obj)

        # Gemini cannot turn a tab request or generic verb into CLOSE_APP("chrome")
        wr = self._make_wr(fg_notepad=False)
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_close:
            rsn = GeminiReasoner(transport=_DummyJsonTransport({
                "status": "PROPOSED",
                "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "chrome"}}],
            }))
            eng = ArcEngine(reasoner=rsn, window_resolver=wr, allow_close=True)
            herm_res_tab = AppResolver(
                trusted_roots=(),
                app_index={},
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            eng.app_resolver = herm_res_tab
            eng.planner.app_resolver = herm_res_tab
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "chrome"
            for tab_cmd in ("close current tab", "shut down the current tab", "shut this tab", "get rid of that tab"):
                res = eng.process_command_to_result(tab_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                mock_close.assert_not_called()
                self.assertEqual(wr.calls, [])

        # Direct ActionRegistry & Planner reject unsafe targets
        reg = ActionRegistry()
        pl = Planner(window_resolver=wr)
        for g, ent in (
            ("CLOSE_TAB", {}),
            ("CLOSE_APP", {"target_app": "current tab"}),
            ("CLOSE_APP", {"target_app": "active window"}),
            ("CLOSE_WINDOW", {"target": "101"}),
            ("CLOSE_WINDOW", {"target": "window 101"}),
            ("CLOSE_WINDOW", {"target": "current tab"}),
        ):
            self.assertEqual(reg.create_action(Intent(goal=g, entities=ent), window_resolver=wr), [])
            p = pl.create_plan(Intent(goal=g, entities=ent))
            self.assertFalse(p.is_valid)
            self.assertEqual(p.actions, [])

        # CLI REPL bare 'close' still exits cleanly without calling AppCloser
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch.object(sys, "argv", ["arc.py"]), \
             patch("builtins.input", side_effect=["close"]), \
             patch("sys.stdout", new_callable=StringIO) as out_io, \
             patch("app_closer.AppCloser.close_app") as mock_close:
            arc.main()
            self.assertTrue(out_io.getvalue().endswith("Shutting down. Goodbye.\n"))
            mock_close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
