"""
ARC Gate 5D Milestone M5D.9 Unit Tests
Real Windows Window Maximize Action + Independent Verification.

COVERS:
1. Mock Testing: Deterministic maximize state transitions, failure modes, and target integrity.
2. False-Success Tests: Independent verification guarantees that action success is never assumed.
3. Native API Boundary Tests: Controlled ctypes test doubles for Win32 User32 ShowWindow(SW_MAXIMIZE=3).
4. Pipeline Integration: End-to-end ArcEngine execution (User Intent -> Plan -> Action -> Execution -> Observation -> Verification).
"""

import sys
import unittest
from unittest.mock import MagicMock, patch
from typing import List, Optional

from models import (
    AmbiguousWindowError,
    ExecutionResult,
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    FailureCategory,
    Intent,
    Plan,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import (
    IWindowResolver,
    MockWindowResolver,
    resolve_unique_window,
    require_window_resolver,
)
from windows_resolver import WindowsApiResolver
from actions import (
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMaximizeAction,
    WindowRestoreAction,
)
from observer import Observer
from verifier import Verifier
from execution_engine import ExecutionEngine
from arc_engine import ArcEngine
from action_registry import ActionRegistry
from planner import Planner


class BaseMaximizeActionTestSetup(unittest.TestCase):
    """Shared test fixture providing standard mock windows."""

    def setUp(self):
        self.resolver = MockWindowResolver()

        # Window 101: Normal Notepad (target for maximize)
        self.w_notepad_normal = WindowInfo(
            hwnd=101,
            pid=1001,
            title="Untitled - Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        # Window 201: Already Maximized Calculator
        self.w_calc_maximized = WindowInfo(
            hwnd=201,
            pid=2001,
            title="Calculator",
            class_name="CalcFrame",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.MAXIMIZED,
            is_foreground=True,
        )
        # Window 301: Normal Project Report
        self.w_report1_normal = WindowInfo(
            hwnd=301,
            pid=3001,
            title="Project Report - Word",
            class_name="OpusApp",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        # Window 302: Normal Financial Report
        self.w_report2_normal = WindowInfo(
            hwnd=302,
            pid=3002,
            title="Financial Report - Word",
            class_name="OpusApp",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        # Window 401: Minimized App
        self.w_minimized = WindowInfo(
            hwnd=401,
            pid=4001,
            title="Running Dashboard",
            class_name="DashClass",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.MINIMIZED,
            is_foreground=False,
        )
        # Window 501: Hidden App
        self.w_hidden = WindowInfo(
            hwnd=501,
            pid=5001,
            title="Hidden Background Tool",
            class_name="ToolClass",
            is_visible=False,
            is_responsive=True,
            display_state=WindowDisplayState.HIDDEN,
            is_foreground=False,
        )

        self.resolver.add_window(self.w_notepad_normal)
        self.resolver.add_window(self.w_calc_maximized)
        self.resolver.add_window(self.w_report1_normal)
        self.resolver.add_window(self.w_report2_normal)
        self.resolver.add_window(self.w_minimized)
        self.resolver.add_window(self.w_hidden)


# =============================================================================
# 1. Mock Testing: Deterministic Maximize Invariants & Failure Conditions
# =============================================================================

class TestMockMaximizeAction(BaseMaximizeActionTestSetup):
    """Test suite covering M5D.9 requirements for successful maximize and failure modes."""

    def test_successful_maximize_normal_window(self):
        """Maximize a normal window: resulting state is MAXIMIZED, visible, and responsive."""
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["hwnd"], 101)
        self.assertEqual(data["display_state"], WindowDisplayState.MAXIMIZED.value)

        # Invariants: window exists, is visible, and display_state is MAXIMIZED
        updated = self.resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(updated)
        self.assertEqual(updated.display_state, WindowDisplayState.MAXIMIZED)
        self.assertTrue(updated.is_visible)

    def test_target_already_maximized_needs_nothing(self):
        """An already maximized window is as asked (M33). Nothing is sent to it."""
        action = WindowMaximizeAction(target="Calculator", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid, val_msg)
        with patch.object(self.resolver, "maximize_window") as sent:
            succ, msg, data = action.execute()
        self.assertTrue(succ, msg)
        self.assertEqual((data["status"], data["already"]), ("SUCCESS", True))
        sent.assert_not_called()

    def test_hidden_target_refused(self):
        """Hidden/invisible windows cannot be maximized."""
        action = WindowMaximizeAction(target="Hidden Background Tool", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Cannot maximize hidden window", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "WINDOW_HIDDEN")
        self.assertEqual(data["hwnd"], 501)

    def test_invalid_hwnd(self):
        """Invalid HWND values fail closed."""
        for inv in ("0", "-1", "999999", "   ", ""):
            action = WindowMaximizeAction(target=inv, window_resolver=self.resolver)
            valid, _ = action.validate()
            self.assertFalse(valid)
            succ, msg, data = action.execute()
            self.assertFalse(succ)
            self.assertIn(data["status"], ("INVALID_TARGET", "WINDOW_NOT_FOUND"))

    def test_stale_hwnd_disappears_after_validation(self):
        """Window closes/disappears after validation before execution."""
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        # Window closes externally
        self.resolver.remove_window(101)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "STALE_TARGET")
        self.assertEqual(data["hwnd"], 101)

    def test_ambiguous_title(self):
        """Ambiguous target title fails closed."""
        action = WindowMaximizeAction(target="Report", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous target", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        self.assertEqual(data["candidates"], [301, 302])

    def test_target_state_changes_externally_before_execution(self):
        """Target state changes externally (e.g. maximized by user) between validate and execute."""
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        # Target becomes MAXIMIZED externally
        self.resolver.set_window_display_state(101, WindowDisplayState.MAXIMIZED)

        with patch.object(self.resolver, "maximize_window") as sent:
            succ, msg, data = action.execute()
        self.assertTrue(succ, msg)
        self.assertEqual((data["status"], data["already"]), ("SUCCESS", True))
        sent.assert_not_called()

    def test_native_api_failure_returns_action_failed(self):
        """Resolver/API failure during maximize returns ACTION_FAILED."""
        self.resolver.set_activation_failure(101, fail=True)
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "ACTION_FAILED")
        self.assertEqual(data["hwnd"], 101)

    def test_dependency_injection_behavior(self):
        """WindowMaximizeAction requires explicit IWindowResolver injection."""
        with self.assertRaises(ValueError) as ctx:
            WindowMaximizeAction(target="Notepad", window_resolver=None)
        self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))

        with self.assertRaises(TypeError) as ctx2:
            WindowMaximizeAction(target="Notepad", window_resolver=12345)
        self.assertIn("must implement IWindowResolver", str(ctx2.exception))


# =============================================================================
# 2. False-Success Protection & Independent Verification
# =============================================================================

class TestFalseSuccessEnforcement(BaseMaximizeActionTestSetup):
    """Verifies that action success is NEVER assumed without independent observation."""

    def test_api_reports_success_but_target_remains_normal(self):
        """
        API returns True, but window state does not actually change (stays NORMAL).
        Observer and Verifier independently detect mismatch and fail execution.
        """
        self.resolver.set_simulate_false_success(101, enable=True)

        obs = Observer(window_resolver=self.resolver)
        ver = Verifier()
        engine = ExecutionEngine(observer=obs, verifier=ver, window_resolver=self.resolver)

        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="maximize Notepad"), actions=[action], is_valid=True)

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertFalse(res.verification_results[0].verified)
        self.assertIn(
            "Window display state is 'NORMAL', expected 'MAXIMIZED'",
            res.verification_results[0].unmatched_conditions
        )

    def test_api_reports_success_but_wrong_hwnd_maximized(self):
        """API reports success, but wrong HWND maximized while target remains NORMAL."""
        class WrongHwndMaximizeResolver(MockWindowResolver):
            def maximize_window(self, hwnd: int) -> bool:
                # Maximizes HWND 301 instead of requested HWND 101
                super().maximize_window(301)
                return True

        wrong_res = WrongHwndMaximizeResolver()
        wrong_res.add_window(self.w_notepad_normal)
        wrong_res.add_window(self.w_report1_normal)

        obs = Observer(window_resolver=wrong_res)
        ver = Verifier()
        engine = ExecutionEngine(observer=obs, verifier=ver, window_resolver=wrong_res)

        action = WindowMaximizeAction(target="Notepad", window_resolver=wrong_res)
        plan = Plan(intent=Intent(goal="maximize Notepad"), actions=[action], is_valid=True)

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertFalse(res.verification_results[0].verified)

    def test_independent_verifier_rejects_false_success_telemetry(self):
        """Verifier independently rejects telemetry that contradicts expected state."""
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        exp = action.get_expected_state()

        # Telemetry where display_state is still NORMAL
        telemetry = {
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "display_state": "NORMAL",
                "is_visible": True,
                "is_responsive": True,
                "is_foreground": False,
            }
        }
        verifier = Verifier()
        v_res = verifier.verify(expected_state=exp, observation_data=telemetry, action_name="WindowMaximize")
        self.assertFalse(v_res.verified)
        self.assertEqual(v_res.status, ExecutionStatus.FAILED)
        self.assertEqual(v_res.category, FailureCategory.VERIFICATION_FAILED)


