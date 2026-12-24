"""
ARC Gate 5D Milestone M5D.3 Unit Tests
Concrete Window Management Actions and ActionRegistry Integration.

100% Offline, Deterministic, In-Memory Tests.
ZERO Win32 / ctypes calls, ZERO real OS desktop manipulation, ZERO network calls.
"""

import unittest
from typing import Optional
from unittest.mock import MagicMock

from models import (
    ActionSpec,
    ExecutionStatus,
    ExpectedState,
    FailureCategory,
    Intent,
    Plan,
    RiskLevel,
    WindowDisplayState,
    WindowInfo,
)
from actions import (
    Action,
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMaximizeAction,
    WindowRestoreAction,
    WindowCloseAction,
)
from permission import PermissionRequest, describe_action, render_request
from window_resolver import (
    IWindowResolver,
    MockWindowResolver,
    StaleWindowHandleError,
)
from action_registry import ActionRegistry
from planner import Planner
from execution_engine import ExecutionEngine


class BaseWindowActionTestSetup(unittest.TestCase):
    """Shared test fixture providing configured MockWindowResolver with mock windows."""

    def setUp(self):
        self.resolver = MockWindowResolver()
        self.w_notepad = WindowInfo(
            hwnd=101, pid=10, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.w_calc = WindowInfo(
            hwnd=201, pid=20, title="Calculator", class_name="ApplicationFrameWindow",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        self.w_doc1 = WindowInfo(
            hwnd=301, pid=30, title="Project Report - Word", class_name="OpusApp",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.w_doc2 = WindowInfo(
            hwnd=302, pid=30, title="Financial Report - Word", class_name="OpusApp",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)
        self.resolver.add_window(self.w_doc1)
        self.resolver.add_window(self.w_doc2)


class TestHiddenHelperWindows(BaseWindowActionTestSetup):
    """M13.1 live finding: every real Notepad also owns hidden "Default IME" and "MSCTFIME UI" windows."""

    def add(self, hwnd, title, visible, pid=10, minimized=False, class_name="IME"):
        state = WindowDisplayState.MINIMIZED if minimized else WindowDisplayState.NORMAL
        self.resolver.add_window(WindowInfo(
            hwnd=hwnd, pid=pid, title=title, class_name=class_name, is_visible=visible, is_responsive=True,
            display_state=state if visible else WindowDisplayState.HIDDEN, is_foreground=False,
            process_name="notepad.exe",
        ))

    def focus(self):
        action = WindowFocusAction(target="notepad", window_resolver=self.resolver)
        return action.validate(), action

    def test_hidden_helpers_do_not_make_the_real_window_ambiguous(self):
        self.add(102, "Default IME", False)
        self.add(103, "MSCTFIME UI", False)
        (valid, message), action = self.focus()
        self.assertTrue(valid, message)
        self.assertEqual(action.resolved_hwnd, 101)

    def test_the_prompt_names_a_hidden_window_that_is_left_out(self):
        """The hidden one may be the app's main window, closed to the tray, and the visible one only a popup."""
        self.add(102, "Default IME", False)
        self.add(103, "MSCTFIME UI", False, class_name="MSCTFIME UI")
        self.add(106, " ", False, class_name="Notepad")
        (valid, message), action = self.focus()
        self.assertTrue(valid, message)
        self.assertNotIn("idden", str(describe_action(action)))
        self.add(107, "main - Notepad\x1b[2K" + "x" * 5000, False, class_name="Notepad")
        for hwnd in range(108, 112):
            self.add(hwnd, f"tray {hwnd} - Notepad", False, class_name="Notepad")
        for action in (WindowFocusAction(target="notepad", window_resolver=self.resolver),
                       WindowCloseAction(target="notepad", window_resolver=self.resolver)):
            with self.subTest(action=action.name):
                self.assertEqual(action.validate()[0], True)
                self.assertEqual(action.resolved_hwnd, 101)
                step = describe_action(action)
                left_out = [v for k, v in step.details if k == "Hidden, not included"]
                self.assertEqual([len(left_out), len(left_out[0])], [3, 80])
                self.assertIn(("Also hidden", "2 more"), step.details)
                shown = render_request(PermissionRequest("x", (step,)))
                self.assertIn("main - Notepad\\u001b", shown)
                self.assertNotIn("\x1b", shown)

    def test_second_visible_window_is_still_ambiguous(self):
        for minimized in (False, True):
            with self.subTest(minimized=minimized):
                self.add(102, "Default IME", False)
                self.add(104, "notes.txt - Notepad", True, pid=11, minimized=minimized)
                (valid, message), _action = self.focus()
                self.assertFalse(valid)
                self.assertIn("Ambiguous target: 2 windows", message)
                self.resolver.remove_window(104)
                self.resolver.remove_window(102)

    def test_only_hidden_windows_are_refused(self):
        self.resolver.remove_window(101)
        self.add(102, "Default IME", False)
        (valid, message), _action = self.focus()
        self.assertFalse(valid)
        self.assertIn("hidden", message)
        self.add(103, "main - Notepad", False, class_name="Notepad")  # nothing was chosen, so nothing was left out
        _result, action = self.focus()
        self.assertEqual(action.hidden_titles_left_out, ())

    def test_window_hidden_after_validation_is_not_replaced_by_another(self):
        """The hidden rule must not redirect a validated action to a different window."""
        self.add(102, "Default IME", False)
        (valid, message), action = self.focus()
        self.assertTrue(valid, message)
        self.resolver.remove_window(101)
        self.add(101, "Untitled - Notepad", False)
        self.add(105, "other - Notepad", True, pid=12)
        success, _message, _data = action.execute()
        self.assertFalse(success)
        self.assertFalse(self.resolver.get_window_by_hwnd(105).is_foreground)


class TestWindowFocusAction(BaseWindowActionTestSetup):
    """Test suite for WindowFocusAction execution, validation, and invariants."""

    def test_focus_by_title_substring_success(self):
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        success, msg, data = action.execute()
        self.assertTrue(success)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["hwnd"], 101)
        self.assertEqual(data["title"], "Untitled - Notepad")

        # Invariant: Calculator was demoted, Notepad is now foreground
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 101)
        fg_list = [w for w in self.resolver.enumerate_windows() if w.is_foreground]
        self.assertEqual(len(fg_list), 1)
        self.assertEqual(fg_list[0].hwnd, 101)

    def test_focus_by_exact_hwnd_digits_success(self):
        action = WindowFocusAction(target="101", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        success, msg, data = action.execute()
        self.assertTrue(success)
        self.assertEqual(data["hwnd"], 101)

    def test_missing_target_fails_closed(self):
        action = WindowFocusAction(target="Excel", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Window not found", val_msg)

        success, msg, data = action.execute()
        self.assertFalse(success)
        self.assertEqual(data["status"], "WINDOW_NOT_FOUND")

    def test_ambiguous_target_fails_closed(self):
        # "Report" matches both Project Report and Financial Report
        action = WindowFocusAction(target="Report", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous target: 2 windows match 'Report'", val_msg)

        success, msg, data = action.execute()
        self.assertFalse(success)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        self.assertEqual(data["candidates"], [301, 302])

        # Invariant: Calculator remains foreground; no candidate focused
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)

    def test_stale_target_fails_closed(self):
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        # Window closes after validation before execution
        self.resolver.remove_window(101)

        success, msg, data = action.execute()
        self.assertFalse(success)
        self.assertEqual(data["status"], "STALE_TARGET")
        self.assertEqual(data["hwnd"], 101)

    def test_simulated_activation_failure(self):
        self.resolver.set_activation_failure(101, fail=True)
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        success, msg, data = action.execute()
        self.assertFalse(success)
        self.assertEqual(data["status"], "ACTION_FAILED")
        self.assertEqual(data["hwnd"], 101)

    def test_empty_target_rejected(self):
        action = WindowFocusAction(target="", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("cannot be empty", val_msg)

        action_ws = WindowFocusAction(target="   ", window_resolver=self.resolver)
        valid_ws, _ = action_ws.validate()
        self.assertFalse(valid_ws)

    def test_expected_state_declaration(self):
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        exp = action.get_expected_state()
        self.assertIsInstance(exp, ExpectedState)
        self.assertTrue(exp.expect_process_running)
        self.assertIn("Notepad", exp.description)


class TestWindowMinimizeAction(BaseWindowActionTestSetup):
    """Test suite for WindowMinimizeAction execution and display state transitions."""

    def test_minimize_success(self):
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        success, msg, data = action.execute()
        self.assertTrue(success)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["hwnd"], 101)
        self.assertEqual(data["display_state"], WindowDisplayState.MINIMIZED.value)

        # Invariant: window is now MINIMIZED in resolver
        updated = [w for w in self.resolver.enumerate_windows() if w.hwnd == 101][0]
        self.assertEqual(updated.display_state, WindowDisplayState.MINIMIZED)
        self.assertFalse(updated.is_foreground)

    def test_minimizing_foreground_window_clears_foreground(self):
        # Calculator is the current foreground window (201)
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)
        action = WindowMinimizeAction(target="Calculator", window_resolver=self.resolver)

        success, msg, data = action.execute()
        self.assertTrue(success)

        # Invariant: Foreground window was minimized, so no foreground window remains
        self.assertIsNone(self.resolver.get_foreground_window())
        updated_calc = [w for w in self.resolver.enumerate_windows() if w.hwnd == 201][0]
        self.assertFalse(updated_calc.is_foreground)
        self.assertEqual(updated_calc.display_state, WindowDisplayState.MINIMIZED)

    def test_missing_and_ambiguous_targets(self):
        action_missing = WindowMinimizeAction(target="Excel", window_resolver=self.resolver)
        self.assertFalse(action_missing.validate()[0])
        self.assertEqual(action_missing.execute()[2]["status"], "WINDOW_NOT_FOUND")

        action_ambig = WindowMinimizeAction(target="Report", window_resolver=self.resolver, match_mode="title")
        self.assertFalse(action_ambig.validate()[0])
        self.assertEqual(action_ambig.execute()[2]["status"], "AMBIGUOUS_TARGET")

    def test_stale_target(self):
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        self.assertTrue(action.validate()[0])
        self.resolver.remove_window(101)
        self.assertEqual(action.execute()[2]["status"], "STALE_TARGET")


class TestWindowMaximizeAction(BaseWindowActionTestSetup):
    """Test suite for WindowMaximizeAction execution and display state transitions."""

    def test_maximize_success(self):
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        success, msg, data = action.execute()
        self.assertTrue(success)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["display_state"], WindowDisplayState.MAXIMIZED.value)

        updated = [w for w in self.resolver.enumerate_windows() if w.hwnd == 101][0]
        self.assertEqual(updated.display_state, WindowDisplayState.MAXIMIZED)
        self.assertTrue(updated.is_visible)

    def test_missing_and_ambiguous_targets(self):
        action_missing = WindowMaximizeAction(target="Missing", window_resolver=self.resolver)
        self.assertFalse(action_missing.validate()[0])
        self.assertEqual(action_missing.execute()[2]["status"], "WINDOW_NOT_FOUND")

        action_ambig = WindowMaximizeAction(target="Word", window_resolver=self.resolver)
        self.assertFalse(action_ambig.validate()[0])
        self.assertEqual(action_ambig.execute()[2]["status"], "AMBIGUOUS_TARGET")


class TestWindowRestoreAction(BaseWindowActionTestSetup):
    """Test suite for WindowRestoreAction execution returning windows to NORMAL."""

    def test_restore_from_minimized(self):
        self.resolver.minimize_window(101)
        minimized_w = [w for w in self.resolver.enumerate_windows() if w.hwnd == 101][0]
        self.assertEqual(minimized_w.display_state, WindowDisplayState.MINIMIZED)

        action = WindowRestoreAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        success, msg, data = action.execute()
        self.assertTrue(success)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["display_state"], WindowDisplayState.NORMAL.value)

        restored_w = [w for w in self.resolver.enumerate_windows() if w.hwnd == 101][0]
        self.assertEqual(restored_w.display_state, WindowDisplayState.NORMAL)

    def test_restore_from_maximized(self):
        self.resolver.maximize_window(101)
        max_w = [w for w in self.resolver.enumerate_windows() if w.hwnd == 101][0]
        self.assertEqual(max_w.display_state, WindowDisplayState.MAXIMIZED)

        action = WindowRestoreAction(target="Notepad", window_resolver=self.resolver)
        success, msg, data = action.execute()
        self.assertTrue(success)
        self.assertEqual(data["display_state"], WindowDisplayState.NORMAL.value)

    def test_missing_target(self):
        action = WindowRestoreAction(target="Unknown", window_resolver=self.resolver)
        self.assertEqual(action.execute()[2]["status"], "WINDOW_NOT_FOUND")


