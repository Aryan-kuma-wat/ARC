"""
ARC Gate 5D Milestone M5D.16 Unit Tests
Native Windows Move Implementation (Strictly Opt-In, Mock-First Validation).

SAFETY & INTEGRITY BOUNDARIES ENFORCED:
- Zero real desktop mutations (100% mock/test-double isolated).
- allow_move=False by default (fails closed).
- SetWindowPos parameter auditing:
    * SWP_NOSIZE (0x0001) preserves dimensions
    * SWP_NOZORDER (0x0004) preserves Z-order
    * SWP_NOACTIVATE (0x0010) prevents activation/focus change
    * SWP_NOOWNERZORDER (0x0200) preserves owner Z-order
- GetWindowRect independent native observation (anti-mirroring).
- Full target integrity, coordinate validation, and verification suite.
"""

import ctypes
from ctypes import wintypes
import unittest
from unittest.mock import MagicMock
from typing import Dict, Any, Optional, List

from models import (
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    FailureCategory,
    Intent,
    Plan,
    RiskLevel,
    WindowDisplayState,
    WindowInfo,
)
from windows_resolver import WindowsApiResolver
from actions import WindowMoveAction
from observer import Observer
from verifier import Verifier
from execution_engine import ExecutionEngine


def create_mock_user32(
    hwnd: int = 101,
    title: str = "TestApp",
    pid: int = 4040,
    width: int = 800,
    height: int = 600,
    x: int = 100,
    y: int = 50,
    is_visible: bool = True,
    is_iconic: bool = False,
    is_zoomed: bool = False,
) -> MagicMock:
    """Create a fully configured User32 test double with GetWindowRect and SetWindowPos."""
    mock = MagicMock()
    mock.IsWindow.return_value = 1
    mock.IsWindowVisible.return_value = 1 if is_visible else 0
    mock.IsIconic.return_value = 1 if is_iconic else 0
    mock.IsZoomed.return_value = 1 if is_zoomed else 0
    mock.IsHungAppWindow.return_value = 0
    mock.GetWindowThreadProcessId.side_effect = lambda h, ptr: ptr._obj.__setattr__("value", pid) or 0
    mock.GetWindowTextLengthW.return_value = len(title)
    mock.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", title)
    mock.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "TestClass")
    mock.GetForegroundWindow.return_value = 999  # distinct window has foreground
    mock.SetForegroundWindow.return_value = 0
    mock.ShowWindow.return_value = 0
    mock.SetWindowPos.return_value = 1

    # Fake enumeration yielding single window
    def fake_enum(cb, lparam):
        cb(hwnd, 0)
        return True
    mock.EnumWindows.side_effect = fake_enum

    # GetWindowRect simulation (handles ctypes.byref(_obj))
    def fake_get_window_rect(h, rect_ptr):
        if h == hwnd and is_visible:
            rect = getattr(rect_ptr, "_obj", getattr(rect_ptr, "contents", None))
            if rect is not None:
                rect.left = x
                rect.top = y
                rect.right = x + width
                rect.bottom = y + height
                return 1
        return 0
    mock.GetWindowRect.side_effect = fake_get_window_rect

    return mock


def create_mock_kernel32() -> MagicMock:
    """Create a stub Kernel32 test double returning no process."""
    mock = MagicMock()
    mock.OpenProcess.return_value = 0
    return mock


