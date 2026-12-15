"""
ARC Gate 5D Milestone M5D.14 Unit Tests
Native Windows Resize Implementation (Strictly Opt-In, No Live Validation).

SAFETY & INTEGRITY BOUNDARIES ENFORCED:
- Zero real desktop mutations (100% mock/test-double isolated).
- allow_resize=False by default (fails closed).
- SetWindowPos parameter auditing:
    * SWP_NOMOVE (0x0002) preserves position
    * SWP_NOZORDER (0x0004) preserves Z-order
    * SWP_NOACTIVATE (0x0010) prevents activation/focus change
    * SWP_NOOWNERZORDER (0x0200) preserves owner Z-order
- GetWindowRect independent native observation (anti-mirroring).
- Full target integrity, dimension validation, and verification suite.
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
from actions import WindowResizeAction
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


class TestNativeResizeSafetyGating(unittest.TestCase):
    """Test suite verifying strict fail-closed safety gating for native resize."""

    def test_native_resize_disabled_by_default(self):
        """WindowsApiResolver must default to allow_resize=False and fail closed."""
        resolver = WindowsApiResolver()
        self.assertFalse(resolver._allow_resize)
        # Attempt resize against any handle; must fail closed without calling user32
        self.assertFalse(resolver.resize_window(101, 800, 600))

    def test_native_resize_denied_when_opt_in_explicitly_false(self):
        """Explicit allow_resize=False must deny native resize."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=False)
        result = resolver.resize_window(101, 800, 600)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_invalid_hwnd_rejected(self):
        """Invalid HWND values (<= 0, non-int, bool, float, str) must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        for invalid_hwnd in [0, -1, -999, None, True, False, "101", 101.5]:
            self.assertFalse(resolver.resize_window(invalid_hwnd, 800, 600))
        mock_user32.SetWindowPos.assert_not_called()

    def test_boolean_dimensions_rejected(self):
        """Boolean values masquerading as integers must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        self.assertFalse(resolver.resize_window(101, True, 600))
        self.assertFalse(resolver.resize_window(101, 800, False))
        self.assertFalse(resolver.resize_window(101, True, True))
        mock_user32.SetWindowPos.assert_not_called()

    def test_float_and_string_dimensions_rejected(self):
        """Float and string dimension arguments must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        self.assertFalse(resolver.resize_window(101, 800.5, 600))
        self.assertFalse(resolver.resize_window(101, 800, 600.0))
        self.assertFalse(resolver.resize_window(101, "800", "600"))
        mock_user32.SetWindowPos.assert_not_called()

    def test_zero_and_negative_dimensions_rejected(self):
        """Zero and negative dimensions must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        self.assertFalse(resolver.resize_window(101, 0, 600))
        self.assertFalse(resolver.resize_window(101, 800, 0))
        self.assertFalse(resolver.resize_window(101, -100, 600))
        self.assertFalse(resolver.resize_window(101, 800, -200))
        mock_user32.SetWindowPos.assert_not_called()

    def test_dimensions_above_architectural_limit_rejected(self):
        """Dimensions exceeding 50,000 must fail closed."""
        mock_user32 = create_mock_user32()
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        self.assertFalse(resolver.resize_window(101, 50_001, 600))
        self.assertFalse(resolver.resize_window(101, 800, 50_001))
        mock_user32.SetWindowPos.assert_not_called()

    def test_native_api_refusal_handled(self):
        """When native SetWindowPos returns 0 (failure), resolver returns False."""
        mock_user32 = create_mock_user32()
        mock_user32.SetWindowPos.return_value = 0
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        result = resolver.resize_window(101, 800, 600)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_called_once()

    def test_ctypes_api_exception_handled(self):
        """When native API raises an exception, resolver catches it and returns False."""
        mock_user32 = create_mock_user32()
        mock_user32.SetWindowPos.side_effect = OSError("Win32 error")
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        result = resolver.resize_window(101, 800, 600)
        self.assertFalse(result)

    def test_nonexistent_window_rejected(self):
        """If IsWindow returns 0, resize must fail closed without calling SetWindowPos."""
        mock_user32 = create_mock_user32()
        mock_user32.IsWindow.return_value = 0
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        result = resolver.resize_window(101, 800, 600)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_hidden_window_rejected(self):
        """Hidden windows must not be resized."""
        mock_user32 = create_mock_user32(is_visible=False)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        result = resolver.resize_window(101, 800, 600)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_iconic_window_rejected(self):
        """Minimized (iconic) windows must not be resized."""
        mock_user32 = create_mock_user32(is_iconic=True)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        result = resolver.resize_window(101, 800, 600)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()

    def test_zoomed_window_rejected(self):
        """Maximized (zoomed) windows must not be resized directly."""
        mock_user32 = create_mock_user32(is_zoomed=True)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        result = resolver.resize_window(101, 800, 600)
        self.assertFalse(result)
        mock_user32.SetWindowPos.assert_not_called()


