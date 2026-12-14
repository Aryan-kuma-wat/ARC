"""
ARC Gate 5D Milestone M5D.10 Unit Tests
Safe Window Close Capability (Mock-First Implementation).

COVERS:
1. Action Tests: Validation, execution revalidation, target integrity, identity change detection.
2. Resolver Tests: Mock resolver determinism, close refusal, delayed closure, prompt blocking, false success.
3. Observer & Verifier Tests: Independent verification, closure confirmation, timeout, failure, and NOT_VERIFIED.
4. Native Boundary Tests: WindowsApiResolver ctypes doubles, explicit opt-in guard (allow_close=False default), WM_CLOSE via PostMessageW.
5. Pipeline Integration: End-to-end ArcEngine execution (Intent -> Plan -> Action -> Execution -> Observation -> Verification).
6. Safety Tests: Zero force-termination, zero dialog interaction, zero mutation on ambiguous/invalid targets.
"""

import os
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
    require_window_resolver,
)
from windows_resolver import WindowsApiResolver
from actions import (
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMaximizeAction,
    WindowRestoreAction,
    WindowCloseAction,
)
from observer import Observer
from verifier import Verifier
from execution_engine import ExecutionEngine
from arc_engine import ArcEngine
from action_registry import ActionRegistry
from planner import Planner


class BaseCloseActionTestSetup(unittest.TestCase):
    """Shared test fixture providing standard mock windows."""

    def setUp(self):
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.resolver = MockWindowResolver()

        # Window 101: Normal Notepad (target for close)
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
        # Window 201: Active Calculator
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
        # Window 301: Project Report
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
        # Window 302: Financial Report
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

        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)
        self.resolver.add_window(self.w_report1)
        self.resolver.add_window(self.w_report2)

    def tearDown(self):
        self._env_patch.stop()


# =============================================================================
# 1. Action Tests: Validation, Integrity & Error Boundaries
# =============================================================================

class TestWindowCloseAction(BaseCloseActionTestSetup):
    """Test suite covering WindowCloseAction mechanics and target integrity."""

    def test_successful_action_validation_and_execution(self):
        """Action validates target and dispatches close request through resolver."""
        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)
        self.assertEqual(action.validated_pid, 1001)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["hwnd"], 101)

        # Window was closed and removed in normal mock
        self.assertIsNone(self.resolver.get_window_by_hwnd(101))

    def test_invalid_target_fails_closed(self):
        """Invalid target queries (empty, negative, nonexistent) fail closed."""
        for inv in ("", "   ", "0", "-1", "999999"):
            action = WindowCloseAction(target=inv, window_resolver=self.resolver)
            valid, msg = action.validate()
            self.assertFalse(valid)
            succ, msg, data = action.execute()
            self.assertFalse(succ)
            self.assertIn(data["status"], ("INVALID_TARGET", "WINDOW_NOT_FOUND"))

    def test_ambiguous_target_fails_closed(self):
        """Ambiguous target title fails closed and reports candidates."""
        action = WindowCloseAction(target="Report", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous target", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        self.assertEqual(data["candidates"], [301, 302])

    def test_stale_hwnd_disappears_after_validation(self):
        """Window closes/disappears between validation and execution."""
        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        # Window closes externally before execution
        self.resolver.remove_window(101)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "STALE_TARGET")
        self.assertEqual(data["hwnd"], 101)

    def test_target_identity_change_detected_and_refused(self):
        """Target PID changes between validation and execution (handle recycling)."""
        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.validated_pid, 1001)

        # HWND 101 is reused by another process (PID 9999)
        recycled = WindowInfo(
            hwnd=101,
            pid=9999,
            title="Untitled - Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.resolver.add_window(recycled)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "IDENTITY_CHANGED")
        self.assertIn("identity changed", msg)

    def test_dependency_injection_behavior(self):
        """WindowCloseAction requires explicit IWindowResolver injection."""
        with self.assertRaises(ValueError) as ctx:
            WindowCloseAction(target="Notepad", window_resolver=None)
        self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))

        with self.assertRaises(TypeError) as ctx2:
            WindowCloseAction(target="Notepad", window_resolver="invalid_resolver")
        self.assertIn("must implement IWindowResolver", str(ctx2.exception))


# =============================================================================
# 2. Mock Resolver Tests: Failure Modes & Edge Cases
# =============================================================================

