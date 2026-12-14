"""
ARC M6.3.2 Context Integrity & Parser Remediation Tests

100% offline/mock tests covering all 30 scenarios specified in M6.3.2 Phase 5:
- ContextStore window transition semantics (1–8)
- ContextResolver fail-closed behavior & revalidation (9–14)
- IntentParser placeholder/numeric-title/precedence/contextual-close fixes (15–25)
- End-to-end security invariants (26–30)
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from actions import WindowCloseAction, WindowMoveAction
from arc_engine import ArcEngine
from context_resolver import ContextResolver
from context_store import ContextStore
from intent_parser import IntentParser
from models import (
    Context,
    ExecutionResult,
    ExecutionStatus,
    FailureCategory,
    Intent,
    ResolutionStatus,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _TrackingWindowResolver(MockWindowResolver):
    """MockWindowResolver recording mutation calls for offline verification."""

    def __init__(self):
        super().__init__()
        self.calls = []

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


class TestM632ContextStoreWindowSemantics(unittest.TestCase):
    """Phase 5 scenarios 1–8: ContextStore transitions for window actions."""

    def test_01_successful_focus_updates_active_context_without_clobbering_last_opened(self):
        store = ContextStore()
        store._context.active_app = "calculator"
        store._context.last_opened_app = "calculator"

        res = ExecutionResult(
            status=ExecutionStatus.SUCCESS,
            message="Focused window 'Untitled - Notepad' (HWND 101).",
            observations=[{
                "action": "WindowFocus",
                "telemetry": {
                    "telemetry_available": True,
                    "exists": True,
                    "hwnd": 101,
                    "title": "Untitled - Notepad",
                    "is_foreground": True,
                    "display_state": "NORMAL",
                },
            }],
            verification_results=[VerificationResult(verified=True, status=ExecutionStatus.SUCCESS)],
        )
        store.update_from_execution(res, Intent(goal="FOCUS_WINDOW", entities={"target": "notepad"}, raw_command="focus Notepad"))
        ctx = store.get_context()
        self.assertEqual(ctx.active_app, "notepad")
        self.assertTrue(ctx.active_app_from_focus)
        self.assertEqual(ctx.last_opened_app, "calculator")

    def test_02_to_04_failed_blocked_not_verified_focus_do_not_update_context(self):
        for bad_status in (ExecutionStatus.FAILED, ExecutionStatus.BLOCKED, ExecutionStatus.NOT_VERIFIED):
            with self.subTest(status=bad_status):
                store = ContextStore()
                store._context.active_app = "calculator"
                store._context.last_opened_app = "calculator"
                res = ExecutionResult(status=bad_status, message="not focused")
                store.update_from_execution(res, Intent(goal="FOCUS_WINDOW", entities={"target": "notepad"}))
                self.assertEqual(store.get_context().active_app, "calculator")
                self.assertFalse(store.get_context().active_app_from_focus)

    def test_05_successful_close_invalidates_matching_active_context_without_promoting_last_opened(self):
        store = ContextStore()
        store._context.active_app = "notepad"
        store._context.last_opened_app = "calculator"
        store._context.active_app_from_focus = True

        res = ExecutionResult(
            status=ExecutionStatus.SUCCESS,
            message="Closed window",
            observations=[{
                "action": "WindowClose",
                "telemetry": {"telemetry_available": True, "exists": False, "is_closed": True, "hwnd": 101},
            }],
            verification_results=[VerificationResult(verified=True, status=ExecutionStatus.SUCCESS)],
        )
        store.update_from_execution(res, Intent(goal="CLOSE_WINDOW", entities={"target": "notepad"}))
        ctx = store.get_context()
        self.assertIsNone(ctx.active_app)
        self.assertFalse(ctx.active_app_from_focus)
        self.assertEqual(ctx.last_opened_app, "calculator")

    def test_06_failed_close_does_not_clear_active_context(self):
        store = ContextStore()
        store._context.active_app = "notepad"
        res = ExecutionResult(status=ExecutionStatus.FAILED, message="Close failed")
        store.update_from_execution(res, Intent(goal="CLOSE_WINDOW", entities={"target": "notepad"}))
        self.assertEqual(store.get_context().active_app, "notepad")

    def test_07_closing_different_window_preserves_unrelated_active_target(self):
        store = ContextStore()
        store._context.active_app = "notepad"
        res = ExecutionResult(
            status=ExecutionStatus.SUCCESS,
            message="Closed Calculator",
            verification_results=[VerificationResult(verified=True, status=ExecutionStatus.SUCCESS)],
        )
        store.update_from_execution(res, Intent(goal="CLOSE_WINDOW", entities={"target": "calculator"}))
        self.assertEqual(store.get_context().active_app, "notepad")

    def test_08_minimize_and_restore_do_not_leave_invalid_foreground_assumptions(self):
        win_res = _TrackingWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=win_res, allow_focus=True, allow_minimize=True, allow_restore=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"

            r_min = eng.process_command_to_result("minimize Notepad")
            self.assertEqual(r_min.status, ExecutionStatus.SUCCESS)
            self.assertIsNone(eng.context_store.get_context().active_app)

            # Restoring a minimized window restores display_state=NORMAL without assuming foreground
            r_rest = eng.process_command_to_result("restore Notepad")
            self.assertEqual(r_rest.status, ExecutionStatus.SUCCESS)
            self.assertFalse(win_res.get_window_by_hwnd(101).is_foreground)
            self.assertIsNone(eng.context_store.get_context().active_app)


class TestM632ContextResolverFailClosed(unittest.TestCase):
    """Phase 5 scenarios 9–14: ContextResolver behavior & post-resolution revalidation."""

    def setUp(self):
        self.resolver = ContextResolver()

    def test_09_minimize_it_after_successful_focus_notepad_resolves_to_notepad(self):
        win_res = _TrackingWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        win_res.add_window(WindowInfo(
            hwnd=102, pid=2002, title="Calculator", class_name="Calc",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=win_res, allow_focus=True, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "calculator"
            eng.context_store._context.last_opened_app = "calculator"

            r1 = eng.process_command_to_result("focus Notepad")
            self.assertEqual(r1.status, ExecutionStatus.SUCCESS)
            self.assertEqual(eng.context_store.get_context().active_app, "notepad")

            r2 = eng.process_command_to_result("minimize it")
            self.assertEqual(r2.status, ExecutionStatus.SUCCESS)
            self.assertEqual(win_res.calls, [("focus", 101), ("minimize", 101)])
            self.assertEqual(win_res.get_window_by_hwnd(101).display_state, WindowDisplayState.MINIMIZED)
            self.assertEqual(win_res.get_window_by_hwnd(102).display_state, WindowDisplayState.NORMAL)

    def test_10_stale_active_context_rejected_when_window_absent_on_desktop(self):
        win_res = _TrackingWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=102, pid=2002, title="Calculator", class_name="Calc",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=win_res, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            # Stale active_app pointing to closed Notepad
            eng.context_store._context.active_app = "notepad"

            r = eng.process_command_to_result("minimize it")
            self.assertEqual(r.status, ExecutionStatus.FAILED)
            self.assertEqual(r.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertEqual(win_res.calls, [])

    def test_11_missing_active_context_does_not_substitute_last_opened_for_it(self):
        ctx = Context(active_app=None, last_opened_app="notepad")
        for goal in ("FOCUS_WINDOW", "MINIMIZE_WINDOW", "CLOSE_WINDOW", "CLOSE"):
            with self.subTest(goal=goal):
                intent = Intent(goal=goal, entities={"target": "it"})
                _, res = self.resolver.resolve(intent, ctx)
                self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
                self.assertEqual(res.candidates, [])

    def test_12_conflicting_active_and_last_opened_rejected_unless_wording_identifies_one(self):
        ctx = Context(active_app="Chrome", last_opened_app="Notepad", active_app_from_focus=False)
        wr = _TrackingWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="New Tab - Google Chrome", class_name="Chrome",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))

        _, res_it = self.resolver.resolve(
            Intent(goal="MINIMIZE_WINDOW", entities={"target": "it"}), ctx, window_resolver=wr
        )
        self.assertEqual(res_it.status, ResolutionStatus.AMBIGUOUS)
        self.assertEqual(res_it.candidates, ["Chrome", "Notepad"])

        enriched_active, res_active = self.resolver.resolve(
            Intent(goal="MINIMIZE_WINDOW", entities={"target": "active window"}), ctx, window_resolver=wr
        )
        self.assertEqual(res_active.status, ResolutionStatus.RESOLVED)
        self.assertEqual(enriched_active.entities["target"], "New Tab - Google Chrome")

    def test_13_last_opened_window_uses_last_opened_only_when_present(self):
        ctx_valid = Context(active_app="Chrome", last_opened_app="Notepad", active_app_from_focus=True)
        enriched, res = self.resolver.resolve(
            Intent(goal="FOCUS_WINDOW", entities={"target": "last opened window"}), ctx_valid
        )
        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(enriched.entities["target"], "Notepad")

        ctx_missing = Context(active_app="Chrome", last_opened_app=None)
        _, res_missing = self.resolver.resolve(
            Intent(goal="FOCUS_WINDOW", entities={"target": "last opened window"}), ctx_missing
        )
        self.assertEqual(res_missing.status, ResolutionStatus.UNAVAILABLE)

    def test_14_ambiguous_contextual_and_desktop_targets_fail_closed(self):
        win_res = _TrackingWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=201, pid=3001, title="Doc A - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        win_res.add_window(WindowInfo(
            hwnd=202, pid=3002, title="Doc B - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=win_res, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"

            r = eng.process_command_to_result("minimize it")
            self.assertEqual(r.status, ExecutionStatus.FAILED)
            self.assertIn("no active foreground window", r.message)
            self.assertEqual(win_res.calls, [])

            r2 = eng.process_command_to_result("minimize notepad")
            self.assertEqual(r2.status, ExecutionStatus.FAILED)
            self.assertIn("Ambiguous", r2.message)
            self.assertEqual(win_res.calls, [])


class TestM632ParserNormalizationAndPrecedence(unittest.TestCase):
    """Phase 5 scenarios 15–25: parser placeholders, numbered titles, precedence, contextual close."""

    def setUp(self):
        self.parser = IntentParser()

    def test_15_to_18_indefinite_a_window_placeholders_reject_cleanly(self):
        self.assertEqual(self.parser.parse("focus a window").goal, IntentParser.INTENT_UNKNOWN)
        self.assertEqual(self.parser.parse("minimize a window").goal, IntentParser.INTENT_MINIMIZE)
        self.assertEqual(self.parser.parse("maximize a window").goal, IntentParser.INTENT_MAXIMIZE)
        self.assertEqual(self.parser.parse("restore a window").goal, IntentParser.INTENT_UNKNOWN)
        self.assertEqual(self.parser.parse("focus this window").goal, IntentParser.INTENT_UNKNOWN)
        self.assertEqual(self.parser.parse("focus that window").goal, IntentParser.INTENT_UNKNOWN)
        self.assertEqual(self.parser.parse("focus the window").goal, IntentParser.INTENT_UNKNOWN)

        engine = ArcEngine()
        engine.state = ArcEngine.STATE_ACTIVE
        for cmd in ("focus a window", "minimize a window", "maximize a window", "restore a window"):
            with self.subTest(cmd=cmd):
                res = engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

    def test_19_to_20_numbered_window_titles_preserved_and_not_hwnd(self):
        i1 = self.parser.parse("focus Window 10")
        self.assertEqual(i1.goal, "FOCUS_WINDOW")
        self.assertEqual(i1.entities["target"], "window 10")
        self.assertFalse(i1.entities["target"].isdigit())

        i2 = self.parser.parse("focus Window 2 - Notepad")
        self.assertEqual(i2.goal, "FOCUS_WINDOW")
        self.assertEqual(i2.entities["target"], "window 2 - notepad")

        i3 = self.parser.parse("close Window 10")
        self.assertEqual(i3.goal, "CLOSE_WINDOW")
        self.assertEqual(i3.entities["target"], "window 10")

        # Verify against a mock desktop where HWND 10 exists (Calculator) vs Window 10 title (Notepad)
        win_res = _TrackingWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=10, pid=1001, title="Calculator", class_name="Calc",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        win_res.add_window(WindowInfo(
            hwnd=500, pid=1002, title="Window 10", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=win_res, allow_focus=True)
            eng.state = ArcEngine.STATE_ACTIVE
            res = eng.process_command_to_result("focus Window 10")
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.assertEqual(win_res.calls, [("focus", 500)])

    def test_21_focus_notepad_fullscreen_does_not_become_targetless_maximize(self):
        intent = self.parser.parse("focus Notepad fullscreen")
        self.assertNotEqual(intent.goal, IntentParser.INTENT_MAXIMIZE)
        self.assertEqual(intent.goal, IntentParser.INTENT_UNKNOWN)

    def test_22_to_23_contextual_close_that_and_this_window_fail_closed_not_close_app_literal(self):
        for cmd, expected_target in (("close that window", "that window"), ("close this window", "this window")):
            intent = self.parser.parse(cmd)
            self.assertNotEqual(intent.goal, IntentParser.INTENT_CLOSE_APP)
            self.assertEqual(intent.goal, IntentParser.INTENT_CLOSE_WINDOW)
            self.assertEqual(intent.entities.get("target"), expected_target)

        win_res = _TrackingWindowResolver()
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=win_res, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            res = eng.process_command_to_result("close that window")
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("no active foreground window", res.message.lower())

    def test_24_to_25_all_seven_window_actions_plus_close_app_exit_open_target_intact(self):
        self.assertEqual(self.parser.parse("focus Notepad").goal, "FOCUS_WINDOW")
        self.assertEqual(self.parser.parse("minimize Notepad").goal, "MINIMIZE_WINDOW")
        self.assertEqual(self.parser.parse("maximize Notepad").goal, "MAXIMIZE_WINDOW")
        self.assertEqual(self.parser.parse("restore Notepad").goal, "RESTORE_WINDOW")
        self.assertEqual(self.parser.parse("close window Notepad").goal, "CLOSE_WINDOW")
        self.assertEqual(self.parser.parse("move Notepad to 100 200").goal, "MOVE_WINDOW")
        self.assertEqual(self.parser.parse("resize Notepad to 800x600").goal, "RESIZE_WINDOW")
        # Invalid dimensions/coords fail closed cleanly
        self.assertEqual(self.parser.parse("resize Notepad to 0x0").goal, "UNKNOWN")
        self.assertEqual(self.parser.parse("resize Notepad to -100 200").goal, "UNKNOWN")
        # Preserved non-window boundaries
        self.assertEqual(self.parser.parse("close notepad").goal, "CLOSE_APP")
        self.assertEqual(self.parser.parse("exit").goal, "EXIT")
        self.assertEqual(self.parser.parse("restore workspace").goal, "OPEN_TARGET")


class TestM632SecurityInvariantsPreserved(unittest.TestCase):
    """Phase 5 scenarios 26–30: native defaults, freeze, HMAC grants, PID/HWND revalidation."""

    def test_26_to_30_security_boundaries_intact(self):
        # 26 & 27: Ambiguous/stale context cannot reach native dispatch; default-deny blocks all
        native_defaults = WindowsApiResolver()
        self.assertFalse(native_defaults._allow_focus)
        self.assertFalse(native_defaults._allow_close)

        win_res = _TrackingWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=701, pid=7001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            # Default deny
            eng_denied = ArcEngine(window_resolver=win_res)
            eng_denied.state = ArcEngine.STATE_ACTIVE
            eng_denied.context_store._context.active_app = "notepad"
            res = eng_denied.process_command_to_result("minimize it")
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertEqual(win_res.calls, [])

            # 29: CLOSE_WINDOW HMAC grant requirement
            close_act = WindowCloseAction(target="Notepad", window_resolver=win_res)
            ok_val, _ = close_act.validate()
            self.assertTrue(ok_val)
            exec_ok, exec_msg, exec_data = close_act.execute()
            self.assertFalse(exec_ok)
            self.assertEqual(exec_data.get("status"), "AUTHORIZATION_REQUIRED")
            self.assertIn("missing ExecutionEngine", exec_msg)

            # 30: PID/HWND revalidation
            move_act = WindowMoveAction(target="Notepad", x=10, y=10, window_resolver=win_res)
            self.assertTrue(move_act.validate()[0])
            win_res.add_window(WindowInfo(
                hwnd=701, pid=9999, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=False,
            ))
            mv_ok, _, mv_data = move_act.execute()
            self.assertFalse(mv_ok)
            self.assertEqual(mv_data.get("status"), "IDENTITY_CHANGED")

        # 28: Controller-mode freeze remains effective
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            eng_frozen = ArcEngine(window_resolver=win_res, allow_close=True)
            eng_frozen.state = ArcEngine.STATE_ACTIVE
            frozen_res = eng_frozen.process_command_to_result("close window Notepad")
            self.assertEqual(frozen_res.status, ExecutionStatus.BLOCKED)
            self.assertEqual(frozen_res.failure_category, FailureCategory.SAFETY_BLOCKED)


if __name__ == "__main__":
    unittest.main()