class TestNativeResizeSideEffectProtection(unittest.TestCase):
    """Test suite verifying SetWindowPos parameter flags and side-effect protections."""

    def test_set_window_pos_flags_and_arguments(self):
        """
        Verify exact SetWindowPos parameters:
        - hwnd: target hwnd
        - hWndInsertAfter: 0 (NULL)
        - X: 0
        - Y: 0
        - cx: requested width
        - cy: requested height
        - uFlags: SWP_NOMOVE (0x02) | SWP_NOZORDER (0x04) | SWP_NOACTIVATE (0x10) | SWP_NOOWNERZORDER (0x200) = 0x0216
        """
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)

        success = resolver.resize_window(101, 1024, 768)
        self.assertTrue(success)

        expected_flags = 0x0002 | 0x0004 | 0x0010 | 0x0200  # 0x0216 = 534
        mock_user32.SetWindowPos.assert_called_once_with(
            101,
            0,
            0,
            0,
            1024,
            768,
            expected_flags,
        )

        # Explicit invariant checks on the flags bitmask:
        flags = mock_user32.SetWindowPos.call_args[0][6]
        self.assertTrue(flags & 0x0002, "SWP_NOMOVE must be set to preserve position")
        self.assertTrue(flags & 0x0004, "SWP_NOZORDER must be set to preserve Z-order")
        self.assertTrue(flags & 0x0010, "SWP_NOACTIVATE must be set to prevent activation")
        self.assertTrue(flags & 0x0200, "SWP_NOOWNERZORDER must be set to preserve owner Z-order")

    def test_does_not_mutate_other_windows(self):
        """SetWindowPos must be dispatched strictly for the target HWND."""
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)

        resolver.resize_window(101, 800, 600)
        calls = mock_user32.SetWindowPos.call_args_list
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][0], 101)

    def test_does_not_call_set_foreground_window(self):
        """Native resize must never activate or steal foreground focus."""
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)

        resolver.resize_window(101, 800, 600)
        mock_user32.SetForegroundWindow.assert_not_called()

    def test_does_not_call_show_window(self):
        """Native resize must never minimize, maximize, or alter visibility via ShowWindow."""
        mock_user32 = create_mock_user32(hwnd=101)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)

        resolver.resize_window(101, 800, 600)
        mock_user32.ShowWindow.assert_not_called()