# =============================================================================
# 3. Native API Boundary Tests: WindowsApiResolver
# =============================================================================

class TestWindowsApiResolverNativeMaximizeBoundary(unittest.TestCase):
    """
    Deterministic native boundary tests using injected ctypes User32 test doubles.
    Verifies ShowWindow(SW_MAXIMIZE=3) handling, error bounds, and opt-in guards.
    """

    def setUp(self):
        self.mock_user32 = MagicMock()
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.IsWindowVisible.return_value = 1
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0  # Not maximized initially
        self.mock_user32.IsHungAppWindow.return_value = 0
        self.mock_user32.GetWindowThreadProcessId.return_value = 100
        self.mock_user32.GetWindowTextLengthW.return_value = 64
        self.mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", f"Window-{h}")
        self.mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "SampleClass")
        self.mock_user32.GetForegroundWindow.return_value = 100
        self.mock_user32.ShowWindow.return_value = 1
        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.return_value = 0

    def test_real_maximize_disabled_by_default(self):
        """Maximize mutation is disabled by default on WindowsApiResolver (allow_maximize=False)."""
        default_resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        res = default_resolver.maximize_window(100)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

        engine = ArcEngine()
        self.assertIsNone(engine.window_resolver)

    def test_native_maximize_success(self):
        """Opted-in resolver executes native ShowWindow(hwnd, 3) (SW_MAXIMIZE)."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        self.mock_user32.ShowWindow.return_value = 1
        res = resolver.maximize_window(100)
        self.assertTrue(res)
        self.mock_user32.ShowWindow.assert_called_once_with(100, 3)

    def test_native_maximize_already_zoomed_window_refused(self):
        """Already zoomed (maximized) window is refused for native maximize."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        self.mock_user32.IsZoomed.return_value = 1  # Already maximized
        res = resolver.maximize_window(100)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_maximize_api_failure_returns_false(self):
        """Native ShowWindow returning 0 reports failure."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        self.mock_user32.ShowWindow.return_value = 0
        res = resolver.maximize_window(100)
        self.assertFalse(res)

    def test_native_maximize_nonexistent_hwnd(self):
        """Nonexistent HWND fails closed."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        self.mock_user32.IsWindow.return_value = 0
        res = resolver.maximize_window(999)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_maximize_invisible_window_rejected(self):
        """Invisible window cannot be maximized."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        self.mock_user32.IsWindowVisible.return_value = 0
        res = resolver.maximize_window(100)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_maximize_invalid_hwnds(self):
        """Invalid HWND values fail closed."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        self.assertFalse(resolver.maximize_window(0))
        self.assertFalse(resolver.maximize_window(-5))
        self.assertFalse(resolver.maximize_window("invalid"))
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_maximize_api_exception_fails_closed(self):
        """Exception during native ShowWindow call fails closed."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        self.mock_user32.ShowWindow.side_effect = RuntimeError("User32 crash")
        res = resolver.maximize_window(100)
        self.assertFalse(res)

    def test_display_state_maximized_delegates_to_maximize_window(self):
        """set_window_display_state(hwnd, WindowDisplayState.MAXIMIZED) delegates to maximize_window."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_maximize=True)
        res = resolver.set_window_display_state(100, WindowDisplayState.MAXIMIZED)
        self.assertTrue(res)
        self.mock_user32.ShowWindow.assert_called_once_with(100, 3)


