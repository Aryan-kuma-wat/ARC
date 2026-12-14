"""
ARC Gate 5D Milestone M5D.20 Unit Tests
Native Focus Mutation Safety & Opt-In Audit.

COVERS:
- Test A: Default Denial (Native focus disabled by default, zero User32 dispatch)
- Test B: Explicit Opt-In (allow_focus=True authorizes focus without enabling unrelated actions)
- Test C: Authorization Isolation (Strict orthogonality across all 7 native mutation flags)
- Test D: Dispatch Failure (Native User32 failure propagates honestly, verifier detects non-change)
- Test E: False Success (User32 returns 1 but foreground unchanged; independent verifier detects discrepancy)
- Test F: Target Identity (M5D.19 HWND/PID identity contract strictly enforced under native resolver)
- Test G: Configuration Validation (Strict boolean checking; non-bools never coerced to True)
- Test H: Dispatch Count Audit (Zero mutation dispatches on unauthorized or invalid attempts)
"""

import sys
import unittest
from unittest.mock import MagicMock
from typing import Dict, Any, Optional

from models import (
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    FailureCategory,
    Intent,
    Plan,
    WindowDisplayState,
    WindowInfo,
)
from windows_resolver import WindowsApiResolver
from actions import (
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMaximizeAction,
    WindowRestoreAction,
    WindowCloseAction,
    WindowMoveAction,
    WindowResizeAction,
)
from observer import Observer
from verifier import Verifier
from arc_engine import ArcEngine