class TestNativeMoveSafetyGating(unittest.TestCase):
    """Test suite verifying strict fail-closed safety gating for native move."""

    def test_native_move_disabled_by_default(self):
        """WindowsApiResolver must default to allow_move=False and fail closed."""
        resolver = WindowsApiResolver()
        self.assertFalse(resolver._allow_move)
        # Attempt move against any handle; must fail closed without calling user32
        self.assertFalse(resolver.move_window(101, 300, 200))

    def test_native_move_denied_when_opt_in_explicitly_false(self):
        """Explicit allow_move=False must deny native move."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=False)
        result = resolver.move_window(101, 300, 200)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_invalid_hwnd_rejected(self):
        """Invalid HWND values (<= 0, non-int, bool, float, str) must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        for invalid_hwnd in [0, -1, -999, None, True, False, "101", 101.5]:
            self.assertFalse(resolver.move_window(invalid_hwnd, 300, 200))
        mock_user32.SetWindowPos.assert_not_called()

    def test_boolean_coordinates_rejected(self):
        """Boolean values masquerading as integers must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        self.assertFalse(resolver.move_window(101, True, 200))
        self.assertFalse(resolver.move_window(101, 300, False))
        self.assertFalse(resolver.move_window(101, True, True))
        mock_user32.SetWindowPos.assert_not_called()

    def test_float_and_string_coordinates_rejected(self):
        """Float and string coordinate arguments must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        self.assertFalse(resolver.move_window(101, 300.5, 200))
        self.assertFalse(resolver.move_window(101, 300, 200.0))
        self.assertFalse(resolver.move_window(101, "300", "200"))
        mock_user32.SetWindowPos.assert_not_called()

    def test_zero_and_negative_coordinates_accepted(self):
        """Zero and negative coordinates (secondary monitors) must be permitted within bounds."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        self.assertTrue(resolver.move_window(101, 0, 0))
        self.assertTrue(resolver.move_window(101, -1920, 0))
        self.assertTrue(resolver.move_window(101, -100, -200))

    def test_coordinates_above_architectural_limit_rejected(self):
        """Coordinates exceeding +/-100,000 must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        self.assertFalse(resolver.move_window(101, 100_001, 200))
        self.assertFalse(resolver.move_window(101, 300, 100_001))
        self.assertFalse(resolver.move_window(101, -100_001, 200))
        self.assertFalse(resolver.move_window(101, 300, -100_001))
        mock_user32.SetWindowPos.assert_not_called()

    def test_native_api_refusal_handled(self):
        """When native SetWindowPos returns 0 (failure), resolver returns False."""
        mock_user32 = create_mock_user32()
        mock_user32.SetWindowPos.return_value = 0
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        result = resolver.move_window(101, 300, 200)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_called_once()

    def test_ctypes_api_exception_handled(self):
        """When native API raises an exception, resolver catches it and returns False."""
        mock_user32 = create_mock_user32()
        mock_user32.SetWindowPos.side_effect = OSError("Win32 error")
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        result = resolver.move_window(101, 300, 200)
        self.assertFalse(result)

    def test_nonexistent_window_rejected(self):
        """If IsWindow returns 0, move must fail closed without calling SetWindowPos."""
        mock_user32 = create_mock_user32()
        mock_user32.IsWindow.return_value = 0
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        result = resolver.move_window(101, 300, 200)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_hidden_window_rejected(self):
        """Hidden windows must not be moved."""
        mock_user32 = create_mock_user32(is_visible=False)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        result = resolver.move_window(101, 300, 200)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_iconic_window_rejected(self):
        """Minimized (iconic) windows must not be moved."""
        mock_user32 = create_mock_user32(is_iconic=True)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        result = resolver.move_window(101, 300, 200)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_zoomed_window_rejected(self):
        """Maximized (zoomed) windows must not be moved directly."""
        mock_user32 = create_mock_user32(is_zoomed=True)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        result = resolver.move_window(101, 300, 200)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()


class TestNativeMoveSideEffectProtection(unittest.TestCase):
    """Test suite verifying SetWindowPos parameter flags and side-effect protections for move."""

    def test_set_window_pos_flags_and_arguments(self):
        """
        Verify exact SetWindowPos parameters:
        - hwnd: target hwnd
        - hWndInsertAfter: 0 (NULL)
        - X: requested x (300)
        - Y: requested y (200)
        - cx: 0 (ignored due to SWP_NOSIZE)
        - cy: 0 (ignored due to SWP_NOSIZE)
        - uFlags: SWP_NOSIZE (0x01) | SWP_NOZORDER (0x04) | SWP_NOACTIVATE (0x10) | SWP_NOOWNERZORDER (0x200) = 0x0215
        """
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)

        success = resolver.move_window(101, 300, 200)
        self.assertTrue(success)

        expected_flags = 0x0001 | 0x0004 | 0x0010 | 0x0200  # 0x0215 = 533
        mock_user32.SetWindowPos.assert_called_once_with(
            101,
            0,
            300,
            200,
            0,
            0,
            expected_flags,
        )

        # Explicit invariant checks on the flags bitmask:
        flags = mock_user32.SetWindowPos.call_args[0][6]
        self.assertTrue(flags & 0x0001, "SWP_NOSIZE must be set to preserve window dimensions")
        self.assertTrue(flags & 0x0004, "SWP_NOZORDER must be set to preserve Z-order")
        self.assertTrue(flags & 0x0010, "SWP_NOACTIVATE must be set to prevent activation")
        self.assertTrue(flags & 0x0200, "SWP_NOOWNERZORDER must be set to preserve owner Z-order")
        self.assertFalse(flags & 0x0002, "SWP_NOMOVE must NOT be set when moving a window")

    def test_does_not_mutate_other_windows(self):
        """SetWindowPos must be dispatched strictly for the target HWND."""
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)

        resolver.move_window(101, 300, 200)
        calls = mock_user32.SetWindowPos.call_args_list
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][0], 101)

    def test_does_not_call_set_foreground_window(self):
        """Native move must never activate or steal foreground focus."""
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)

        resolver.move_window(101, 300, 200)
        mock_user32.SetForegroundWindow.assert_not_called()

    def test_does_not_call_show_window(self):
        """Native move must never minimize, maximize, or alter visibility via ShowWindow."""
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)

        resolver.move_window(101, 300, 200)
        mock_user32.ShowWindow.assert_not_called()


