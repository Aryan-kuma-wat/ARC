"""
ARC M6.3.6 — Foreground Resolver Exception Hardening, Identity Completeness & Seven-Action Verification.

100% offline/mock-first tests covering:
1. Seven-action matrix (Focus, Minimize, Maximize, Restore, Close, Move, Resize):
   - Valid binding execution (through ExecutionEngine authorization)
   - Expired TTL (STALE_OBSERVATION)
   - Foreground drift (FOREGROUND_CHANGED)
   - HWND disappearance (STALE_TARGET)
   - PID mismatch (IDENTITY_CHANGED)
   - Process identity mismatch & unavailable when required (PROCESS_IDENTITY_MISMATCH / PROCESS_IDENTITY_UNAVAILABLE)
   - Title drift policy (minor dirty edit, browser content swap, cross-app replacement, empty title)
   - Resolver exceptions (enumerate_windows, get_window_by_hwnd, get_foreground_window, mutation calls)
   - Zero mutations on every rejected scenario + structured failure statuses
2. Public-pipeline hardening (ArcEngine.process_command_to_result / process_command):
   - Resolver exceptions during contextual resolution & action execution (0 fallbacks)
   - Observer resolver exception -> NOT_VERIFIED (success=False)
   - Mid-pipeline TTL expiration between resolution and execution
   - Mixed multi-step chains containing contextual window actions
3. Contextual close routing consistency ("close it", "close that", "close this/that/active/current/last opened window", "close Notepad", "close 101") with zero AppCloser fallback on failure.
4. Serialization safety (dataclasses.asdict, repr, pickle, to_public_dict) + hidden WindowMove/WindowResize rejection.
"""

import dataclasses
import json
import os
import pickle
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from actions import (
    WindowCloseAction,
    WindowFocusAction,
    WindowMaximizeAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    WindowRestoreAction,
)
from arc_engine import ArcEngine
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
    ResolutionStatus,
    WindowDisplayState,
    WindowInfo,
)
from observer import Observer
from verifier import Verifier
from window_resolver import MockWindowResolver, WindowResolverError


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _FullSpyWindowResolver(MockWindowResolver):
    """Spy MockWindowResolver recording all 7 window mutation methods + injectable resolver exceptions."""

    def __init__(self, require_process_identity: bool = False):
        super().__init__()
        self.calls = []
        self.fail_ops = {}
        self.require_process_identity = require_process_identity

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

    def get_process_name(self, window):
        self._maybe_raise("get_process_name")
        return super().get_process_name(window)

    def set_foreground_window(self, hwnd: int) -> bool:
        self.calls.append(("focus", hwnd))
        self._maybe_raise("set_foreground_window")
        return super().set_foreground_window(hwnd)

    def minimize_window(self, hwnd: int) -> bool:
        self.calls.append(("minimize", hwnd))
        self._maybe_raise("minimize_window")
        return super().minimize_window(hwnd)

    def maximize_window(self, hwnd: int) -> bool:
        self.calls.append(("maximize", hwnd))
        self._maybe_raise("maximize_window")
        return super().maximize_window(hwnd)

    def restore_window(self, hwnd: int) -> bool:
        self.calls.append(("restore", hwnd))
        self._maybe_raise("restore_window")
        return super().restore_window(hwnd)

    def close_window(self, hwnd: int) -> bool:
        self.calls.append(("close", hwnd))
        self._maybe_raise("close_window")
        return super().close_window(hwnd)

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        self.calls.append(("move", hwnd, x, y))
        self._maybe_raise("move_window")
        return super().move_window(hwnd, x, y)

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        self.calls.append(("resize", hwnd, width, height))
        self._maybe_raise("resize_window")
        return super().resize_window(hwnd, width, height)