class TestWindowActionDependencyInjection(unittest.TestCase):
    """Test suite ensuring strict dependency injection and prohibiting unconfigured fallbacks."""

    def test_none_resolver_rejected_fail_closed(self):
        for action_cls in (WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction):
            with self.subTest(action_cls=action_cls):
                with self.assertRaises(ValueError) as ctx:
                    action_cls(target="Notepad", window_resolver=None)
                self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))
                self.assertIn("Implicit real-desktop fallbacks", str(ctx.exception))

    def test_invalid_resolver_type_rejected(self):
        for action_cls in (WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction):
            with self.subTest(action_cls=action_cls):
                with self.assertRaises(TypeError) as ctx:
                    action_cls(target="Notepad", window_resolver=object())
                self.assertIn("must implement IWindowResolver", str(ctx.exception))


class TestActionRegistryWindowIntegration(BaseWindowActionTestSetup):
    """Test suite validating ActionRegistry registration, schema validation, and factory dispatch."""

    def setUp(self):
        super().setUp()
        self.registry = ActionRegistry()

    def test_actions_registered_with_correct_metadata(self):
        expected_actions = {
            "WindowFocus": (WindowFocusAction, RiskLevel.LOW),
            "WindowMinimize": (WindowMinimizeAction, RiskLevel.LOW),
            "WindowMaximize": (WindowMaximizeAction, RiskLevel.LOW),
            "WindowRestore": (WindowRestoreAction, RiskLevel.LOW),
        }
        for name, (cls, risk) in expected_actions.items():
            self.assertTrue(self.registry.is_registered(name))
            spec = self.registry.get_spec(name)
            self.assertIsNotNone(spec)
            self.assertIs(spec.action_class, cls)
            self.assertEqual(spec.risk_level, risk)
            self.assertEqual(spec.param_schema, {"target": str})

    def test_existing_actions_remain_intact(self):
        for name in ["AppLaunch", "FileOpen", "WebOpen", "AppClose", "CreateFilePrepare"]:
            self.assertTrue(self.registry.is_registered(name))

    def test_capability_descriptors_preserve_reasoner_boundary(self):
        # M6.3 integrates registered window capabilities with exact parameter schemas;
        # deprecated OPEN_TARGET and unsupported editing/tab goals remain excluded.
        descriptors = self.registry.get_capability_descriptors()
        goals = {d["goal"] for d in descriptors}
        self.assertEqual(len(descriptors), 13)
        self.assertNotIn("OPEN_TARGET", goals)
        for unsupported_goal in ["SAVE_FILE", "NEW_TAB", "COPY", "PASTE", "UNDO", "REDO"]:
            self.assertNotIn(unsupported_goal, goals)
        for window_goal in ["FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW", "RESTORE_WINDOW", "CLOSE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW"]:
            self.assertIn(window_goal, goals)

    def test_schema_validation(self):
        valid, msg = self.registry.validate_schema("WindowFocus", {"target": "calc"})
        self.assertTrue(valid)

        invalid_empty, msg_empty = self.registry.validate_schema("WindowFocus", {"target": ""})
        self.assertFalse(invalid_empty)

        invalid_missing, msg_missing = self.registry.validate_schema("WindowFocus", {})
        self.assertFalse(invalid_missing)

    def test_create_action_factory_dispatch(self):
        intent_focus = Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"})
        actions_focus = self.registry.create_action(intent_focus, window_resolver=self.resolver)
        self.assertEqual(len(actions_focus), 1)
        self.assertIsInstance(actions_focus[0], WindowFocusAction)
        self.assertEqual(actions_focus[0].parameters["target"], "Notepad")

        intent_min = Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"})
        actions_min = self.registry.create_action(intent_min, window_resolver=self.resolver)
        self.assertIsInstance(actions_min[0], WindowMinimizeAction)

        intent_max = Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"})
        actions_max = self.registry.create_action(intent_max, window_resolver=self.resolver)
        self.assertIsInstance(actions_max[0], WindowMaximizeAction)

        intent_restore = Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"})
        actions_restore = self.registry.create_action(intent_restore, window_resolver=self.resolver)
        self.assertIsInstance(actions_restore[0], WindowRestoreAction)

    def test_create_action_fails_closed_when_window_resolver_missing(self):
        intent_focus = Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"})
        with self.assertRaises(ValueError) as ctx:
            self.registry.create_action(intent_focus, window_resolver=None)
        self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))