# =============================================================================
# 4. Pipeline Integration: ArcEngine with Planner & ExecutionEngine
# =============================================================================

class TestPipelineIntegrationWithMaximize(unittest.TestCase):
    """
    Verifies end-to-end ARC execution pipeline:
    User Intent -> Plan -> Action -> Execution -> Observation -> Verification
    """

    def setUp(self):
        self.resolver = MockWindowResolver()
        self.w_notepad = WindowInfo(
            hwnd=101, pid=1001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.resolver.add_window(self.w_notepad)

    def test_pipeline_intent_to_verified_maximize(self):
        """
        Prove: User Intent -> Plan -> Action -> Execution -> Observation -> Verification
        """
        engine = ArcEngine(window_resolver=self.resolver)

        intent = Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"})
        plan = engine.planner.create_plan(intent)

        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)
        self.assertIsInstance(plan.actions[0], WindowMaximizeAction)

        exec_res = engine.execution_engine.execute_plan(plan)
        self.assertEqual(exec_res.status, ExecutionStatus.SUCCESS)
        self.assertTrue(exec_res.verification_results[0].verified)
        self.assertIn(
            "Window display state is MAXIMIZED",
            exec_res.verification_results[0].matched_conditions
        )

        # Confirm post-state in resolver
        updated = self.resolver.get_window_by_hwnd(101)
        self.assertEqual(updated.display_state, WindowDisplayState.MAXIMIZED)

    def test_pipeline_maximize_intent_synonym(self):
        """Intent goal 'MAXIMIZE' maps to WindowMaximizeAction through ActionRegistry."""
        registry = ActionRegistry()
        actions = registry.create_action(
            Intent(goal="MAXIMIZE", entities={"target": "Notepad"}),
            window_resolver=self.resolver,
        )
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], WindowMaximizeAction)


if __name__ == "__main__":
    unittest.main()