class TestNativeObservationGetWindowRect(unittest.TestCase):
    """Test suite verifying native dimension observation via GetWindowRect."""

    def test_native_observation_reads_actual_dimensions(self):
        """_build_window_info must query GetWindowRect and populate x, y, width, height."""
        mock_user32 = create_mock_user32(hwnd=101, x=150, y=75, width=900, height=700)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32())

        info = resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(info)
        self.assertEqual(info.x, 150)
        self.assertEqual(info.y, 75)
        self.assertEqual(info.width, 900)
        self.assertEqual(info.height, 700)

    def test_native_observation_handles_get_window_rect_failure(self):
        """When GetWindowRect fails, dimensions must safely fall back to None."""
        mock_user32 = create_mock_user32(hwnd=101)
        mock_user32.GetWindowRect.side_effect = lambda h, ptr: 0
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32())

        info = resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(info)
        self.assertIsNone(info.width)
        self.assertIsNone(info.height)

    def test_native_observation_anti_mirroring(self):
        """Observer must report actual observed dimensions, never mirroring requested dimensions."""
        # Initial window is 640x480
        mock_user32 = create_mock_user32(hwnd=101, width=640, height=480)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32())
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05, poll_interval=0.01)

        # Expected requested dimensions are 1200x800
        expected = ExpectedState(
            process_name=None,
            expect_process_running=True,
            window_state=ExpectedWindowState(
                target_hwnd=101,
                expected_width=1200,
                expected_height=800,
                timeout_seconds=0.05,
            ),
        )

        telemetry = observer.observe_state(expected)
        self.assertTrue(telemetry["window"]["telemetry_available"])
        # Telemetry must show actual observed 640x480, NOT 1200x800
        self.assertEqual(telemetry["window"]["width"], 640)
        self.assertEqual(telemetry["window"]["height"], 480)
        self.assertEqual(telemetry["window"]["expected_width"], 1200)
        self.assertEqual(telemetry["window"]["expected_height"], 800)


class TestNativeResizeTargetIntegrity(unittest.TestCase):
    """Test suite verifying target integrity protections during native resize."""

    def test_ambiguous_target_refused(self):
        """Ambiguous window title match must fail closed before native execution."""
        mock_user32 = create_mock_user32(hwnd=101, title="Notepad")
        # Enumerate two windows matching "Notepad"
        def fake_enum(cb, lparam):
            cb(101, 0)
            cb(202, 0)
            return True
        mock_user32.EnumWindows.side_effect = fake_enum

        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        action = WindowResizeAction(target="Notepad", width=800, height=600, window_resolver=resolver)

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
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        action = WindowResizeAction(target="App", width=800, height=600, window_resolver=resolver, match_mode="title")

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
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        action = WindowResizeAction(target="App", width=800, height=600, window_resolver=resolver, match_mode="title")

        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.validated_pid, 1000)

        # Handle recycled by different process
        mock_user32.GetWindowThreadProcessId.side_effect = lambda h, ptr: ptr._obj.__setattr__("value", 9999) or 0

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "IDENTITY_CHANGED")
        mock_user32.SetWindowPos.assert_not_called()