class TestPlannerAndEngineWindowIntegration(BaseWindowActionTestSetup):
    """Test suite validating end-to-end planning and execution pipeline with window actions."""

    def test_planner_creates_valid_plan(self):
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        intent = Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"})

        plan = planner.create_plan(intent)
        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)
        self.assertIsInstance(plan.actions[0], WindowFocusAction)

    def test_planner_plan_validation_fails_on_ambiguous_target(self):
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        intent = Intent(goal="FOCUS_WINDOW", entities={"target": "Report"}, match_mode="title")

        plan = planner.create_plan(intent)
        self.assertFalse(plan.is_valid)
        self.assertIn("Ambiguous target", plan.validation_error)

    def test_execution_engine_executes_window_plan(self):
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}))

        mock_observer = MagicMock()
        mock_observer.observe_state.return_value = {"telemetry_available": True}
        mock_verifier = MagicMock()
        from models import VerificationResult
        mock_verifier.verify.return_value = VerificationResult(
            verified=True,
            status=ExecutionStatus.SUCCESS,
            details="Window focus verified.",
            telemetry_available=True,
        )

        engine = ExecutionEngine(observer=mock_observer, verifier=mock_verifier)
        result = engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(len(result.action_results), 1)
        self.assertTrue(result.action_results[0]["success"])
        self.assertEqual(result.action_results[0]["data"]["hwnd"], 101)

    def test_execution_engine_uninstrumented_reports_not_verified_pending_m5d4(self):
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}))

        engine = ExecutionEngine()
        result = engine.execute_plan(plan)
        # Action succeeded, but verifier reports NOT_VERIFIED pending M5D.4 window verification
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(len(result.action_results), 1)
        self.assertTrue(result.action_results[0]["success"])
        self.assertEqual(result.action_results[0]["data"]["hwnd"], 101)


if __name__ == "__main__":
    unittest.main()
