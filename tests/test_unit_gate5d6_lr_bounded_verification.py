"""
ARC Gate 5D Milestone M5D.6-LR Unit Tests
Bounded Foreground Verification Remediation Tests.

Covers Section 5 requirements A through J:
A. Immediate Success: Expected HWND already foreground -> VERIFIED without unnecessary polling.
B. Transient NULL Foreground: None -> None -> expected HWND -> VERIFIED.
C. Transient Wrong Foreground: wrong -> wrong -> expected HWND -> VERIFIED.
D. Persistent NULL: None -> None -> None -> FAILED at timeout.
E. Persistent Wrong Foreground: wrong -> wrong -> wrong -> FAILED at timeout.
F. Target Never Becomes Foreground: Action reports success, but target never receives focus -> FAILED.
G. Timeout Enforcement: Polling strictly respects configured deadline.
H. Zero / Minimal Timeout: Safe handling without infinite loops or hanging.
I. False Success Protection: Action claims success, but verifier fails closed.
J. Existing Mock Verification: In-memory mock tests remain deterministic and functional.
"""

import time
import unittest
from unittest.mock import MagicMock
from typing import List, Optional

from models import (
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
)
from observer import Observer
from verifier import Verifier
from actions import WindowFocusAction
from execution_engine import ExecutionEngine