class BaseNativeFocusTestFixture(unittest.TestCase):
    """Shared test fixture providing mock User32 doubles and window metadata."""

    def setUp(self):
        self.mock_user32 = MagicMock()
        # Default mock user32 setup: window exists, visible, non-minimized, non-maximized
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.IsWindowVisible.return_value = 1
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0
        self.mock_user32.IsHungAppWindow.return_value = 0
        self.mock_user32.GetWindowThreadProcessId.side_effect = self._fake_get_pid
        self.mock_user32.GetWindowTextLengthW.return_value = 32
        self.mock_user32.GetWindowTextW.side_effect = self._fake_get_title
        self.mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "TestAppClass")
        self.mock_user32.EnumWindows.side_effect = self._fake_enum_windows
        self.mock_user32.GetForegroundWindow.side_effect = self._fake_get_fg
        self.mock_user32.SetForegroundWindow.return_value = 1
        self.mock_user32.ShowWindow.return_value = 1
        self.mock_user32.PostMessageW.return_value = 1
        self.mock_user32.SetWindowPos.return_value = 1

        # Simulated window registry: hwnd -> {pid, title, visible, iconic, zoomed}
        self.windows: Dict[int, Dict[str, Any]] = {
            101: {"pid": 1001, "title": "Notepad", "visible": True, "iconic": False, "zoomed": False},
            201: {"pid": 2001, "title": "Calculator", "visible": True, "iconic": False, "zoomed": False},
        }
        self.current_fg_hwnd = 201

        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.side_effect = (
            lambda _acc, _inh, pid: 100 if pid == 1001 else (200 if pid == 2001 else 0)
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

    def _fake_get_pid(self, hwnd, ptr):
        info = self.windows.get(hwnd, {"pid": 0})
        if ptr:
            ptr._obj.value = info["pid"]
        return info["pid"]

    def _fake_get_title(self, hwnd, buf, maxlen):
        info = self.windows.get(hwnd, {"title": ""})
        setattr(buf, "value", info["title"])
        return len(info["title"])

    def _fake_enum_windows(self, cb, lparam):
        for hwnd in list(self.windows.keys()):
            cb(hwnd, 0)
        return True

    def _fake_get_fg(self):
        return self.current_fg_hwnd


# ==============================================================================
# Test A — Default Denial
# ==============================================================================
class TestNativeFocusDefaultDenial(BaseNativeFocusTestFixture):
    """Verify that native focus mutation is disabled by default and fails closed."""

    def test_default_constructor_disables_allow_focus(self):
        resolver = WindowsApiResolver()
        self.assertFalse(resolver._allow_focus)

    def test_default_resolver_set_foreground_window_denied(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        res = resolver.set_foreground_window(101)
        self.assertFalse(res)
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_action_execution_fails_closed_without_opt_in(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        action = WindowFocusAction(target="Notepad", window_resolver=resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "ACTION_FAILED")
        self.assertEqual(data.get("hwnd"), 101)
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_pipeline_fails_closed_under_default_configuration(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        engine = ArcEngine(window_resolver=resolver)
        plan = Plan(
            intent=Intent(goal="focus notepad"),
            actions=[WindowFocusAction(target="Notepad", window_resolver=resolver)],
            is_valid=True,
        )
        result = engine.execution_engine.execute_plan(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.EXECUTION_FAILED)
        self.mock_user32.SetForegroundWindow.assert_not_called()


# ==============================================================================
# Test B — Explicit Opt-In
# ==============================================================================
class TestNativeFocusExplicitOptIn(BaseNativeFocusTestFixture):
    """Verify explicit allow_focus=True authorizes focus without enabling other operations."""

    def test_explicit_opt_in_enables_allow_focus(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        self.assertTrue(resolver._allow_focus)

    def test_explicit_opt_in_permits_set_foreground_dispatch(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        res = resolver.set_foreground_window(101)
        self.assertTrue(res)
        self.mock_user32.SetForegroundWindow.assert_called_once_with(101)

    def test_explicit_opt_in_does_not_enable_unrelated_flags(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        self.assertTrue(resolver._allow_focus)
        self.assertFalse(resolver._allow_minimize)
        self.assertFalse(resolver._allow_restore)
        self.assertFalse(resolver._allow_maximize)
        self.assertFalse(resolver._allow_close)
        self.assertFalse(resolver._allow_move)
        self.assertFalse(resolver._allow_resize)

    def test_action_execution_succeeds_when_opted_in(self):
        # Configure User32 double to update simulated foreground on call
        def fake_set_fg(hwnd):
            self.current_fg_hwnd = hwnd
            return 1

        self.mock_user32.SetForegroundWindow.side_effect = fake_set_fg
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=resolver)

        valid, _ = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data.get("status"), "SUCCESS")
        self.assertEqual(data.get("hwnd"), 101)
        self.mock_user32.SetForegroundWindow.assert_called_once_with(101)


# ==============================================================================
# Test C — Authorization Isolation
# ==============================================================================
class TestNativeFocusAuthorizationIsolation(BaseNativeFocusTestFixture):
    """Verify strict isolation across all seven native action permissions."""

    def test_all_seven_actions_disabled_by_default(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)
        flags = [
            resolver._allow_focus,
            resolver._allow_minimize,
            resolver._allow_restore,
            resolver._allow_maximize,
            resolver._allow_close,
            resolver._allow_move,
            resolver._allow_resize,
        ]
        self.assertTrue(all(f is False for f in flags))

    def test_enabling_focus_does_not_permit_other_mutations(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        self.assertFalse(resolver.minimize_window(101))
        self.assertFalse(resolver.restore_window(101))
        self.assertFalse(resolver.maximize_window(101))
        self.assertFalse(resolver.close_window(101))
        self.assertFalse(resolver.move_window(101, 100, 100))
        self.assertFalse(resolver.resize_window(101, 800, 600))
        # Ensure none of the underlying mutation APIs were invoked
        self.mock_user32.ShowWindow.assert_not_called()
        self.mock_user32.PostMessageW.assert_not_called()
        self.mock_user32.SetWindowPos.assert_not_called()

    def test_enabling_other_single_actions_does_not_enable_focus(self):
        other_flags = [
            ("allow_minimize", {"allow_minimize": True}),
            ("allow_restore", {"allow_restore": True}),
            ("allow_maximize", {"allow_maximize": True}),
            ("allow_close", {"allow_close": True}),
            ("allow_move", {"allow_move": True}),
            ("allow_resize", {"allow_resize": True}),
        ]
        for name, kwargs in other_flags:
            with self.subTest(flag=name):
                resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, **kwargs)
                self.assertFalse(resolver._allow_focus, f"allow_focus leaked through {name}")
                self.assertFalse(resolver.set_foreground_window(101))
                self.mock_user32.SetForegroundWindow.assert_not_called()


# ==============================================================================
# Test D — Dispatch Failure
# ==============================================================================
class TestNativeFocusDispatchFailure(BaseNativeFocusTestFixture):
    """Verify native API dispatch failure propagates honestly and fails closed."""

    def test_native_api_failure_returns_false(self):
        self.mock_user32.SetForegroundWindow.return_value = 0
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)

        res = resolver.set_foreground_window(101)
        self.assertFalse(res)

    def test_action_reports_action_failed_on_api_rejection(self):
        self.mock_user32.SetForegroundWindow.return_value = 0
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=resolver)

        valid, _ = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "ACTION_FAILED")

    def test_native_api_exception_fails_closed(self):
        self.mock_user32.SetForegroundWindow.side_effect = RuntimeError("Access denied")
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)

        res = resolver.set_foreground_window(101)
        self.assertFalse(res)


# ==============================================================================
# Test E — False Success Detection
# ==============================================================================
class TestNativeFocusFalseSuccessDetection(BaseNativeFocusTestFixture):
    """Verify that action return value is never trusted without independent verification."""

    def test_false_success_detected_by_independent_verifier(self):
        # API returns 1 (success), but foreground window remains HWND 201 (Calculator)
        self.mock_user32.SetForegroundWindow.return_value = 1
        self.current_fg_hwnd = 201

        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=resolver)

        valid, _ = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertTrue(succ, "Action dispatch perceived success from User32")

        # Independent observation
        exp_state = action.get_expected_state()
        observer = Observer(window_resolver=resolver)
        telemetry = observer.observe_state(exp_state)
        self.assertFalse(telemetry["window"]["is_foreground"])
        self.assertEqual(telemetry["window"]["foreground_hwnd"], 201)

        # Independent verification
        verifier = Verifier()
        v_result = verifier.verify(exp_state, telemetry, action.name)

        self.assertFalse(v_result.verified, "Verifier must detect that HWND 101 is NOT foreground")
        self.assertEqual(v_result.status, ExecutionStatus.FAILED)
        self.assertEqual(v_result.category, FailureCategory.VERIFICATION_FAILED)