class TestNativeObservationPosition(unittest.TestCase):
    """Test suite verifying native position observation via GetWindowRect."""

    def test_native_observation_reads_actual_coordinates(self):
        """_build_window_info must query GetWindowRect and populate x, y, width, height."""
        mock_user32 = create_mock_user32(hwnd=101, x=250, y=175, width=800, height=600)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32())

        info = resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(info)
        self.assertEqual(info.x, 250)
        self.assertEqual(info.y, 175)
        self.assertEqual(info.width, 800)
        self.assertEqual(info.height, 600)

    def test_native_observation_handles_get_window_rect_failure(self):
        """When GetWindowRect fails, coordinates must safely fall back to None."""
        mock_user32 = create_mock_user32(hwnd=101)
        mock_user32.GetWindowRect.side_effect = lambda h, ptr: 0
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32())

        info = resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(info)
        self.assertIsNone(info.x)
        self.assertIsNone(info.y)

    def test_native_observation_anti_mirroring(self):
        """Observer must report actual observed coordinates, never mirroring requested coordinates."""
        # Initial window is at (100, 50)
        mock_user32 = create_mock_user32(hwnd=101, x=100, y=50)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32())
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05, poll_interval=0.01)

        # Expected requested coordinates are (500, 300)
        expected = ExpectedState(
            process_name=None,
            expect_process_running=True,
            window_state=ExpectedWindowState(
                target_hwnd=101,
                expected_x=500,
                expected_y=300,
                timeout_seconds=0.05,
            ),
        )

        telemetry = observer.observe_state(expected)
        self.assertTrue(telemetry["window"]["telemetry_available"])
        # Telemetry must show actual observed (100, 50), NOT (500, 300)
        self.assertEqual(telemetry["window"]["x"], 100)
        self.assertEqual(telemetry["window"]["y"], 50)
        self.assertEqual(telemetry["window"]["expected_x"], 500)
        self.assertEqual(telemetry["window"]["expected_y"], 300)


class TestNativeMoveTargetIntegrity(unittest.TestCase):
    """Test suite verifying target integrity protections during native move."""

    def test_ambiguous_target_refused(self):
        """Ambiguous window title match must fail closed before native execution."""
        mock_user32 = create_mock_user32(hwnd=101, title="Notepad")
        # Enumerate two windows matching "Notepad"
        def fake_enum(cb, lparam):
            cb(101, 0)
            cb(202, 0)
            return True
        mock_user32.EnumWindows.side_effect = fake_enum

        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        action = WindowMoveAction(target="Notepad", x=300, y=200, window_resolver=resolver)

        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous", msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        mock_user32.SetWindowPos.assert_not_called()

    def test_target_disappears_before_dispatch(self):
        """Target destroyed between validation and dispatch must fail closed."""
        mock_user32 = create_mock_user32(hwnd=101, title="App")
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        action = WindowMoveAction(target="App", x=300, y=200, window_resolver=resolver, match_mode="title")

        valid, _ = action.validate()
        self.assertTrue(valid)

        # Target destroyed before execute
        mock_user32.IsWindow.return_value = 0
        mock_user32.EnumWindows.side_effect = lambda cb, l: True

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertIn("STALE_TARGET", data["status"])
        mock_user32.SetWindowPos.assert_not_called()

    def test_target_pid_identity_change_detected(self):
        """If window PID changes between preflight and dispatch, refuse execution."""
        mock_user32 = create_mock_user32(hwnd=101, title="App", pid=1000)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        action = WindowMoveAction(target="App", x=300, y=200, window_resolver=resolver, match_mode="title")

        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.validated_pid, 1000)

        # Handle recycled by different process
        mock_user32.GetWindowThreadProcessId.side_effect = lambda h, ptr: ptr._obj.__setattr__("value", 9999) or 0

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "IDENTITY_CHANGED")
        mock_user32.SetWindowPos.assert_not_called()