class TestBoundedForegroundVerification(unittest.TestCase):
    """Deterministic test suite for bounded foreground observation convergence."""

    def setUp(self):
        self.verifier = Verifier()

        self.w_notepad = WindowInfo(
            hwnd=101, pid=1001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.w_calc = WindowInfo(
            hwnd=201, pid=2001, title="Calculator", class_name="CalcFrame",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )

    def _make_mock_resolver(self, fg_sequence: List[Optional[int]], target_window: WindowInfo) -> MagicMock:
        """
        Create a controlled mock resolver that yields a sequence of foreground HWNDs.
        Once the sequence is exhausted, it repeatedly returns the final value.
        """
        seq = iter(fg_sequence)
        last_val = fg_sequence[-1] if fg_sequence else None

        mock_res = MagicMock(spec=IWindowResolver)
        mock_res.get_window_by_hwnd.side_effect = lambda h: target_window if h == target_window.hwnd else None
        mock_res.is_window_responsive.return_value = True

        def get_fg():
            try:
                val = next(seq)
            except StopIteration:
                val = last_val
            if val is None:
                return None
            return WindowInfo(
                hwnd=val, pid=999, title=f"Window-{val}", class_name="Sample",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=(val == target_window.hwnd),
            )

        mock_res.get_foreground_window.side_effect = get_fg
        return mock_res

    # -------------------------------------------------------------------------
    # Test A: Immediate Success
    # -------------------------------------------------------------------------
    def test_a_immediate_success_no_unnecessary_polling(self):
        """Expected HWND is already foreground: VERIFIED immediately without polling delays."""
        mock_res = self._make_mock_resolver([101], self.w_notepad)
        observer = Observer(window_resolver=mock_res)

        exp_window = ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=2.0)
        t_start = time.monotonic()
        telemetry = observer.observe_window_state(exp_window)
        elapsed = time.monotonic() - t_start

        # Invariant: Polling stopped immediately on first check
        self.assertLess(elapsed, 0.05, f"Immediate success took too long: {elapsed}s")
        self.assertTrue(telemetry["is_foreground"])
        self.assertEqual(telemetry["foreground_hwnd"], 101)
        self.assertEqual(mock_res.get_foreground_window.call_count, 1)

        exp_state = ExpectedState(window_state=exp_window)
        ver_result = self.verifier.verify(exp_state, {"window": telemetry}, "WindowFocus")
        self.assertTrue(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.SUCCESS)

    # -------------------------------------------------------------------------
    # Test B: Transient NULL Foreground
    # -------------------------------------------------------------------------
    def test_b_transient_null_foreground_converges_to_verified(self):
        """
        Sequence: None -> None -> expected HWND (101).
        Observer must poll through transient NULL and converge to VERIFIED.
        """
        mock_res = self._make_mock_resolver([None, None, 101], self.w_notepad)
        observer = Observer(window_resolver=mock_res)

        exp_window = ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=1.0)
        telemetry = observer.observe_window_state(exp_window)

        self.assertTrue(telemetry["is_foreground"])
        self.assertEqual(telemetry["foreground_hwnd"], 101)
        # Should have polled at least 3 times before succeeding
        self.assertGreaterEqual(mock_res.get_foreground_window.call_count, 3)

        exp_state = ExpectedState(window_state=exp_window)
        ver_result = self.verifier.verify(exp_state, {"window": telemetry}, "WindowFocus")
        self.assertTrue(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.SUCCESS)
        self.assertIn("Window HWND 101 is foreground", ver_result.matched_conditions)

    # -------------------------------------------------------------------------
    # Test C: Transient Wrong Foreground
    # -------------------------------------------------------------------------
    def test_c_transient_wrong_foreground_converges_to_verified(self):
        """
        Sequence: 201 (wrong) -> 201 (wrong) -> 101 (expected).
        Observer must not fail prematurely on wrong HWND; must wait for convergence.
        """
        mock_res = self._make_mock_resolver([201, 201, 101], self.w_notepad)
        observer = Observer(window_resolver=mock_res)

        exp_window = ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=1.0)
        telemetry = observer.observe_window_state(exp_window)

        self.assertTrue(telemetry["is_foreground"])
        self.assertEqual(telemetry["foreground_hwnd"], 101)
        self.assertGreaterEqual(mock_res.get_foreground_window.call_count, 3)

        exp_state = ExpectedState(window_state=exp_window)
        ver_result = self.verifier.verify(exp_state, {"window": telemetry}, "WindowFocus")
        self.assertTrue(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.SUCCESS)

    # -------------------------------------------------------------------------
    # Test D: Persistent NULL Foreground
    # -------------------------------------------------------------------------
    def test_d_persistent_null_fails_at_timeout(self):
        """
        Sequence: None -> None -> None ...
        Observer polls until deadline and terminates with failure.
        """
        mock_res = self._make_mock_resolver([None], self.w_notepad)
        observer = Observer(window_resolver=mock_res)

        exp_window = ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=0.08)
        telemetry = observer.observe_window_state(exp_window)

        self.assertFalse(telemetry["is_foreground"])
        self.assertIsNone(telemetry["foreground_hwnd"])
        self.assertEqual(telemetry["expected_foreground_hwnd"], 101)
        self.assertEqual(telemetry["timeout_seconds"], 0.08)

        exp_state = ExpectedState(window_state=exp_window)
        ver_result = self.verifier.verify(exp_state, {"window": telemetry}, "WindowFocus")
        self.assertFalse(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.FAILED)
        self.assertIn("is NOT foreground", ver_result.details)

    # -------------------------------------------------------------------------
    # Test E: Persistent Wrong Foreground
    # -------------------------------------------------------------------------
    def test_e_persistent_wrong_foreground_fails_at_timeout(self):
        """
        Sequence: 201 -> 201 -> 201 ...
        A non-null foreground HWND is NOT sufficient; must match expected HWND.
        """
        mock_res = self._make_mock_resolver([201], self.w_notepad)
        observer = Observer(window_resolver=mock_res)

        exp_window = ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=0.08)
        telemetry = observer.observe_window_state(exp_window)

        self.assertFalse(telemetry["is_foreground"])
        self.assertEqual(telemetry["foreground_hwnd"], 201)

        exp_state = ExpectedState(window_state=exp_window)
        ver_result = self.verifier.verify(exp_state, {"window": telemetry}, "WindowFocus")
        self.assertFalse(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.FAILED)
        self.assertIn("is NOT foreground", ver_result.details)
        self.assertIn("foreground is HWND 201", ver_result.details)

    # -------------------------------------------------------------------------
    # Test F: Target Never Becomes Foreground (End-to-End ExecutionEngine)
    # -------------------------------------------------------------------------
    def test_f_target_never_becomes_foreground_fails_verification(self):
        """Action claims success, but desktop focus never switches: pipeline must return FAILED."""
        resolver = MockWindowResolver()
        resolver.add_window(self.w_notepad)
        resolver.add_window(self.w_calc)  # Calc is foreground (201)
        # Configure mock to simulate API returning success without updating desktop foreground
        resolver.set_simulate_false_success(101, enable=True)

        observer = Observer(window_resolver=resolver)
        verifier = Verifier()
        engine = ExecutionEngine(observer=observer, verifier=verifier, window_resolver=resolver)

        action = WindowFocusAction(target="101", window_resolver=resolver)
        # Shorten timeout for test speed
        orig_get_expected = action.get_expected_state
        action.get_expected_state = lambda: ExpectedState(
            window_state=ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=0.08)
        )

        plan = Plan(intent=Intent(goal="focus notepad"), actions=[action], is_valid=True)
        result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("is NOT foreground", result.message)

    # -------------------------------------------------------------------------
    # Test G: Timeout Enforcement
    # -------------------------------------------------------------------------
    def test_g_timeout_strictly_enforced_and_bounded(self):
        """Polling stops when deadline expires, without exceeding timeout unnecessarily."""
        mock_res = self._make_mock_resolver([201], self.w_notepad)
        observer = Observer(window_resolver=mock_res)

        target_timeout = 0.08
        exp_window = ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=target_timeout)

        t_start = time.monotonic()
        telemetry = observer.observe_window_state(exp_window)
        t_duration = time.monotonic() - t_start

        self.assertGreaterEqual(t_duration, target_timeout)
        self.assertLess(t_duration, target_timeout + 0.1, f"Polling overran timeout: {t_duration}s vs {target_timeout}s")
        self.assertFalse(telemetry["is_foreground"])

    # -------------------------------------------------------------------------
    # Test H: Zero / Minimal Timeout
    # -------------------------------------------------------------------------
    def test_h_zero_or_minimal_timeout_handled_safely(self):
        """Zero or near-zero timeout executes at least one check without hanging or looping."""
        mock_res = self._make_mock_resolver([201], self.w_notepad)
        observer = Observer(window_resolver=mock_res)

        # Zero timeout on non-foreground window
        exp_zero = ExpectedWindowState(target_hwnd=101, require_foreground=True, timeout_seconds=0.0)
        t_start = time.monotonic()
        tel_zero = observer.observe_window_state(exp_zero)
        dur_zero = time.monotonic() - t_start

        self.assertLess(dur_zero, 0.05)
        self.assertFalse(tel_zero["is_foreground"])

        # Zero timeout on already-foreground window
        mock_res_fg = self._make_mock_resolver([101], self.w_notepad)
        observer_fg = Observer(window_resolver=mock_res_fg)
        tel_fg = observer_fg.observe_window_state(exp_zero)
        self.assertTrue(tel_fg["is_foreground"])

    # -------------------------------------------------------------------------
    # Test I: False Success Protection
    # -------------------------------------------------------------------------
    def test_i_false_success_action_rejected_by_verifier(self):
        """Even if Action returns success=True, verifier fails closed if foreground did not converge."""
        resolver = MockWindowResolver()
        resolver.add_window(self.w_notepad)
        resolver.add_window(self.w_calc)

        # Force foreground to stay Calculator (201)
        resolver.set_simulate_false_success(101, enable=True)

        action = WindowFocusAction(target="Notepad", window_resolver=resolver)
        succ, msg, data = action.execute()
        self.assertTrue(succ)  # Action claims success

        # Observer polls and times out
        observer = Observer(window_resolver=resolver)
        exp_state = action.get_expected_state()
        exp_state.window_state.timeout_seconds = 0.08

        obs_telemetry = observer.observe_state(exp_state)
        self.assertFalse(obs_telemetry["window"]["is_foreground"])

        ver_result = self.verifier.verify(exp_state, obs_telemetry, action.name)
        self.assertFalse(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.FAILED)
        self.assertEqual(ver_result.category, FailureCategory.VERIFICATION_FAILED)

    # -------------------------------------------------------------------------
    # Test J: Existing Mock Verification Preserved
    # -------------------------------------------------------------------------
    def test_j_existing_mock_focus_and_verification_fully_functional(self):
        """Standard mock execution transitions and verifies cleanly."""
        resolver = MockWindowResolver()
        resolver.add_window(self.w_notepad)
        resolver.add_window(self.w_calc)

        action = WindowFocusAction(target="Notepad", window_resolver=resolver)
        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")

        observer = Observer(window_resolver=resolver)
        exp_state = action.get_expected_state()
        obs_telemetry = observer.observe_state(exp_state)

        self.assertTrue(obs_telemetry["window"]["is_foreground"])
        self.assertEqual(obs_telemetry["window"]["foreground_hwnd"], 101)

        ver_result = self.verifier.verify(exp_state, obs_telemetry, action.name)
        self.assertTrue(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.SUCCESS)


if __name__ == "__main__":
    unittest.main()
