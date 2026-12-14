"""
ARC Gate 5D Milestone M5D.4 Unit Tests
Window Observation & Verification Architecture.

100% Offline, Deterministic, In-Memory Tests.
ZERO Win32 / ctypes calls, ZERO real OS desktop manipulation, ZERO network calls.
"""

import unittest
from unittest.mock import MagicMock
from typing import Optional, List, Dict, Any

from models import (
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    FailureCategory,
    Intent,
    Plan,
    RiskLevel,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import (
    IWindowResolver,
    MockWindowResolver,
)
from observer import Observer
from verifier import Verifier
from actions import (
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMaximizeAction,
    WindowRestoreAction,
)
from action_registry import ActionRegistry
from planner import Planner
from execution_engine import ExecutionEngine
from arc_engine import ArcEngine


class BaseWindowObservationTestSetup(unittest.TestCase):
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


class TestWindowObserver(BaseWindowObservationTestSetup):
    """Unit tests for Observer window telemetry gathering."""

    def test_observe_window_by_hwnd_success(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_hwnd=101)
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertIsNone(obs["error"])
        self.assertTrue(obs["exists"])
        self.assertEqual(obs["hwnd"], 101)
        self.assertEqual(obs["pid"], 10)
        self.assertEqual(obs["title"], "Untitled - Notepad")
        self.assertTrue(obs["is_visible"])
        self.assertTrue(obs["is_responsive"])
        self.assertFalse(obs["is_foreground"])
        self.assertEqual(obs["display_state"], WindowDisplayState.NORMAL.value)
        self.assertEqual(obs["foreground_hwnd"], 201)

    def test_observe_window_by_title_success(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(expected_title_contains="Notepad")
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertIsNone(obs["error"])
        self.assertTrue(obs["exists"])
        self.assertEqual(obs["hwnd"], 101)
        self.assertEqual(obs["title"], "Untitled - Notepad")

    def test_observe_window_missing_returns_not_found(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(expected_title_contains="Excel")
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertEqual(obs["error"], "WINDOW_NOT_FOUND")
        self.assertFalse(obs["exists"])
        self.assertIsNone(obs["hwnd"])

    def test_observe_window_missing_by_hwnd_returns_not_found(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_hwnd=999)
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertEqual(obs["error"], "WINDOW_NOT_FOUND")
        self.assertFalse(obs["exists"])

    def test_observe_window_invalid_hwnd(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_app="dummy")
        exp.target_hwnd = -10
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertEqual(obs["error"], "INVALID_TARGET")
        self.assertFalse(obs["exists"])

    def test_observe_window_stale_hwnd(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_hwnd=101)
        self.resolver.remove_window(101)
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertEqual(obs["error"], "WINDOW_NOT_FOUND")
        self.assertFalse(obs["exists"])

    def test_observe_window_ambiguous_title_fails_closed(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(expected_title_contains="Report")
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertEqual(obs["error"], "AMBIGUOUS_TARGET")
        self.assertEqual(obs["candidate_hwnds"], [301, 302])
        self.assertIsNone(obs["hwnd"])

    def test_observe_window_empty_title_fails_closed(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_app="valid")
        exp.expected_title_contains = "   "
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertEqual(obs["error"], "INVALID_TARGET")

    def test_observe_window_foreground_status(self):
        observer = Observer(window_resolver=self.resolver)

        # Calculator is foreground (201)
        obs_calc = observer.observe_window_state(ExpectedWindowState(target_hwnd=201))
        self.assertTrue(obs_calc["is_foreground"])
        self.assertEqual(obs_calc["foreground_hwnd"], 201)

        # Notepad is background (101)
        obs_note = observer.observe_window_state(ExpectedWindowState(target_hwnd=101))
        self.assertFalse(obs_note["is_foreground"])
        self.assertEqual(obs_note["foreground_hwnd"], 201)

        # Clear foreground window
        self.resolver.set_foreground_hwnd(None)
        obs_calc_no_fg = observer.observe_window_state(ExpectedWindowState(target_hwnd=201))
        self.assertFalse(obs_calc_no_fg["is_foreground"])
        self.assertIsNone(obs_calc_no_fg["foreground_hwnd"])

    def test_observe_window_display_states(self):
        observer = Observer(window_resolver=self.resolver)

        self.resolver.minimize_window(101)
        obs_min = observer.observe_window_state(ExpectedWindowState(target_hwnd=101))
        self.assertEqual(obs_min["display_state"], WindowDisplayState.MINIMIZED.value)

        self.resolver.maximize_window(101)
        obs_max = observer.observe_window_state(ExpectedWindowState(target_hwnd=101))
        self.assertEqual(obs_max["display_state"], WindowDisplayState.MAXIMIZED.value)

        self.resolver.restore_window(101)
        obs_norm = observer.observe_window_state(ExpectedWindowState(target_hwnd=101))
        self.assertEqual(obs_norm["display_state"], WindowDisplayState.NORMAL.value)

    def test_observe_window_responsiveness(self):
        observer = Observer(window_resolver=self.resolver)

        obs_resp = observer.observe_window_state(ExpectedWindowState(target_hwnd=101))
        self.assertTrue(obs_resp["is_responsive"])

        self.resolver.mark_window_hung(101, hung=True)
        obs_hung = observer.observe_window_state(ExpectedWindowState(target_hwnd=101))
        self.assertFalse(obs_hung["is_responsive"])

    def test_observe_window_read_only_invariance(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_hwnd=101)

        fg_before = self.resolver.get_foreground_window()
        windows_before = dict(self.resolver._windows)

        # Perform multiple observations
        for _ in range(5):
            obs = observer.observe_window_state(exp)
            self.assertTrue(obs["exists"])

        # Invariant: zero mutations occurred in mock resolver
        self.assertEqual(self.resolver.get_foreground_window(), fg_before)
        self.assertEqual(self.resolver._windows, windows_before)

    def test_observe_without_resolver_returns_unavailable(self):
        observer = Observer(window_resolver=None)
        exp = ExpectedWindowState(target_hwnd=101)
        obs = observer.observe_window_state(exp)

        self.assertFalse(obs["telemetry_available"])
        self.assertEqual(obs["error"], "RESOLVER_UNAVAILABLE")

    def test_observe_state_integrates_process_and_window(self):
        observer = Observer(window_resolver=self.resolver)
        exp_state = ExpectedState(
            process_name=None,
            expect_process_running=True,
            description="Test state",
            window_state=ExpectedWindowState(target_hwnd=101)
        )
        full_obs = observer.observe_state(exp_state)

        self.assertTrue(full_obs["telemetry_available"])
        self.assertIn("window", full_obs)
        self.assertEqual(full_obs["window"]["hwnd"], 101)


class TestWindowVerifier(unittest.TestCase):
    """Unit tests for Verifier window evaluation semantics."""

    def setUp(self):
        self.verifier = Verifier()

    def test_verify_focus_success(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                require_foreground=True,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "is_foreground": True,
                "foreground_hwnd": 101,
                "is_visible": True,
                "is_responsive": True,
                "display_state": "NORMAL",
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowFocus")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIn("is foreground", res.matched_conditions[0])

    def test_verify_focus_failure_not_foreground(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                require_foreground=True,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "is_foreground": False,
                "foreground_hwnd": 201,  # Other window is foreground
                "is_visible": True,
                "is_responsive": True,
                "display_state": "NORMAL",
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowFocus")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("NOT foreground", res.details)

    def test_verify_minimize_success(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                expected_display_state=WindowDisplayState.MINIMIZED,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "display_state": WindowDisplayState.MINIMIZED.value,
                "is_visible": True,
                "is_responsive": True,
                "is_foreground": False,
                "foreground_hwnd": None,
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowMinimize")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIn("MINIMIZED", res.matched_conditions[0])

    def test_verify_minimize_failure_wrong_state(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                expected_display_state=WindowDisplayState.MINIMIZED,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "display_state": WindowDisplayState.NORMAL.value,  # Wrong state
                "is_visible": True,
                "is_responsive": True,
                "is_foreground": False,
                "foreground_hwnd": None,
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowMinimize")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("expected 'MINIMIZED'", res.details)

    def test_verify_maximize_success(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                expected_display_state=WindowDisplayState.MAXIMIZED,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "display_state": WindowDisplayState.MAXIMIZED.value,
                "is_visible": True,
                "is_responsive": True,
                "is_foreground": False,
                "foreground_hwnd": None,
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowMaximize")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)

    def test_verify_restore_success(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                expected_display_state=WindowDisplayState.NORMAL,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "display_state": WindowDisplayState.NORMAL.value,
                "is_visible": True,
                "is_responsive": True,
                "is_foreground": False,
                "foreground_hwnd": None,
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowRestore")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)

    def test_verify_missing_window_fails(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(target_hwnd=999)
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": "WINDOW_NOT_FOUND",
                "exists": False,
                "hwnd": 999,
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowFocus")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.category, FailureCategory.APP_NOT_FOUND)

    def test_verify_ambiguous_observation_fails(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(expected_title_contains="Report")
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": "AMBIGUOUS_TARGET",
                "details": "Ambiguous target: 2 windows match 'Report'",
                "exists": True,
                "candidate_hwnds": [301, 302],
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowFocus")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.category, FailureCategory.VERIFICATION_FAILED)

    def test_verify_unknown_display_state_fails(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                expected_display_state=WindowDisplayState.MINIMIZED,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "display_state": WindowDisplayState.UNKNOWN.value,  # Indeterminate
                "is_visible": True,
                "is_responsive": True,
                "is_foreground": False,
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowMinimize")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("unknown or indeterminate", res.details)

    def test_verify_missing_telemetry_reports_not_verified(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(target_hwnd=101)
        )
        obs_data = {
            "telemetry_available": False,
            "window": {
                "telemetry_available": False,
                "error": "RESOLVER_UNAVAILABLE",
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowFocus")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(res.category, FailureCategory.OBSERVATION_FAILED)

    def test_verify_responsiveness_failure(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                require_responsive=True,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "is_responsive": False,  # Hung
                "is_visible": True,
                "is_foreground": False,
                "display_state": "NORMAL",
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowFocus")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("hung / unresponsive", res.details)

    def test_verify_visibility_failure(self):
        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                require_visible=True,
            )
        )
        obs_data = {
            "telemetry_available": True,
            "window": {
                "telemetry_available": True,
                "error": None,
                "exists": True,
                "hwnd": 101,
                "is_visible": False,  # Invisible
                "is_responsive": True,
                "is_foreground": False,
                "display_state": "HIDDEN",
            }
        }
        res = self.verifier.verify(exp_state, obs_data, "WindowFocus")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("NOT visible", res.details)


class TestFalseSuccessEnforcement(BaseWindowObservationTestSetup):
    """
    CRITICAL (Section 7): Action Success Is NOT Verification Success.

    Verifies that when an action executes successfully (exec_success=True),
    but the environment / mock resolver fails to transition to the expected state,
    ARC NEVER reports VERIFIED / SUCCESS.
    """

    def test_false_success_focus_action_fails_verification(self):
        """
        Simulate: WindowFocusAction claims success, but the mock resolver did NOT
        actually switch the foreground window (foreground remains Calculator 201).
        """
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}))

        # Instrument action execution to report success without mutating resolver state
        action = plan.actions[0]
        original_execute = action.execute

        def fake_success_execute():
            # Return success=True, but do NOT call set_foreground_window in the resolver
            return True, "Fake focused window.", {"status": "SUCCESS", "hwnd": 101}

        action.execute = fake_success_execute

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        # Invariant: Action executed successfully
        self.assertEqual(len(result.action_results), 1)
        self.assertTrue(result.action_results[0]["success"])

        # INVARIANT: Verifier MUST NOT report SUCCESS / VERIFIED!
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("NOT foreground", result.message)

    def test_false_success_minimize_action_fails_verification(self):
        """
        Simulate: WindowMinimizeAction claims success, but the window in the resolver
        remains in NORMAL display state.
        """
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"}))

        action = plan.actions[0]

        def fake_success_execute():
            # Returns success without actually updating mock display state
            return True, "Fake minimized.", {"status": "SUCCESS", "hwnd": 101}

        action.execute = fake_success_execute

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertTrue(result.action_results[0]["success"])

        # INVARIANT: Verifier catches unchanged NORMAL state, reports FAILED
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("expected 'MINIMIZED'", result.message)

    def test_false_success_maximize_action_fails_verification(self):
        """
        Simulate: WindowMaximizeAction claims success, but the window in the resolver
        remains in NORMAL display state.
        """
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"}))

        action = plan.actions[0]

        def fake_success_execute():
            return True, "Fake maximized.", {"status": "SUCCESS", "hwnd": 101}

        action.execute = fake_success_execute

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertTrue(result.action_results[0]["success"])
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("expected 'MAXIMIZED'", result.message)

    def test_false_success_restore_action_fails_verification(self):
        """
        Simulate: WindowRestoreAction claims success, but the window in the resolver
        remains MINIMIZED.
        """
        self.resolver.minimize_window(101)
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"}))

        action = plan.actions[0]

        def fake_success_execute():
            return True, "Fake restored.", {"status": "SUCCESS", "hwnd": 101}

        action.execute = fake_success_execute

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertTrue(result.action_results[0]["success"])
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("expected 'NORMAL'", result.message)


class TestExecutionEngineWindowIntegration(BaseWindowObservationTestSetup):
    """End-to-end ExecutionEngine integration tests with window actions, observer, and verifier."""

    def test_execution_engine_focus_verified(self):
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}))

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(len(result.action_results), 1)
        self.assertTrue(result.action_results[0]["success"])
        self.assertEqual(result.action_results[0]["data"]["hwnd"], 101)

        # Confirm verifier confirmed expected foreground invariant
        self.assertEqual(len(result.verification_results), 1)
        self.assertTrue(result.verification_results[0].verified)
        self.assertEqual(result.verification_results[0].status, ExecutionStatus.SUCCESS)
        self.assertIn("is foreground", result.verification_results[0].matched_conditions[0])

    def test_execution_engine_minimize_verified(self):
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"}))

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(len(result.verification_results), 1)
        self.assertTrue(result.verification_results[0].verified)
        self.assertIn("MINIMIZED", result.verification_results[0].matched_conditions[0])

    def test_execution_engine_maximize_verified(self):
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"}))

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(len(result.verification_results), 1)
        self.assertTrue(result.verification_results[0].verified)
        self.assertIn("MAXIMIZED", result.verification_results[0].matched_conditions[0])

    def test_execution_engine_restore_verified(self):
        self.resolver.minimize_window(101)
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"}))

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(len(result.verification_results), 1)
        self.assertTrue(result.verification_results[0].verified)
        self.assertIn("NORMAL", result.verification_results[0].matched_conditions[0])

    def test_execution_engine_action_failure_never_verified(self):
        """If action fails execution (e.g. simulated activation failure), verification does not run or certify."""
        self.resolver.set_activation_failure(101, fail=True)
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}))

        engine = ExecutionEngine(window_resolver=self.resolver)
        result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertEqual(len(result.action_results), 1)
        self.assertFalse(result.action_results[0]["success"])
        # No successful verification results recorded
        self.assertEqual(len(result.verification_results), 0)

    def test_execution_engine_unconfigured_resolver_reports_not_verified(self):
        """ExecutionEngine without window_resolver reports NOT_VERIFIED for window plan."""
        planner = Planner(action_registry=ActionRegistry(), window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}))

        # Engine has NO window_resolver injected
        engine = ExecutionEngine(window_resolver=None)
        result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(len(result.action_results), 1)
        self.assertTrue(result.action_results[0]["success"])
        self.assertFalse(result.verification_results[0].verified)

    def test_execution_engine_preserves_non_window_actions(self):
        """Existing non-window plans remain verified under standard process/file verification."""
        mock_observer = MagicMock()
        mock_observer.observe_state.return_value = {
            "telemetry_available": True,
            "process_checked": "calc.exe",
            "process_running": True,
            "file_checked": None,
            "file_exists": None,
            "window": None,
            "timed_out": False,
        }
        mock_verifier = Verifier()

        engine = ExecutionEngine(observer=mock_observer, verifier=mock_verifier, allow_test_doubles=True)

        mock_action = MagicMock()
        mock_action.name = "AppLaunch"
        mock_action.parameters = {"app_name": "calc"}
        mock_action.validate.return_value = (True, "Valid")
        mock_action.execute.return_value = (True, "Launched", {"app": "calc"})
        mock_action.get_expected_state.return_value = ExpectedState(
            process_name="calc.exe",
            expect_process_running=True,
            window_state=None,
        )

        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "calc"}))
        plan.actions = [mock_action]

        result = engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.verification_results[0].verified)


class TestArcEngineWindowObservationIntegration(BaseWindowObservationTestSetup):
    """Integration tests verifying ArcEngine DI propagation."""

    def test_arc_engine_window_resolver_di_propagation(self):
        engine = ArcEngine(window_resolver=self.resolver)
        self.assertIs(engine.planner.window_resolver, self.resolver)
        self.assertIs(engine.execution_engine.window_resolver, self.resolver)
        self.assertIs(engine.execution_engine.observer.window_resolver, self.resolver)


if __name__ == "__main__":
    unittest.main()