class TestMockResolverCloseBehaviors(BaseCloseActionTestSetup):
    """Test suite covering MockWindowResolver deterministic close simulation."""

    def test_close_refusal_by_application(self):
        """Resolver simulates application refusing to close."""
        self.resolver.set_close_failure(101, fail=True)
        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "ACTION_FAILED")
        self.assertIsNotNone(self.resolver.get_window_by_hwnd(101))

    def test_delayed_closure_simulation(self):
        """Resolver simulates delayed closure across probes."""
        self.resolver.set_delayed_close(101, delay_probes=1)
        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        succ, _, _ = action.execute()
        self.assertTrue(succ)

        # First probe: window still present
        probe1 = self.resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(probe1)

        # Second probe: countdown reached 0, window closed
        probe2 = self.resolver.get_window_by_hwnd(101)
        self.assertIsNone(probe2)

    def test_prompt_blocked_closure_simulation(self):
        """Resolver simulates closure blocked by unsaved changes prompt."""
        self.resolver.set_prompt_blocked(101, blocked=True)
        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        succ, _, _ = action.execute()
        self.assertTrue(succ)

        # Window remains present and is unresponsive / prompt-blocked
        w = self.resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(w)
        self.assertFalse(self.resolver.is_window_responsive(101))


# =============================================================================
# 3. Observer & Verifier Tests: Independent Verification & False Success
# =============================================================================

