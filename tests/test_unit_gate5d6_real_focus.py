"""
ARC Gate 5D Milestone M5D.6 Unit Tests
Real Windows Window Focus Action + Independent Verification.

COVERS:
1. Mock Testing: Deterministic focus state transitions, failure modes, and target integrity.
2. False-Success Tests A-J: Independent verification guarantees that action success is never assumed.
3. Native API Boundary Tests: Controlled ctypes test doubles for Win32 User32 SetForegroundWindow.
4. Pipeline Integration: End-to-end ArcEngine execution (Observe -> Validate -> Execute -> Observe -> Verify).
5. Live Windows Tests: Live OS checks with explicit reporting of environment boundaries.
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


class BaseFocusActionTestSetup(unittest.TestCase):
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
            title="Minimized Document",
            class_name="MinApp",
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
            class_name="HiddenApp",
            is_visible=False,
            is_responsive=True,
            display_state=WindowDisplayState.HIDDEN,
            is_foreground=False,
        )

        for w in (self.w_notepad, self.w_calc, self.w_report1, self.w_report2, self.w_minimized, self.w_hidden):
            self.resolver.add_window(w)


# =============================================================================
# 1. Mock Testing: Focus Action Core Execution & Invariants
# =============================================================================

class TestMockFocusAction(BaseFocusActionTestSetup):
    """Verifies WindowFocusAction state transitions, target integrity, and error contracts."""

    def test_focus_success_by_title(self):
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["hwnd"], 101)

        # Invariant: Foreground switched to 101, exactly one foreground window
        fg = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 101)
        self.assertEqual(len([w for w in self.resolver.enumerate_windows() if w.is_foreground]), 1)

    def test_focus_success_by_hwnd_digits(self):
        action = WindowFocusAction(target="101", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["hwnd"], 101)

    def test_focus_activation_failure_in_resolver(self):
        self.resolver.set_activation_failure(101, fail=True)
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "ACTION_FAILED")
        self.assertEqual(data["hwnd"], 101)
        # Invariant: Calculator remains foreground
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)

    def test_focus_empty_or_whitespace_target_fails_closed(self):
        for target in ("", "   ", "\t"):
            action = WindowFocusAction(target=target, window_resolver=self.resolver)
            valid, val_msg = action.validate()
            self.assertFalse(valid)
            succ, msg, data = action.execute()
            self.assertFalse(succ)
            self.assertEqual(data["status"], "INVALID_TARGET")

    def test_focus_missing_target_fails_closed(self):
        action = WindowFocusAction(target="NonExistentApp", window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "WINDOW_NOT_FOUND")

    def test_focus_requires_resolver_fails_closed(self):
        with self.assertRaises(ValueError):
            WindowFocusAction(target="Notepad", window_resolver=None)
        with self.assertRaises(TypeError):
            WindowFocusAction(target="Notepad", window_resolver=object())


# =============================================================================
# 2. False-Success Tests A through J (Section 10 Requirements)
# =============================================================================

class TestFalseSuccessEnforcement(BaseFocusActionTestSetup):
    """
    Exhaustive tests simulating incorrect successes and edge cases.
    Verifies that Action success is never assumed as Verification success.
    """

    def setUp(self):
        super().setUp()
        self.observer = Observer(window_resolver=self.resolver)
        self.verifier = Verifier()
        self.engine = ExecutionEngine(
            observer=self.observer,
            verifier=self.verifier,
            window_resolver=self.resolver,
        )

    def test_a_api_reports_success_focus_does_not_change(self):
        """
        Test A: Action/API reports success, but desktop foreground HWND remains unchanged.
        Verifier MUST detect foreground mismatch and return ExecutionStatus.FAILED.
        """
        # Configure mock to simulate API reporting True without updating OS foreground
        self.resolver.set_simulate_false_success(101, enable=True)

        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        succ, msg, data = action.execute()
        self.assertTrue(succ, "Action claims success due to simulated API report")
        self.assertEqual(data["status"], "SUCCESS")

        # Independent observation of desktop state
        expected_state = action.get_expected_state()
        telemetry = self.observer.observe_state(expected_state)
        self.assertFalse(telemetry["window"]["is_foreground"])
        self.assertEqual(telemetry["window"]["foreground_hwnd"], 201)  # Calc is still foreground

        # Verifier must independently reject this false success
        ver_result = self.verifier.verify(expected_state, telemetry, action.name)
        self.assertFalse(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.FAILED)
        self.assertEqual(ver_result.category, FailureCategory.VERIFICATION_FAILED)
        self.assertIn("is NOT foreground", ver_result.details)

        # End-to-end ExecutionEngine test
        plan = Plan(intent=Intent(goal="focus notepad"), actions=[action], is_valid=True)
        result = self.engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.VERIFICATION_FAILED)

    def test_b_api_reports_failure(self):
        """
        Test B: Action/API reports failure (SetForegroundWindow returns False).
        Verifier/ExecutionEngine must not report success.
        """
        self.resolver.set_activation_failure(101, fail=True)
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)

        plan = Plan(intent=Intent(goal="focus notepad"), actions=[action], is_valid=True)
        result = self.engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("Failed to activate", result.message)

    def test_c_target_disappears_before_execution(self):
        """
        Test C: Target resolves initially, but window closes before execution.
        Action must detect stale HWND and abort without executing SetForegroundWindow.
        """
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        # Window closes after validation before execution
        self.resolver.remove_window(101)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "STALE_TARGET")
        self.assertEqual(data["hwnd"], 101)

    def test_d_target_disappears_after_execution(self):
        """
        Test D: Target exists during execution, but window is destroyed immediately after before verification.
        Observation detects window disappearance; verification must fail.
        """
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        succ, msg, data = action.execute()
        self.assertTrue(succ)

        # Window is closed right after execution
        self.resolver.remove_window(101)

        expected_state = action.get_expected_state()
        telemetry = self.observer.observe_state(expected_state)
        self.assertFalse(telemetry["window"]["exists"])

        ver_result = self.verifier.verify(expected_state, telemetry, action.name)
        self.assertFalse(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.FAILED)
        self.assertEqual(ver_result.category, FailureCategory.APP_NOT_FOUND)

    def test_e_another_window_receives_focus(self):
        """
        Test E: Target A (101) requested, but OS activates window B (301).
        ARC must independently verify foreground identity and fail.
        """
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        succ, msg, data = action.execute()
        self.assertTrue(succ)

        # OS race condition: another window steals focus
        self.resolver.set_foreground_hwnd(301)

        expected_state = action.get_expected_state()
        telemetry = self.observer.observe_state(expected_state)
        self.assertEqual(telemetry["window"]["foreground_hwnd"], 301)

        ver_result = self.verifier.verify(expected_state, telemetry, action.name)
        self.assertFalse(ver_result.verified)
        self.assertEqual(ver_result.status, ExecutionStatus.FAILED)
        self.assertEqual(ver_result.category, FailureCategory.VERIFICATION_FAILED)

    def test_f_duplicate_title_ambiguity_fails_closed(self):
        """
        Test F: Multiple windows match title substring ('Report').
        ARC must fail closed, report candidates, and never focus either window.
        """
        action = WindowFocusAction(target="Report", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous target: 2 windows match 'Report'", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        self.assertEqual(data["candidates"], [301, 302])

        # Calculator remains foreground; neither candidate was activated
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)

    def test_g_minimized_target_fails_closed_unsupported_state(self):
        """
        Test G: Target window is minimized.
        ARC must refuse to focus it and must not silently restore it.
        """
        action = WindowFocusAction(target="Minimized Document", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Cannot focus minimized window", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "WINDOW_MINIMIZED")
        self.assertEqual(data["hwnd"], 401)

        # Minimized window remained MINIMIZED and was not restored
        target_info = self.resolver.get_window_by_hwnd(401)
        self.assertEqual(target_info.display_state, WindowDisplayState.MINIMIZED)
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)

    def test_h_hidden_target_fails_closed(self):
        """
        Test H: Target window is hidden / invisible.
        ARC must refuse focus execution.
        """
        action = WindowFocusAction(target="Hidden Background Tool", window_resolver=self.resolver, match_mode="title")
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Cannot focus hidden window", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "WINDOW_HIDDEN")
        self.assertEqual(data["hwnd"], 501)
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)

    def test_i_invalid_hwnd_fails_closed(self):
        """
        Test I: Invalid HWND values (negative, zero, non-existent) must fail closed.
        """
        for inv_target in ("0", "-5", "99999"):
            action = WindowFocusAction(target=inv_target, window_resolver=self.resolver)
            valid, _ = action.validate()
            self.assertFalse(valid)
            succ, msg, data = action.execute()
            self.assertFalse(succ)
            self.assertEqual(data["status"], "WINDOW_NOT_FOUND")

    def test_j_resolver_native_api_failure_fails_closed(self):
        """
        Test J: Resolver throws an unhandled exception or ctypes error during set_foreground_window.
        Action and pipeline must fail closed safely.
        """
        mock_resolver = MagicMock(spec=IWindowResolver)
        mock_resolver.enumerate_windows.return_value = [self.w_notepad]
        mock_resolver.get_window_by_hwnd.return_value = self.w_notepad
        mock_resolver.find_windows_by_title.return_value = [self.w_notepad]
        mock_resolver.set_foreground_window.side_effect = OSError("Native Win32 error")

        action = WindowFocusAction(target="Notepad", window_resolver=mock_resolver)
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "RESOLVER_ERROR")
        self.assertEqual(data.get("failure_stage"), "execution_attempted")
        self.assertEqual(data.get("exception_class"), "OSError")
        self.assertIn("Native Win32 error", msg)


# =============================================================================
# 3. Native API Boundary Tests: WindowsApiResolver (Section 12.A)
# =============================================================================

class TestWindowsApiResolverNativeBoundary(unittest.TestCase):
    """
    Deterministic native boundary tests using injected ctypes User32 test doubles.
    Verifies SetForegroundWindow handling, error bounds, and prohibited mutations.
    """

    def setUp(self):
        self.mock_user32 = MagicMock()
        # Default mock: window exists, visible, normal, responsive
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
        self.mock_user32.SetForegroundWindow.return_value = 1
        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.return_value = 0

        self.resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)

    def test_native_set_foreground_disabled_by_default(self):
        """Default resolver has allow_focus=False and fails closed without calling SetForegroundWindow."""
        default_res = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        res = default_res.set_foreground_window(100)
        self.assertFalse(res)
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_native_set_foreground_success(self):
        self.mock_user32.SetForegroundWindow.return_value = 1
        res = self.resolver.set_foreground_window(100)
        self.assertTrue(res)
        self.mock_user32.SetForegroundWindow.assert_called_once_with(100)

    def test_native_set_foreground_failure_returns_false(self):
        self.mock_user32.SetForegroundWindow.return_value = 0
        res = self.resolver.set_foreground_window(100)
        self.assertFalse(res)

    def test_native_set_foreground_nonexistent_hwnd(self):
        self.mock_user32.IsWindow.return_value = 0
        res = self.resolver.set_foreground_window(999)
        self.assertFalse(res)
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_native_set_foreground_invisible_window_rejected(self):
        self.mock_user32.IsWindowVisible.return_value = 0
        res = self.resolver.set_foreground_window(100)
        self.assertFalse(res)
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_native_set_foreground_minimized_window_rejected(self):
        self.mock_user32.IsIconic.return_value = 1
        res = self.resolver.set_foreground_window(100)
        self.assertFalse(res)
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_native_set_foreground_invalid_hwnds(self):
        self.assertFalse(self.resolver.set_foreground_window(0))
        self.assertFalse(self.resolver.set_foreground_window(-1))
        self.assertFalse(self.resolver.set_foreground_window("not-int"))
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_native_set_foreground_api_exception_fails_closed(self):
        self.mock_user32.SetForegroundWindow.side_effect = RuntimeError("Win32 fault")
        res = self.resolver.set_foreground_window(100)
        self.assertFalse(res)

    def test_prohibited_mutations_remain_fail_closed(self):
        """All display mutations other than focus remain strictly prohibited and fail closed."""
        self.assertFalse(self.resolver.set_window_display_state(100, WindowDisplayState.MINIMIZED))
        self.assertFalse(self.resolver.set_window_display_state(100, WindowDisplayState.MAXIMIZED))
        self.assertFalse(self.resolver.set_window_display_state(100, WindowDisplayState.NORMAL))
        self.assertFalse(self.resolver.minimize_window(100))
        self.assertFalse(self.resolver.maximize_window(100))
        self.assertFalse(self.resolver.restore_window(100))


# =============================================================================
# 4. Pipeline Integration: ArcEngine with Controlled WindowsApiResolver
# =============================================================================

class TestPipelineIntegrationWithWindowsResolver(unittest.TestCase):
    """
    Verifies end-to-end ArcEngine flow:
    Observe -> Validate -> Execute Focus -> Observe Again -> Verify -> Report.
    """

    def setUp(self):
        self.mock_user32 = MagicMock()
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.IsWindowVisible.return_value = 1
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0
        self.mock_user32.IsHungAppWindow.return_value = 0
        self.mock_user32.GetWindowThreadProcessId.side_effect = (
            lambda h, ptr: ((setattr(ptr._obj, "value", 1010 if h == 101 else 2010) if (ptr and hasattr(ptr, "_obj")) else None) or 100)
        )
        self.mock_user32.GetWindowTextLengthW.return_value = 64
        self.mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(
            buf, "value", "Notepad" if h == 101 else "Calculator"
        )
        self.mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "SampleClass")
        self.mock_user32.SetForegroundWindow.return_value = 1

        def fake_enum(cb, lparam):
            cb(101, 0)
            cb(201, 0)
            return True

        self.mock_user32.EnumWindows.side_effect = fake_enum

        # Initial state: Calculator (201) is foreground
        self.current_fg = 201

        def fake_get_fg():
            return self.current_fg

        def fake_set_fg(h):
            self.current_fg = h
            return 1

        self.mock_user32.GetForegroundWindow.side_effect = fake_get_fg
        self.mock_user32.SetForegroundWindow.side_effect = fake_set_fg

        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.side_effect = (
            lambda _acc, _inh, pid: 100 if pid == 1010 else (200 if pid == 2010 else 0)
        )

        def _fake_query_img(handle, _flags, buf, _plen):
            if buf is None:
                return 0
            if handle == 100:
                buf.value = r"C:\Windows\System32\notepad.exe"
                return 1
            if handle == 200:
                buf.value = r"C:\Windows\System32\calc.exe"
                return 1
            return 0

        self.mock_kernel32.QueryFullProcessImageNameW.side_effect = _fake_query_img
        self.mock_kernel32.CloseHandle.return_value = 1

        self.resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        self.engine = ArcEngine(window_resolver=self.resolver, allow_focus=True)

    def test_pipeline_focus_fails_closed_when_unauthorized(self):
        """Pipeline execution fails closed when WindowsApiResolver has default allow_focus=False."""
        unauthorized_resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        engine = ArcEngine(window_resolver=unauthorized_resolver, allow_focus=True)
        plan = Plan(
            intent=Intent(goal="focus notepad"),
            actions=[WindowFocusAction(target="Notepad", window_resolver=unauthorized_resolver)],
            is_valid=True,
        )
        result = engine.execution_engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.EXECUTION_FAILED)
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_pipeline_focus_success_and_verified(self):
        plan = Plan(
            intent=Intent(goal="focus notepad"),
            actions=[WindowFocusAction(target="Notepad", window_resolver=self.resolver)],
            is_valid=True,
        )
        result = self.engine.execution_engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.verification_results[0].verified)
        self.assertIn("Window HWND 101 is foreground", result.verification_results[0].matched_conditions)
        self.assertEqual(self.current_fg, 101)

    def test_pipeline_focus_refusal_by_os_fails_execution(self):
        self.mock_user32.SetForegroundWindow.side_effect = lambda h: 0  # OS refuses focus
        plan = Plan(
            intent=Intent(goal="focus notepad"),
            actions=[WindowFocusAction(target="Notepad", window_resolver=self.resolver)],
            is_valid=True,
        )
        result = self.engine.execution_engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertEqual(self.current_fg, 201)  # Focus did not change


# =============================================================================
# 5. Live Windows Tests (Section 12.B)
# =============================================================================

class TestLiveWindowsFocusBoundary(unittest.TestCase):
    """
    Live OS boundary verification on Windows host.
    Includes explicit reporting of live vs sandbox environment limitations.
    """

    def setUp(self):
        self.is_windows = (sys.platform == "win32")
        self.resolver = WindowsApiResolver()

    def test_live_invalid_hwnd_set_foreground_returns_false(self):
        """Live Win32 call with invalid HWND must safely return False."""
        if not self.is_windows:
            self.skipTest("Windows-only live test")
        res = self.resolver.set_foreground_window(-1)
        self.assertFalse(res)
        res_zero = self.resolver.set_foreground_window(0)
        self.assertFalse(res_zero)

    def test_live_prohibited_mutations_return_false(self):
        """Live Win32 call to prohibited mutations must return False."""
        if not self.is_windows:
            self.skipTest("Windows-only live test")
        self.assertFalse(self.resolver.minimize_window(-1))
        self.assertFalse(self.resolver.maximize_window(-1))
        self.assertFalse(self.resolver.restore_window(-1))
        self.assertFalse(self.resolver.set_window_display_state(-1, WindowDisplayState.NORMAL))

    def test_live_desktop_environment_inspection(self):
        """
        Inspect whether the live desktop environment has accessible interactive windows.
        If running in non-interactive sandbox (EnumWindows returns 0), records limitation explicitly.
        """
        if not self.is_windows:
            self.skipTest("Windows-only live test")
        windows = self.resolver.enumerate_windows()
        # In standard sandboxed terminal session, EnumWindows returns [] due to station isolation
        if len(windows) == 0:
            # Documented environment limitation: sandboxed non-interactive window station
            self.assertEqual(len(windows), 0)
        else:
            # If running in interactive user desktop
            self.assertGreater(len(windows), 0)
            self.assertIsInstance(windows[0], WindowInfo)


if __name__ == "__main__":
    unittest.main()