class TestNativeResizeVerification(unittest.TestCase):
    """Test suite verifying Verifier invariants for native resizing."""

    def test_successful_resize_verified(self):
        """When native resize succeeds and new dimensions are observed, verification succeeds."""
        mock_user32 = create_mock_user32(hwnd=101, width=800, height=600)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowResizeAction(target="101", width=800, height=600, window_resolver=resolver)
        succ, _, _ = action.execute()
        self.assertTrue(succ)

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowResize")

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.verified)

    def test_wrong_width_fails_verification(self):
        """When observed width differs from requested width, verification fails."""
        mock_user32 = create_mock_user32(hwnd=101, width=750, height=600)  # width is 750, requested 800
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowResizeAction(target="101", width=800, height=600, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowResize")

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.verified)
        self.assertEqual(result.category, FailureCategory.VERIFICATION_FAILED)
        self.assertTrue(any("width is 750, expected 800" in u for u in result.unmatched_conditions))

    def test_wrong_height_fails_verification(self):
        """When observed height differs from requested height, verification fails."""
        mock_user32 = create_mock_user32(hwnd=101, width=800, height=550)  # height is 550, requested 600
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowResizeAction(target="101", width=800, height=600, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowResize")

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.verified)
        self.assertTrue(any("height is 550, expected 600" in u for u in result.unmatched_conditions))

    def test_no_op_resize_fails_verification(self):
        """When SetWindowPos returns 1 but dimensions remain unchanged, verification detects no-op."""
        # Initial dimensions 400x300, requested 800x600, but native window remained 400x300
        mock_user32 = create_mock_user32(hwnd=101, width=400, height=300)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.05)
        verifier = Verifier()

        action = WindowResizeAction(target="101", width=800, height=600, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowResize")

        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.verified)

    def test_observer_unavailable_fails_verification(self):
        """When window telemetry is unavailable, verification reports NOT_VERIFIED and verified=False."""
        verifier = Verifier()
        action = WindowResizeAction(target="101", width=800, height=600, window_resolver=WindowsApiResolver(user32=create_mock_user32(), kernel32=create_mock_kernel32()))
        expected = action.get_expected_state()
        result = verifier.verify(expected, {"window": {"telemetry_available": False}}, "WindowResize")
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.verified)

    def test_delayed_convergence_within_timeout(self):
        """When dimensions converge after a brief polling delay, verification succeeds."""
        # First 2 calls return 400x300, then converges to 800x600
        mock_user32 = create_mock_user32(hwnd=101)
        call_count = {"n": 0}

        def delayed_get_window_rect(h, rect_ptr):
            call_count["n"] += 1
            rect = getattr(rect_ptr, "_obj", getattr(rect_ptr, "contents", None))
            if rect is not None:
                rect.left = 100
                rect.top = 50
                if call_count["n"] <= 2:
                    rect.right = 100 + 400
                    rect.bottom = 50 + 300
                else:
                    rect.right = 100 + 800
                    rect.bottom = 50 + 600
                return 1
            return 0

        mock_user32.GetWindowRect.side_effect = delayed_get_window_rect
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.5, poll_interval=0.02)
        verifier = Verifier()

        action = WindowResizeAction(target="101", width=800, height=600, window_resolver=resolver)
        action.execute()

        expected = action.get_expected_state()
        telemetry = observer.observe_state(expected)
        result = verifier.verify(expected, telemetry, "WindowResize")

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.verified)
        self.assertGreaterEqual(call_count["n"], 3)


class TestNativeResizePipelineIntegration(unittest.TestCase):
    """Test suite verifying end-to-end ExecutionEngine execution with WindowsApiResolver."""

    def test_full_pipeline_with_windows_api_resolver_enabled(self):
        """ExecutionEngine end-to-end resize with WindowsApiResolver(allow_resize=True)."""
        mock_user32 = create_mock_user32(hwnd=101, title="Editor", width=800, height=600)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=True)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.1)
        verifier = Verifier()
        engine = ExecutionEngine(
            window_resolver=resolver,
            observer=observer,
            verifier=verifier,
            allow_resize=True,
        )

        action = WindowResizeAction(target="Editor", width=800, height=600, window_resolver=resolver, match_mode="title")
        plan = Plan(intent=Intent(goal="RESIZE_WINDOW", entities={"target": "Editor", "width": 800, "height": 600}))
        plan.actions = [action]

        result = engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.success)
        mock_user32.SetWindowPos.assert_called_once()

    def test_full_pipeline_with_windows_api_resolver_disabled(self):
        """ExecutionEngine end-to-end resize fails closed when allow_resize=False."""
        mock_user32 = create_mock_user32(hwnd=101, title="Editor", width=800, height=600)
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=create_mock_kernel32(), allow_resize=False)
        observer = Observer(window_resolver=resolver, timeout_seconds=0.1)
        verifier = Verifier()
        engine = ExecutionEngine(
            window_resolver=resolver,
            observer=observer,
            verifier=verifier,
            allow_resize=True,
        )

        action = WindowResizeAction(target="Editor", width=800, height=600, window_resolver=resolver, match_mode="title")
        plan = Plan(intent=Intent(goal="RESIZE_WINDOW", entities={"target": "Editor", "width": 800, "height": 600}))
        plan.actions = [action]

        result = engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse(result.success)
        mock_user32.SetWindowPos.assert_not_called()


if __name__ == "__main__":
    unittest.main()