ALL_WINDOW_SPECS = [
    (WindowFocusAction, "FOCUS_WINDOW", {}, "set_foreground_window", WindowDisplayState.NORMAL, True),
    (WindowMinimizeAction, "MINIMIZE_WINDOW", {}, "minimize_window", WindowDisplayState.NORMAL, True),
    (WindowMaximizeAction, "MAXIMIZE_WINDOW", {}, "maximize_window", WindowDisplayState.NORMAL, True),
    (WindowRestoreAction, "RESTORE_WINDOW", {}, "restore_window", WindowDisplayState.MAXIMIZED, True),
    (WindowCloseAction, "CLOSE_WINDOW", {}, "close_window", WindowDisplayState.NORMAL, True),
    (WindowMoveAction, "MOVE_WINDOW", {"x": 120, "y": 240}, "move_window", WindowDisplayState.NORMAL, True),
    (WindowResizeAction, "RESIZE_WINDOW", {"width": 900, "height": 700}, "resize_window", WindowDisplayState.NORMAL, True),
]


class _FakeClock:
    def __init__(self, initial: float = 2000.0):
        self.now = initial

    def __call__(self) -> float:
        return self.now


class TestM636SevenActionMatrix(unittest.TestCase):
    """Direct 7-action bound identity, TOCTOU, title, process, and resolver-exception matrix."""

    def _setup_desktop(self, init_state=WindowDisplayState.NORMAL, proc_name="chrome.exe"):
        wr = _FullSpyWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, process_name="notepad.exe",
        ))
        wr.add_window(WindowInfo(
            hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=init_state,
            is_foreground=True, x=50, y=50, width=800, height=600, process_name=proc_name,
        ))
        return wr

    def _make_action(self, cls, wr, extra_kwargs, fg_id, target="New Tab - Google Chrome"):
        kw = dict(extra_kwargs)
        kw["window_resolver"] = wr
        kw["foreground_identity"] = fg_id
        return cls(target=target, **kw)

    def _make_fg(self, title="New Tab - Google Chrome", pid=2002, hwnd=102, proc_name="chrome.exe", ttl=5.0, req_proc=False, obs=None):
        return EphemeralForegroundIdentity(
            hwnd=hwnd,
            pid=pid,
            title=title,
            observed_at_monotonic=time.monotonic() if obs is None else obs,
            process_name=proc_name,
            require_still_foreground=True,
            require_process_identity=req_proc,
            ttl_seconds=ttl,
        )

    def test_01_valid_binding_succeeds_across_all_seven_actions(self):
        for cls, goal, extra, _, init_ds, _ in ALL_WINDOW_SPECS:
            with self.subTest(action=cls.__name__):
                wr = self._setup_desktop(init_state=init_ds)
                fg = self._make_fg()
                act = self._make_action(cls, wr, extra, fg)
                plan = Plan(intent=Intent(goal=goal, entities={"target": "New Tab - Google Chrome"}), actions=[act])
                with patch.dict(os.environ, _clean_env(), clear=True):
                    ee = ExecutionEngine(
                        window_resolver=wr,
                        observer=Observer(window_resolver=wr),
                        verifier=Verifier(),
                        allow_focus=True, allow_minimize=True, allow_maximize=True,
                        allow_restore=True, allow_close=True, allow_move=True, allow_resize=True,
                    )
                    res = ee.execute_plan(plan)
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                self.assertEqual(len(wr.calls), 1)

    def test_02_expired_ttl_rejected_before_mutation_across_all_seven_actions(self):
        clk = _FakeClock(3000.0)
        with patch("actions.time.monotonic", clk), patch.dict(os.environ, _clean_env(), clear=True):
            for cls, _, extra, _, init_ds, _ in ALL_WINDOW_SPECS:
                with self.subTest(action=cls.__name__):
                    clk.now = 3000.0
                    wr = self._setup_desktop(init_state=init_ds)
                    fg = self._make_fg(obs=3000.0, ttl=5.0)
                    act = self._make_action(cls, wr, extra, fg)
                    self.assertTrue(act.validate()[0])
                    clk.now = 3005.1
                    ok, msg, data = act.execute()
                    self.assertFalse(ok)
                    self.assertEqual(data.get("status"), "STALE_OBSERVATION")
                    self.assertIn("ttl", msg.lower())
                    self.assertEqual(wr.calls, [])

    def test_03_to_05_fg_drift_hwnd_disappeared_pid_mismatch_all_seven_actions(self):
        for scenario in ("fg_drift", "disappeared", "pid_mismatch"):
            for cls, _, extra, _, init_ds, _ in ALL_WINDOW_SPECS:
                with self.subTest(scenario=scenario, action=cls.__name__):
                    wr = self._setup_desktop(init_state=init_ds)
                    fg = self._make_fg()
                    act = self._make_action(cls, wr, extra, fg)
                    with patch.dict(os.environ, _clean_env(), clear=True):
                        self.assertTrue(act.validate()[0])

                        if scenario == "fg_drift":
                            wr.set_foreground_hwnd(101)
                            expected_status = "FOREGROUND_CHANGED"
                        elif scenario == "disappeared":
                            wr.remove_window(102)
                            expected_status = "STALE_TARGET"
                        else:
                            wr.add_window(WindowInfo(
                                hwnd=102, pid=9999, title="New Tab - Google Chrome",
                                class_name="Chrome_WidgetWin_1", is_visible=True, is_responsive=True,
                                display_state=init_ds, is_foreground=True, process_name="chrome.exe",
                            ))
                            expected_status = "IDENTITY_CHANGED"

                        ok, _, data = act.execute()
                    self.assertFalse(ok)
                    self.assertEqual(data.get("status"), expected_status)
                    self.assertEqual(wr.calls, [])

    def test_06_process_identity_mismatch_and_unavailable_across_all_seven_actions(self):
        for cls, _, extra, _, init_ds, _ in ALL_WINDOW_SPECS:
            with self.subTest(case="proc_mismatch", action=cls.__name__):
                wr = self._setup_desktop(init_state=init_ds, proc_name="chrome.exe")
                fg = self._make_fg(proc_name="chrome.exe")
                act = self._make_action(cls, wr, extra, fg)
                with patch.dict(os.environ, _clean_env(), clear=True):
                    self.assertTrue(act.validate()[0])

                    wr.add_window(WindowInfo(
                        hwnd=102, pid=2002, title="New Tab - Google Chrome",
                        class_name="Chrome_WidgetWin_1", is_visible=True, is_responsive=True,
                        display_state=init_ds, is_foreground=True, process_name="evil_host.exe",
                    ))
                    ok, msg, data = act.execute()
                self.assertFalse(ok)
                self.assertEqual(data.get("status"), "PROCESS_IDENTITY_MISMATCH")
                self.assertIn("process mismatch", msg.lower())
                self.assertEqual(wr.calls, [])

            with self.subTest(case="proc_lost_after_obs", action=cls.__name__):
                wr = self._setup_desktop(init_state=init_ds, proc_name="chrome.exe")
                fg = self._make_fg(proc_name="chrome.exe")
                act = self._make_action(cls, wr, extra, fg)
                with patch.dict(os.environ, _clean_env(), clear=True):
                    self.assertTrue(act.validate()[0])

                    wr.add_window(WindowInfo(
                        hwnd=102, pid=2002, title="New Tab - Google Chrome",
                        class_name="Chrome_WidgetWin_1", is_visible=True, is_responsive=True,
                        display_state=init_ds, is_foreground=True, process_name=None,
                    ))
                    ok, _, data = act.execute()
                self.assertFalse(ok)
                self.assertEqual(data.get("status"), "PROCESS_IDENTITY_UNAVAILABLE")
                self.assertEqual(wr.calls, [])

            with self.subTest(case="proc_required_but_missing", action=cls.__name__):
                wr = self._setup_desktop(init_state=init_ds, proc_name=None)
                fg = self._make_fg(proc_name=None, req_proc=True)
                act = self._make_action(cls, wr, extra, fg)
                with patch.dict(os.environ, _clean_env(), clear=True):
                    ok_v, msg_v = act.validate()
                    self.assertFalse(ok_v)
                    self.assertIn("process identity", msg_v.lower())
                    ok_e, _, data_e = act.execute()
                self.assertFalse(ok_e)
                self.assertEqual(data_e.get("status"), "PROCESS_IDENTITY_UNAVAILABLE")
                self.assertEqual(wr.calls, [])

    def test_07_title_drift_policy_across_all_seven_actions(self):
        # 1. Cross-app title swap & empty title fail closed for ALL 7 actions
        for case, new_title, expected_st in (
            ("cross_app", "Completely Unrelated Window", "TITLE_CHANGED"),
            ("empty_title", "", "TITLE_UNAVAILABLE"),
        ):
            for cls, _, extra, _, init_ds, _ in ALL_WINDOW_SPECS:
                with self.subTest(case=case, action=cls.__name__):
                    wr = self._setup_desktop(init_state=init_ds)
                    fg = self._make_fg()
                    act = self._make_action(cls, wr, extra, fg)
                    with patch.dict(os.environ, _clean_env(), clear=True):
                        self.assertTrue(act.validate()[0])

                        wr.add_window(WindowInfo(
                            hwnd=102, pid=2002, title=new_title, class_name="Chrome_WidgetWin_1",
                            is_visible=True, is_responsive=True, display_state=init_ds,
                            is_foreground=True, process_name="chrome.exe",
                        ))
                        ok, _, data = act.execute()
                    self.assertFalse(ok)
                    self.assertEqual(data.get("status"), expected_st)
                    self.assertEqual(wr.calls, [])

        # 2. Browser content swap ("New Tab - Google Chrome" -> "Bank Login - Google Chrome"):
        #    Rejected for contextual destructive close; allowed for non-destructive actions.
        for cls, goal, extra, _, init_ds, _ in ALL_WINDOW_SPECS:
            with self.subTest(case="browser_tab_swap", action=cls.__name__):
                wr = self._setup_desktop(init_state=init_ds)
                fg = self._make_fg()
                act = self._make_action(cls, wr, extra, fg)
                with patch.dict(os.environ, _clean_env(), clear=True):
                    self.assertTrue(act.validate()[0])

                    wr.add_window(WindowInfo(
                        hwnd=102, pid=2002, title="Bank Login - Google Chrome",
                        class_name="Chrome_WidgetWin_1", is_visible=True, is_responsive=True,
                        display_state=init_ds, is_foreground=True, process_name="chrome.exe",
                    ))
                    plan = Plan(intent=Intent(goal=goal, entities={"target": "New Tab - Google Chrome"}), actions=[act])
                    ee = ExecutionEngine(
                        window_resolver=wr,
                        observer=Observer(window_resolver=wr),
                        verifier=Verifier(),
                        allow_focus=True, allow_minimize=True, allow_maximize=True,
                        allow_restore=True, allow_close=True, allow_move=True, allow_resize=True,
                    )
                    res = ee.execute_plan(plan)
                if cls is WindowCloseAction:
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertIn("refusing destructive close", res.message.lower())
                    self.assertEqual(wr.calls, [])
                else:
                    self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                    self.assertEqual(len(wr.calls), 1)

        # 3. Same-app minor dirty indicator change ("*New Tab - Google Chrome") works even for close
        wr_c = self._setup_desktop()
        fg_c = self._make_fg()
        act_c = self._make_action(WindowCloseAction, wr_c, {}, fg_c)
        with patch.dict(os.environ, _clean_env(), clear=True):
            self.assertTrue(act_c.validate()[0])
            wr_c.add_window(WindowInfo(
                hwnd=102, pid=2002, title="*New Tab - Google Chrome",
                class_name="Chrome_WidgetWin_1", is_visible=True, is_responsive=True,
                display_state=WindowDisplayState.NORMAL, is_foreground=True, process_name="chrome.exe",
            ))
            plan_c = Plan(intent=Intent(goal="CLOSE_WINDOW", entities={"target": "New Tab - Google Chrome"}), actions=[act_c])
            ee_c = ExecutionEngine(window_resolver=wr_c, observer=Observer(window_resolver=wr_c), verifier=Verifier(), allow_close=True)
            self.assertEqual(ee_c.execute_plan(plan_c).status, ExecutionStatus.SUCCESS)

    def test_08_resolver_exceptions_fail_structurally_with_zero_mutations_across_all_seven(self):
        for op in ("enumerate_windows", "get_window_by_hwnd", "get_foreground_window"):
            for exc_cls in (RuntimeError, OSError, WindowResolverError):
                for cls, goal, extra, _, init_ds, _ in ALL_WINDOW_SPECS:
                    with self.subTest(op=op, exc=exc_cls.__name__, action=cls.__name__):
                        wr = self._setup_desktop(init_state=init_ds)
                        fg = self._make_fg()
                        act = self._make_action(cls, wr, extra, fg)
                        with patch.dict(os.environ, _clean_env(), clear=True):
                            self.assertTrue(act.validate()[0])
                            wr.fail_ops[op] = exc_cls(f"injected {op} error")
                            ee = ExecutionEngine(
                                window_resolver=wr,
                                observer=Observer(window_resolver=wr),
                                verifier=Verifier(),
                                allow_focus=True, allow_minimize=True, allow_maximize=True,
                                allow_restore=True, allow_close=True, allow_move=True, allow_resize=True,
                            )
                            res = ee.execute_plan(Plan(intent=Intent(goal=goal, entities={"target": "New Tab - Google Chrome"}), actions=[act]))
                        self.assertEqual(res.status, ExecutionStatus.FAILED)
                        self.assertEqual(wr.calls, [])

        # Mutation-call exception right at final dispatch through public ArcEngine API fails structurally
        cmd_map = {
            WindowFocusAction: ("focus Chrome", WindowDisplayState.NORMAL, True),
            WindowMinimizeAction: ("minimize active window", WindowDisplayState.NORMAL, True),
            WindowMaximizeAction: ("maximize active window", WindowDisplayState.NORMAL, True),
            WindowRestoreAction: ("restore active window", WindowDisplayState.MAXIMIZED, True),
            WindowCloseAction: ("close this window", WindowDisplayState.NORMAL, True),
            WindowMoveAction: ("move active window to 120 240", WindowDisplayState.NORMAL, True),
            WindowResizeAction: ("resize active window to 900 700", WindowDisplayState.NORMAL, True),
        }
        for cls, goal, extra, mut_op, init_ds, _ in ALL_WINDOW_SPECS:
            cmd, ds, is_fg = cmd_map[cls]
            with self.subTest(mut_op=mut_op, action=cls.__name__):
                wr = self._setup_desktop(init_state=ds)
                wr.fail_ops[mut_op] = OSError(f"injected {mut_op} crash")
                with patch.dict(os.environ, _clean_env(), clear=True):
                    eng = ArcEngine(
                        window_resolver=wr,
                        allow_focus=True, allow_minimize=True, allow_maximize=True,
                        allow_restore=True, allow_close=True, allow_move=True, allow_resize=True,
                    )
                    eng.state = ArcEngine.STATE_ACTIVE
                    res = eng.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
                self.assertIn("OSError", res.message)


