"""
ARC Gate 5D Milestone M5D.7 Unit Tests
Real Windows Window Minimize Action + Independent Verification.

COVERS:
1. Mock Testing: Deterministic minimize state transitions, failure modes, and target integrity (Tests 1-9, 13-14).
2. False-Success Tests: Independent verification guarantees that action success is never assumed (Tests 10-12).
3. Native API Boundary Tests: Controlled ctypes test doubles for Win32 User32 ShowWindow(SW_MINIMIZE) (Tests 1-3, 15).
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


class BaseMinimizeActionTestSetup(unittest.TestCase):
    """Shared test fixture providing standard mock windows."""

    def setUp(self):
        self.resolver = MockWindowResolver()

        # Window 101: Notepad (NORMAL, visible, responsive, not foreground)
        self.w_notepad = WindowInfo(
            hwnd=101,
            pid=1001,
            title="Untitled - Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        # Window 201: Calculator (NORMAL, visible, responsive, active foreground)
        self.w_calc = WindowInfo(
            hwnd=201,
            pid=2001,
            title="Calculator",
            class_name="CalcFrame",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        # Window 301: Project Report (NORMAL, visible, responsive, not foreground)
        self.w_report1 = WindowInfo(
            hwnd=301,
            pid=3001,
            title="Project Report - Word",
            class_name="OpusApp",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        # Window 302: Financial Report (NORMAL, visible, responsive, not foreground)
        self.w_report2 = WindowInfo(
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
            title="Minimized Background Task",
            class_name="TaskClass",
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

        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)
        self.resolver.add_window(self.w_report1)
        self.resolver.add_window(self.w_report2)
        self.resolver.add_window(self.w_minimized)
        self.resolver.add_window(self.w_hidden)


# =============================================================================
# 1. Mock Testing: Deterministic In-Memory Minimize Invariants
# =============================================================================

class TestMockMinimizeAction(BaseMinimizeActionTestSetup):
    """Test suite covering M5D.7 requirements 1-9, 13-14."""

    def test_1_successful_minimize_execution(self):
        """Test 1: Successful minimize execution on a normal visible window."""
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["hwnd"], 101)
        self.assertEqual(data["display_state"], WindowDisplayState.MINIMIZED.value)

        # Invariant: Target window is now MINIMIZED in resolver
        updated = self.resolver.get_window_by_hwnd(101)
        self.assertEqual(updated.display_state, WindowDisplayState.MINIMIZED)
        self.assertFalse(updated.is_foreground)

    def test_1b_minimizing_foreground_window_demotes_foreground(self):
        """Minimizing the foreground window (Calculator HWND 201) clears foreground."""
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)
        action = WindowMinimizeAction(target="Calculator", window_resolver=self.resolver)
        succ, _, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["hwnd"], 201)

        # Invariant: No window has foreground focus once foreground window is minimized
        self.assertIsNone(self.resolver.get_foreground_window())
        updated = self.resolver.get_window_by_hwnd(201)
        self.assertEqual(updated.display_state, WindowDisplayState.MINIMIZED)
        self.assertFalse(updated.is_foreground)

    def test_2_native_api_failure(self):
        """Test 2: Resolver/API failure returns False and ACTION_FAILED."""
        self.resolver.set_activation_failure(101, fail=True)
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "ACTION_FAILED")
        self.assertEqual(data["hwnd"], 101)

    def test_3_invalid_hwnd(self):
        """Test 3: Invalid HWND targets fail closed."""
        for inv_target in ("0", "-1", "999999", "   ", ""):
            action = WindowMinimizeAction(target=inv_target, window_resolver=self.resolver)
            valid, _ = action.validate()
            self.assertFalse(valid)
            succ, msg, data = action.execute()
            self.assertFalse(succ)
            self.assertIn(data["status"], ("INVALID_TARGET", "WINDOW_NOT_FOUND"))

    def test_4_stale_hwnd(self):
        """Test 4: Target window closes after validation, before execution."""
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        # Window closes / handle becomes stale
        self.resolver.remove_window(101)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "STALE_TARGET")
        self.assertEqual(data["hwnd"], 101)

    def test_5_ambiguous_title(self):
        """Test 5: Ambiguous query matching multiple windows fails closed."""
        action = WindowMinimizeAction(target="Report", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous target", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        self.assertEqual(data["candidates"], [301, 302])

    def test_6_hidden_target_refusal(self):
        """Test 6: Hidden/invisible windows are refused for minimize."""
        action = WindowMinimizeAction(target="Hidden Background Tool", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Cannot minimize hidden window", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "WINDOW_HIDDEN")
        self.assertEqual(data["hwnd"], 501)

    def test_7_already_minimized_target_needs_nothing(self):
        """Test 7: An already minimized window is as asked (M33). Nothing is sent to it."""
        action = WindowMinimizeAction(target="Minimized Background Task", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertTrue(valid, val_msg)

        with patch.object(self.resolver, "minimize_window") as sent:
            succ, msg, data = action.execute()
        self.assertTrue(succ, msg)
        self.assertEqual((data["status"], data["already"]), ("SUCCESS", True))
        sent.assert_not_called()
        self.assertEqual(data["hwnd"], 401)

    def test_8_target_disappears_before_execution(self):
        """Test 8: Target disappears before execution."""
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        self.resolver.remove_window(101)
        valid, _ = action.validate()
        self.assertFalse(valid)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "WINDOW_NOT_FOUND")

    def test_9_target_state_changes_before_execution(self):
        """Test 9: Target state changes to MINIMIZED between validation and execution."""
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        # Another process/user minimizes Notepad before action execution
        self.resolver.minimize_window(101)

        with patch.object(self.resolver, "minimize_window") as sent:
            succ, msg, data = action.execute()
        self.assertTrue(succ, msg)
        self.assertEqual((data["status"], data["already"]), ("SUCCESS", True))
        sent.assert_not_called()

    def test_13_dependency_injection_behavior(self):
        """Test 13: WindowMinimizeAction requires explicit IWindowResolver injection."""
        with self.assertRaises(ValueError) as ctx:
            WindowMinimizeAction(target="Notepad", window_resolver=None)
        self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))

        with self.assertRaises(TypeError) as ctx2:
            WindowMinimizeAction(target="Notepad", window_resolver="invalid_resolver")
        self.assertIn("must implement IWindowResolver", str(ctx2.exception))

    def test_14_mock_resolver_behavior(self):
        """Test 14: MockWindowResolver enforces state invariants on minimize."""
        self.resolver.minimize_window(101)
        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual(w.display_state, WindowDisplayState.MINIMIZED)
        self.assertFalse(w.is_foreground)
        self.assertTrue(w.is_visible)


# =============================================================================
# 2. False-Success & Verification Tests (Tests 10-12)
# =============================================================================

class TestFalseSuccessEnforcement(BaseMinimizeActionTestSetup):
    """Verifies that action success is NEVER assumed without independent observation."""

    def test_10_api_reports_success_but_target_remains_normal(self):
        """
        Test 10: Native/mock API returns success (True), but the target window
        remains in NORMAL display state (focus/state did not actually change).
        The execution engine must mark the step FAILED with VERIFICATION_FAILED.
        """
        self.resolver.set_simulate_false_success(101, enable=True)

        obs = Observer(window_resolver=self.resolver)
        ver = Verifier()
        engine = ExecutionEngine(observer=obs, verifier=ver, window_resolver=self.resolver)

        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="minimize Notepad"), actions=[action], is_valid=True)

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertFalse(res.verification_results[0].verified)
        self.assertIn(
            "Window display state is 'NORMAL', expected 'MINIMIZED'",
            res.verification_results[0].unmatched_conditions
        )

    def test_11_api_reports_success_but_wrong_hwnd_changes_state(self):
        """
        Test 11: API reports success, but wrong HWND changes state (e.g. HWND 201 minimizes
        instead of target HWND 101). Verifier must detect mismatch and reject.
        """
        class WrongHwndResolver(MockWindowResolver):
            def minimize_window(self, hwnd: int) -> bool:
                # Wrongly minimizes HWND 201 instead of requested hwnd 101
                super().minimize_window(201)
                return True

        wrong_res = WrongHwndResolver()
        wrong_res.add_window(self.w_notepad)
        wrong_res.add_window(self.w_calc)

        obs = Observer(window_resolver=wrong_res)
        ver = Verifier()
        engine = ExecutionEngine(observer=obs, verifier=ver, window_resolver=wrong_res)

        action = WindowMinimizeAction(target="Notepad", window_resolver=wrong_res)
        plan = Plan(intent=Intent(goal="minimize Notepad"), actions=[action], is_valid=True)

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertFalse(res.verification_results[0].verified)

    def test_12_independent_verification_detects_failure(self):
        """
        Test 12: Independent verification directly rejects a false-success observation.
        """
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        exp = action.get_expected_state()

        # Telemetry where display_state is NORMAL rather than MINIMIZED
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
        v_res = verifier.verify(expected_state=exp, observation_data=telemetry, action_name="WindowMinimize")
        self.assertFalse(v_res.verified)
        self.assertEqual(v_res.status, ExecutionStatus.FAILED)
        self.assertEqual(v_res.category, FailureCategory.VERIFICATION_FAILED)


# =============================================================================
# 3. Native API Boundary Tests: WindowsApiResolver (Tests 1-3, 15)
# =============================================================================

class TestWindowsApiResolverNativeMinimizeBoundary(unittest.TestCase):
    """
    Deterministic native boundary tests using injected ctypes User32 test doubles.
    Verifies ShowWindow(SW_MINIMIZE) handling, error bounds, and opt-in guards.
    """

    def setUp(self):
        self.mock_user32 = MagicMock()
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.IsWindowVisible.return_value = 1
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0
        self.mock_user32.IsHungAppWindow.return_value = 0
        self.mock_user32.GetWindowThreadProcessId.return_value = 100
        self.mock_user32.GetWindowTextLengthW.return_value = 64
        self.mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", f"Window-{h}")
        self.mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "SampleClass")
        self.mock_user32.GetForegroundWindow.return_value = 100
        self.mock_user32.ShowWindow.return_value = 1
        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.return_value = 0

    def test_15_real_resolver_disabled_by_default(self):
        """
        Test 15: Real Windows resolver has allow_minimize=False by default (fail-closed).
        ArcEngine has window_resolver=None by default.
        """
        default_resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        # Calling minimize without explicit authorization fails closed
        res = default_resolver.minimize_window(100)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

        engine = ArcEngine()
        self.assertIsNone(engine.window_resolver)

    def test_native_minimize_success(self):
        """Opted-in resolver executes native ShowWindow(hwnd, 6)."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.mock_user32.ShowWindow.return_value = 1
        res = resolver.minimize_window(100)
        self.assertTrue(res)
        self.mock_user32.ShowWindow.assert_called_once_with(100, 6)

    def test_native_minimize_api_failure_returns_false(self):
        """Native ShowWindow returning 0 reports failure."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.mock_user32.ShowWindow.return_value = 0
        res = resolver.minimize_window(100)
        self.assertFalse(res)

    def test_native_minimize_nonexistent_hwnd(self):
        """Non-existent HWND fails closed without calling ShowWindow."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.mock_user32.IsWindow.return_value = 0
        res = resolver.minimize_window(999)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_minimize_invisible_window_rejected(self):
        """Invisible window cannot be minimized."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.mock_user32.IsWindowVisible.return_value = 0
        res = resolver.minimize_window(100)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_minimize_already_minimized_rejected(self):
        """Already minimized window (IsIconic=1) is rejected."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.mock_user32.IsIconic.return_value = 1
        res = resolver.minimize_window(100)
        self.assertFalse(res)
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_minimize_invalid_hwnds(self):
        """Invalid HWND values fail closed."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.assertFalse(resolver.minimize_window(0))
        self.assertFalse(resolver.minimize_window(-10))
        self.assertFalse(resolver.minimize_window("not-an-int"))
        self.mock_user32.ShowWindow.assert_not_called()

    def test_native_minimize_api_exception_fails_closed(self):
        """Unexpected exception in native API fails closed."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.mock_user32.ShowWindow.side_effect = RuntimeError("Native crash")
        res = resolver.minimize_window(100)
        self.assertFalse(res)

    def test_prohibited_mutations_remain_fail_closed(self):
        """Maximize and restore remain strictly prohibited in M5D.7."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_minimize=True)
        self.assertFalse(resolver.maximize_window(100))
        self.assertFalse(resolver.restore_window(100))
        self.assertFalse(resolver.set_window_display_state(100, WindowDisplayState.MAXIMIZED))
        self.assertFalse(resolver.set_window_display_state(100, WindowDisplayState.NORMAL))


# =============================================================================
# 4. Pipeline Integration: ArcEngine with Planner & ExecutionEngine
# =============================================================================

class TestPipelineIntegrationWithMinimize(unittest.TestCase):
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

    def test_pipeline_intent_to_verified_minimize(self):
        """
        Prove: User Intent -> Plan -> Action -> Execution -> Observation -> Verification
        """
        engine = ArcEngine(window_resolver=self.resolver)

        intent = Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"})
        plan = engine.planner.create_plan(intent)

        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)
        self.assertIsInstance(plan.actions[0], WindowMinimizeAction)

        exec_res = engine.execution_engine.execute_plan(plan)
        self.assertEqual(exec_res.status, ExecutionStatus.SUCCESS)
        self.assertTrue(exec_res.verification_results[0].verified)
        self.assertIn(
            "Window display state is MINIMIZED",
            exec_res.verification_results[0].matched_conditions
        )

        # Confirm post-state in resolver
        updated = self.resolver.get_window_by_hwnd(101)
        self.assertEqual(updated.display_state, WindowDisplayState.MINIMIZED)

    def test_pipeline_minimize_intent_synonym(self):
        """Intent goal 'MINIMIZE' maps to WindowMinimizeAction through ActionRegistry."""
        registry = ActionRegistry()
        actions = registry.create_action(
            Intent(goal="MINIMIZE", entities={"target": "Notepad"}),
            window_resolver=self.resolver,
        )
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], WindowMinimizeAction)


if __name__ == "__main__":
    unittest.main()