# ==============================================================================
# Test F — Target Identity Protection (M5D.19 Regression)
# ==============================================================================
class TestNativeFocusTargetIdentity(BaseNativeFocusTestFixture):
    """Confirm M5D.19 HWND/PID identity contract remains intact under WindowsApiResolver."""

    def test_pid_change_between_validation_and_execution_fails_closed(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=resolver)

        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.validated_pid, 1001)

        # Simulate PID recycling on the target HWND
        self.windows[101]["pid"] = 9999

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_target_disappearance_between_validation_and_execution_fails_closed(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=resolver)

        valid, _ = action.validate()
        self.assertTrue(valid)

        # Destroy window 101
        del self.windows[101]

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "STALE_TARGET")
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_hwnd_reuse_with_same_title_and_different_pid_fails_closed(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=resolver)

        valid, _ = action.validate()
        self.assertTrue(valid)

        # Process crashes and new process inherits same HWND with same title
        self.windows[101] = {"pid": 2222, "title": "Notepad", "visible": True, "iconic": False, "zoomed": False}

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.mock_user32.SetForegroundWindow.assert_not_called()


# ==============================================================================
# Test G — Configuration Validation
# ==============================================================================
class TestNativeFocusConfigurationValidation(BaseNativeFocusTestFixture):
    """Verify strict boolean validation; non-boolean arguments must never enable focus."""

    def test_non_boolean_truthy_values_do_not_enable_focus(self):
        invalid_truthy = [
            "True",
            "true",
            "1",
            1,
            2,
            -1,
            [True],
            {"allow_focus": True},
            object(),
        ]
        for val in invalid_truthy:
            with self.subTest(val=val):
                resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=val)
                self.assertFalse(resolver._allow_focus, f"Invalid value {val!r} was coerced to True")
                self.assertFalse(resolver.set_foreground_window(101))
                self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_none_value_does_not_enable_focus(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=None)
        self.assertFalse(resolver._allow_focus)
        self.assertFalse(resolver.set_foreground_window(101))
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_false_boolean_strictly_disabled(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=False)
        self.assertFalse(resolver._allow_focus)
        self.assertFalse(resolver.set_foreground_window(101))
        self.mock_user32.SetForegroundWindow.assert_not_called()

    def test_true_boolean_strictly_enabled(self):
        resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        self.assertTrue(resolver._allow_focus)
        self.assertTrue(resolver.set_foreground_window(101))
        self.mock_user32.SetForegroundWindow.assert_called_once_with(101)


# ==============================================================================
# Test H — Dispatch Count Audit
# ==============================================================================
class TestNativeFocusDispatchCountAudit(BaseNativeFocusTestFixture):
    """Explicitly count User32 mutation attempts across unauthorized, authorized, and rejected states."""

    def test_zero_native_dispatches_across_all_unauthorized_attempts(self):
        unauthorized_resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)

        # 1. Direct API call on unauthorized resolver
        unauthorized_resolver.set_foreground_window(101)
        # 2. Focus action execute on unauthorized resolver
        action = WindowFocusAction(target="Notepad", window_resolver=unauthorized_resolver)
        action.validate()
        action.execute()
        # 3. Invalid HWNDs on unauthorized resolver
        unauthorized_resolver.set_foreground_window(-1)
        unauthorized_resolver.set_foreground_window(0)
        unauthorized_resolver.set_foreground_window(9999)

        # Audit: exact dispatch count to native User32
        self.assertEqual(
            self.mock_user32.SetForegroundWindow.call_count,
            0,
            "CRITICAL: User32.SetForegroundWindow was called during unauthorized attempts!",
        )

    def test_exact_single_dispatch_for_valid_authorized_action(self):
        authorized_resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=authorized_resolver)
        action.validate()
        succ, _, _ = action.execute()

        self.assertTrue(succ)
        self.assertEqual(self.mock_user32.SetForegroundWindow.call_count, 1)

    def test_zero_native_dispatches_when_authorized_but_target_identity_invalid(self):
        authorized_resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32, allow_focus=True)
        action = WindowFocusAction(target="Notepad", window_resolver=authorized_resolver)
        action.validate()

        # Corrupt PID
        self.windows[101]["pid"] = 8888
        succ, _, data = action.execute()

        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.assertEqual(self.mock_user32.SetForegroundWindow.call_count, 0)


if __name__ == "__main__":
    unittest.main()