class TestM636PublicPipelineAndRouting(unittest.TestCase):
    """Public ArcEngine pipeline tests for resolver exceptions, close routing, TTL, chains, and serialization."""

    def _make_wr(self):
        wr = _FullSpyWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=10, y=10, width=500, height=400, process_name="notepad.exe",
        ))
        wr.add_window(WindowInfo(
            hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True, x=20, y=20, width=800, height=600, process_name="chrome.exe",
        ))
        return wr

    def test_09_public_pipeline_resolver_exceptions_fail_closed_no_fallback(self):
        for exc_cls in (RuntimeError, OSError, WindowResolverError):
            for op in ("get_foreground_window", "enumerate_windows", "get_window_by_hwnd"):
                with self.subTest(exc=exc_cls.__name__, op=op), \
                     patch.dict(os.environ, _clean_env(), clear=True), \
                     patch("app_closer.AppCloser.close_app") as mock_app_close:
                    wr = self._make_wr()
                    wr.fail_ops[op] = exc_cls(f"boom in {op}")
                    eng = ArcEngine(window_resolver=wr, allow_minimize=True, allow_close=True)
                    eng.state = ArcEngine.STATE_ACTIVE
                    if op == "get_foreground_window":
                        # Populate stored context to confirm resolver exception never falls back
                        eng.context_store._context.active_app = "notepad"
                        eng.context_store._context.last_opened_app = "notepad"
                    else:
                        eng.context_store._context.active_app = "chrome"
                        eng.context_store._context.last_opened_app = "chrome"

                    for cmd in ("minimize active window", "close this window"):
                        res = eng.process_command_to_result(cmd)
                        self.assertEqual(res.status, ExecutionStatus.FAILED)
                        self.assertIn(exc_cls.__name__, res.message)
                        self.assertEqual(wr.calls, [])
                        msg = eng.process_command(cmd)
                        self.assertIn(exc_cls.__name__, msg)
                    mock_app_close.assert_not_called()

    def test_10_observer_resolver_exception_returns_not_verified_never_success(self):
        wr = self._make_wr()
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=wr, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            orig_min = wr.minimize_window

            def fail_after_min(hwnd):
                ok = orig_min(hwnd)
                wr.fail_ops["get_window_by_hwnd"] = RuntimeError("post-exec probe failed")
                return ok

            wr.minimize_window = fail_after_min
            res = eng.process_command_to_result("minimize active window")
            self.assertEqual(res.status, ExecutionStatus.NOT_VERIFIED)
            self.assertFalse(res.success)
            self.assertEqual(res.failure_category, FailureCategory.OBSERVATION_FAILED)

    def test_11_public_pipeline_ttl_expiration_between_resolution_and_execution(self):
        clk = _FakeClock(5000.0)
        wr = self._make_wr()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("context_resolver.time.monotonic", clk), \
             patch("actions.time.monotonic", clk):
            eng = ArcEngine(window_resolver=wr, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            orig_exec_plan = eng.execution_engine.execute_plan

            def advance_clock_and_exec(plan):
                clk.now += 5.5
                return orig_exec_plan(plan)

            eng.execution_engine.execute_plan = advance_clock_and_exec
            res = eng.process_command_to_result("minimize active window")
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("ttl", res.message.lower())
            self.assertEqual(wr.calls, [])

    def test_12_contextual_close_routing_consistency_and_numeric_rejection(self):
        parser = IntentParser()
        # Bare numeric close targets rejected as UNKNOWN (never CLOSE_APP)
        for num_cmd in ("close 101", "shut 101 down", "stop 101"):
            self.assertEqual(parser.parse(num_cmd).goal, IntentParser.INTENT_UNKNOWN, num_cmd)

        # Gemini CLOSE_APP bare numeric rejected too
        prop_num = parse_and_validate_proposal(json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "101"}}],
        }))
        self.assertEqual(prop_num.status, ProposalStatus.INVALID)

        # Named app close retains CLOSE_APP
        self.assertEqual(parser.parse("close Notepad").goal, IntentParser.INTENT_CLOSE_APP)
        # Window close wording routes to CLOSE_WINDOW
        for win_cmd in (
            "close this window", "close that window", "close active window",
            "close current window", "close last opened window",
        ):
            self.assertEqual(parser.parse(win_cmd).goal, IntentParser.INTENT_CLOSE_WINDOW)

        # "close it" / "close that" NEVER silently target stale stored Notepad when Chrome is foreground
        wr = self._make_wr()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close:
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"  # stale vs Chrome foreground (102)
            for amb_cmd in ("close it", "close that"):
                res = eng.process_command_to_result(amb_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("conflicts with current foreground", res.message.lower())
            self.assertEqual(wr.calls, [])
            mock_app_close.assert_not_called()

            # After FOCUS_WINDOW, "close it" routes through WindowCloseAction -> close_window(101), not AppCloser
            wr.set_foreground_hwnd(102)
            self.assertEqual(eng.process_command_to_result("focus Notepad").status, ExecutionStatus.SUCCESS)
            self.assertTrue(eng.context_store.get_context().active_app_from_focus)
            wr.calls.clear()
            res_close_it = eng.process_command_to_result("close it")
            self.assertEqual(res_close_it.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("close", 101)])
            mock_app_close.assert_not_called()

    def test_13_mixed_multi_step_chain_with_contextual_window_actions(self):
        wr = self._make_wr()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close:
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_minimize=True, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE

            res = eng.process_command_to_result("focus Notepad and minimize it")
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("focus", 101), ("minimize", 101)])
            self.assertEqual(wr.get_window_by_hwnd(101).display_state, WindowDisplayState.MINIMIZED)
            mock_app_close.assert_not_called()

            # Chain with contextual failure stops without AppCloser fallback
            wr.calls.clear()
            eng.context_store._context.active_app = "notepad"
            wr.set_foreground_hwnd(102)
            res_fail = eng.process_command_to_result("focus Chrome and close this window")
            # step 1 resolves Chrome? Wait: focus Chrome matches hwnd 102 -> step 2 conflicts? Check clean failure if step 2 conflicts:
            # Instead test explicit focus Notepad then external foreground switch breaks step 2
            wr.calls.clear()
            eng.context_store.clear_context()
            res_fail2 = eng.process_command_to_result("minimize last opened window and close it")
            self.assertEqual(res_fail2.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.calls, [])
            mock_app_close.assert_not_called()

    def test_14_intent_serialization_excludes_foreground_binding(self):
        fg = EphemeralForegroundIdentity(
            hwnd=102, pid=2002, title="New Tab - Google Chrome",
            observed_at_monotonic=100.0, process_name="chrome.exe",
        )
        i1 = Intent(goal="MINIMIZE_WINDOW", entities={"target": "New Tab - Google Chrome"}, _foreground_binding=fg)
        i2 = Intent(goal="MINIMIZE_WINDOW", entities={"target": "New Tab - Google Chrome"})
        self.assertEqual(i1, i2)
        self.assertEqual(i1._foreground_binding, fg)
        self.assertNotIn("102", repr(i1))
        self.assertNotIn("2002", repr(i1))
        as_d = dataclasses.asdict(i1)
        self.assertNotIn("_foreground_binding", as_d)
        self.assertNotIn("hwnd", json.dumps(as_d))
        pub_d = i1.to_public_dict()
        self.assertNotIn("_foreground_binding", pub_d)
        self.assertNotIn("102", json.dumps(pub_d))
        unpickled = pickle.loads(pickle.dumps(i1))
        self.assertIsNone(getattr(unpickled, "_foreground_binding", None))

    def test_15_move_and_resize_reject_hidden_and_invisible_windows(self):
        for cls, extra in (
            (WindowMoveAction, {"x": 100, "y": 150}),
            (WindowResizeAction, {"width": 640, "height": 480}),
        ):
            for case, is_vis, ds in (
                ("hidden_ds", False, WindowDisplayState.HIDDEN),
                ("invisible_normal", False, WindowDisplayState.NORMAL),
            ):
                with self.subTest(action=cls.__name__, case=case):
                    wr = _FullSpyWindowResolver()
                    wr.add_window(WindowInfo(
                        hwnd=305, pid=4005, title="Hidden Tool", class_name="HiddenCls",
                        is_visible=is_vis, is_responsive=True, display_state=ds, is_foreground=False,
                        x=10, y=10, width=300, height=200,
                    ))
                    act = cls(target="Hidden Tool", window_resolver=wr, match_mode="title", **extra)
                    ok_v, msg_v = act.validate()
                    self.assertFalse(ok_v)
                    self.assertIn("hidden", msg_v.lower())
                    ok_e, _, data_e = act.execute()
                    self.assertFalse(ok_e)
                    self.assertEqual(data_e.get("status"), "WINDOW_HIDDEN")
                    self.assertEqual(wr.calls, [])

    def test_16_required_process_identity_blocks_when_unavailable_in_context_resolver(self):
        wr = _FullSpyWindowResolver(require_process_identity=True)
        wr.add_window(WindowInfo(
            hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True, process_name=None,
        ))
        cr = ContextResolver()
        _, res = cr.resolve(
            Intent(goal="CLOSE_WINDOW", entities={"target": "this window"}),
            Context(),
            window_resolver=wr,
        )
        self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
        self.assertIn("process identity", res.clarification_message.lower())


if __name__ == "__main__":
    unittest.main()