class TestNativeMoveVerification(unittest.TestCase):
    """Test suite verifying Verifier invariants for native movement."""

    def test_successful_move_verified(self):
        """When native move succeeds and new coordinates are observed, verification succeeds."""
        mock_user32 = create_mock_user32(hwnd=101, x=300, y=200)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowMoveAction(target="101", x=300, y=200, window_resolver=resolver)
        succ, _, _ = action.execute()
        self.assertTrue(succ)

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowMove")

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.verified)

    def test_wrong_x_fails_verification(self):
        """When observed X differs from requested X, verification fails."""
        mock_user32 = create_mock_user32(hwnd=101, x=250, y=200)  # X is 250, requested 300
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowMoveAction(target="101", x=300, y=200, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowMove")

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.verified)
        self.assertEqual(result.category, FailureCategory.VERIFICATION_FAILED)
        self.assertTrue(any("X position is 250, expected 300" in u for u in result.unmatched_conditions))

    def test_wrong_y_fails_verification(self):
        """When observed Y differs from requested Y, verification fails."""
        mock_user32 = create_mock_user32(hwnd=101, x=300, y=150)  # Y is 150, requested 200
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowMoveAction(target="101", x=300, y=200, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowMove")

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.verified)
        self.assertTrue(any("Y position is 150, expected 200" in u for u in result.unmatched_conditions))

    def test_no_op_move_fails_verification(self):
        """When SetWindowPos returns 1 but position remains unchanged, verification detects no-op."""
        # Initial position (100, 50), requested (300, 200), but native window remained at (100, 50)
        mock_user32 = create_mock_user32(hwnd=101, x=100, y=50)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowMoveAction(target="101", x=300, y=200, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowMove")

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.verified)

    def test_observer_unavailable_fails_verification(self):
        """When window telemetry is unavailable, verification reports NOT_VERIFIED and verified=False."""
        verifier = Verifier()
        action = WindowMoveAction(target="101", x=300, y=200, window_resolver=WindowsApiResolver(user32=create_mock_user32(), kernel32=create_mock_kernel32()))
        expected = action.get_expected_state()
        result = verifier.verify(expected, {"window": {"telemetry_available": False}}, "WindowMove")
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.verified)

    def test_delayed_convergence_within_timeout(self):
        """When coordinates converge after a brief polling delay, verification succeeds."""
        mock_user32 = create_mock_user32(hwnd=101)
        call_count = {"n": 0}

        def delayed_get_window_rect(h, rect_ptr):
            call_count["n"] += 1
            rect = getattr(rect_ptr, "_obj", getattr(rect_ptr, "contents", None))
            if rect is not None:
                if call_count["n"] <= 2:
                    rect.left = 100
                    rect.top = 50
                else:
                    rect.left = 300
                    rect.top = 200
                rect.right = rect.left + 800
                rect.bottom = rect.top + 600
                return 1
            return 0

        mock_user32.GetWindowRect.side_effect = delayed_get_window_rect
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.5, poll_interval=0.02)
        verifier = Verifier()

        action = WindowMoveAction(target="101", x=300, y=200, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowMove")

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.verified)
        self.assertGreaterEqual(call_count["n"], 3)


class TestNativeMovePipelineIntegration(unittest.TestCase):
    """Test suite verifying end-to-end ExecutionEngine execution with WindowsApiResolver for move."""

    def test_full_pipeline_with_windows_api_resolver_enabled(self):
        """ExecutionEngine end-to-end move with WindowsApiResolver(allow_move=True)."""
        mock_user32 = create_mock_user32(hwnd=101, title="Editor", x=300, y=200)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.1)
        verifier = Verifier()
        engine = ExecutionEngine(
            window_resolver=resolver,
            observer=observer,
            verifier=verifier,
            allow_move=True,
        )

        action = WindowMoveAction(target="Editor", x=300, y=200, window_resolver=resolver, match_mode="title")
        plan = Plan(intent=Intent(goal="MOVE_WINDOW", entities={"target": "Editor", "x": 300, "y": 200}))
        plan.actions = [action]

        result = engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.success)
        mock_user32.SetWindowPos.assert_called_once()

    def test_full_pipeline_with_windows_api_resolver_disabled(self):
        """ExecutionEngine end-to-end move fails closed when allow_move=False."""
        mock_user32 = create_mock_user32(hwnd=101, title="Editor", x=300, y=200)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_move=False)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.1)
        verifier = Verifier()
        engine = ExecutionEngine(
            window_resolver=resolver,
            observer=observer,
            verifier=verifier,
            allow_move=True,
        )

        action = WindowMoveAction(target="Editor", x=300, y=200, window_resolver=resolver, match_mode="title")
        plan = Plan(intent=Intent(goal="MOVE_WINDOW", entities={"target": "Editor", "x": 300, "y": 200}))
        plan.actions = [action]

        result = engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.success)
        mock_user32.SetWindowPos.assert_not_called()


if __name__ == "__main__":
    unittest.main()