class TestObserverAndVerifierClose(BaseCloseActionTestSetup):
    """Test suite covering independent observation and verification for window close."""

    def test_verified_immediate_close(self):
        """Observer and Verifier confirm window closed immediately."""
        obs = Observer(window_resolver=self.resolver)
        ver = Verifier()

        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        action.validate()
        action.execute()

        exp_state = action.get_expected_state()
        telemetry = obs.observe_state(exp_state)
        v_res = ver.verify(expected_state=exp_state, observation_data=telemetry, action_name="WindowClose")

        self.assertTrue(v_res.verified)
        self.assertEqual(v_res.status, ExecutionStatus.SUCCESS)
        self.assertIn("is confirmed closed", v_res.matched_conditions[0])

    def test_verified_delayed_close(self):
        """Observer bounded polling catches delayed window closure within timeout."""
        self.resolver.set_delayed_close(101, delay_probes=2)
        obs = Observer(window_resolver=self.resolver)
        ver = Verifier()

        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        action.validate()
        action.execute()

        exp_state = action.get_expected_state()
        telemetry = obs.observe_state(exp_state)
        v_res = ver.verify(expected_state=exp_state, observation_data=telemetry, action_name="WindowClose")

        self.assertTrue(v_res.verified)
        self.assertEqual(v_res.status, ExecutionStatus.SUCCESS)

    def test_failed_closure_window_still_present(self):
        """Window remains present after close request: Verifier reports FAILED."""
        # False-success: resolver returns True but does not remove window
        self.resolver.set_simulate_false_success(101, enable=True)
        obs = Observer(window_resolver=self.resolver)
        ver = Verifier()

        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        action.validate()
        succ, _, _ = action.execute()
        self.assertTrue(succ)  # Action claimed success

        exp_state = action.get_expected_state()
        # Set short timeout for test
        exp_state.window_state.timeout_seconds = 0.05
        telemetry = obs.observe_state(exp_state)
        v_res = ver.verify(expected_state=exp_state, observation_data=telemetry, action_name="WindowClose")

        # Independent verification catches false-success
        self.assertFalse(v_res.verified)
        self.assertEqual(v_res.status, ExecutionStatus.FAILED)
        self.assertEqual(v_res.category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("remained open / present", v_res.unmatched_conditions[0])

    def test_failed_closure_prompt_blocks_close(self):
        """Save prompt blocks close: Verifier detects window remained open and unresponsive."""
        self.resolver.set_prompt_blocked(101, blocked=True)
        obs = Observer(window_resolver=self.resolver)
        ver = Verifier()

        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        action.validate()
        action.execute()

        exp_state = action.get_expected_state()
        exp_state.window_state.timeout_seconds = 0.05
        telemetry = obs.observe_state(exp_state)
        v_res = ver.verify(expected_state=exp_state, observation_data=telemetry, action_name="WindowClose")

        self.assertFalse(v_res.verified)
        self.assertEqual(v_res.status, ExecutionStatus.FAILED)
        self.assertTrue(any("unresponsive" in c or "prompt" in c for c in v_res.unmatched_conditions))

    def test_not_verified_when_resolver_unavailable(self):
        """Observer without window_resolver produces NOT_VERIFIED status."""
        obs = Observer(window_resolver=None)
        ver = Verifier()

        action = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        action.validate()
        exp_state = action.get_expected_state()

        telemetry = obs.observe_state(exp_state)
        v_res = ver.verify(expected_state=exp_state, observation_data=telemetry, action_name="WindowClose")

        self.assertFalse(v_res.verified)
        self.assertEqual(v_res.status, ExecutionStatus.NOT_VERIFIED)


# =============================================================================
# 4. Native Boundary Tests: WindowsApiResolver
# =============================================================================

class TestWindowsApiResolverNativeCloseBoundary(unittest.TestCase):
    """
    Deterministic native boundary tests using injected ctypes User32 test doubles.
    Verifies WM_CLOSE PostMessageW dispatch, fail-closed opt-in, and error bounds.
    """

    def setUp(self):
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.mock_user32 = MagicMock()
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.PostMessageW.return_value = 1
        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.return_value = 0

    def tearDown(self):
        self._env_patch.stop()

    def test_real_close_disabled_by_default(self):
        """Close mutation is disabled by default (allow_close=False)."""
        default_resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        res = default_resolver.close_window(100)
        self.assertFalse(res)
        self.mock_user32.PostMessageW.assert_not_called()

        engine = ArcEngine()
        self.assertIsNone(engine.window_resolver)

    def test_native_close_success_dispatches_wm_close(self):
        """Opted-in resolver executes PostMessageW(hwnd, 0x0010, 0, 0) (WM_CLOSE)."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_close=True)
        res = resolver.close_window(100)
        self.assertTrue(res)
        self.mock_user32.PostMessageW.assert_called_once_with(100, 0x0010, 0, 0)

    def test_native_close_api_failure_returns_false(self):
        """PostMessageW returning 0 reports failure."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_close=True)
        self.mock_user32.PostMessageW.return_value = 0
        res = resolver.close_window(100)
        self.assertFalse(res)

    def test_native_close_nonexistent_hwnd(self):
        """Nonexistent HWND fails closed."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_close=True)
        self.mock_user32.IsWindow.return_value = 0
        res = resolver.close_window(999)
        self.assertFalse(res)
        self.mock_user32.PostMessageW.assert_not_called()

    def test_native_close_invalid_hwnds(self):
        """Invalid HWND values fail closed without native call."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_close=True)
        self.assertFalse(resolver.close_window(0))
        self.assertFalse(resolver.close_window(-1))
        self.assertFalse(resolver.close_window("invalid"))
        self.mock_user32.PostMessageW.assert_not_called()

    def test_native_close_api_exception_fails_closed(self):
        """Exception during PostMessageW fails closed."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_close=True)
        self.mock_user32.PostMessageW.side_effect = RuntimeError("User32 crash")
        res = resolver.close_window(100)
        self.assertFalse(res)

    def test_no_process_termination_calls(self):
        """Verify no TerminateProcess or kill APIs exist on resolver."""
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_close=True)
        self.assertFalse(hasattr(resolver, "terminate_process"))
        self.assertFalse(hasattr(resolver, "kill_process"))


# =============================================================================
# 5. Pipeline Integration: ArcEngine End-to-End
# =============================================================================

class TestPipelineIntegrationWithClose(unittest.TestCase):
    """
    Verifies end-to-end ARC execution pipeline:
    User Intent -> Plan -> Action -> Execution -> Observation -> Verification
    """

    def setUp(self):
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.resolver = MockWindowResolver()
        self.w_notepad = WindowInfo(
            hwnd=101, pid=1001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.resolver.add_window(self.w_notepad)

    def tearDown(self):
        self._env_patch.stop()

    def test_pipeline_intent_to_verified_close(self):
        """Prove: User Intent -> Plan -> Action -> Execution -> Observation -> Verification."""
        engine = ArcEngine(window_resolver=self.resolver)

        intent = Intent(goal="CLOSE_WINDOW", entities={"target": "Notepad"})
        plan = engine.planner.create_plan(intent)

        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)
        self.assertIsInstance(plan.actions[0], WindowCloseAction)

        exec_res = engine.execution_engine.execute_plan(plan)
        self.assertEqual(exec_res.status, ExecutionStatus.SUCCESS)
        self.assertTrue(exec_res.verification_results[0].verified)
        self.assertIn(
            "is confirmed closed",
            exec_res.verification_results[0].matched_conditions[0]
        )

        # Confirm post-state in resolver
        self.assertIsNone(self.resolver.get_window_by_hwnd(101))

    def test_pipeline_close_intent_synonym(self):
        """Intent goal 'WINDOW_CLOSE' maps to WindowCloseAction through ActionRegistry."""
        registry = ActionRegistry()
        actions = registry.create_action(
            Intent(goal="WINDOW_CLOSE", entities={"target": "Notepad"}),
            window_resolver=self.resolver,
        )
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], WindowCloseAction)


if __name__ == "__main__":
    unittest.main()
