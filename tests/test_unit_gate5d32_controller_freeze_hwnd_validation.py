"""
Gate 5D.32 Remediation Tests: Controller Freeze Synchronization & HWND Type Validation

Offline/mock-first tests (zero live desktop mutation).
Covers:
- Defect A: ArcEngine <-> ExecutionEngine controller_mode single authoritative state,
  init propagation, post-init mutations, ANTIGRAVITY_AGENT independence, and direct ExecutionEngine.
- Defect B: Strict boolean & invalid HWND rejection in WindowsApiResolver and MockWindowResolver
  (including when hwnd=1 exists in MockWindowResolver where True == 1 in Python), with zero Win32/mock side effects.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from actions import AppCloseAction, WindowCloseAction
from app_closer import AppCloser
from arc_engine import ArcEngine
from close_authorization import get_grant_audit_counters
from execution_engine import ExecutionEngine
from models import (
    ExecutionStatus,
    Intent,
    Plan,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
from observer import Observer
from verifier import Verifier
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


def _make_clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


def _make_native_mocks(hwnd=1001, pid=4321, title="Notepad"):
    user32 = MagicMock()
    kernel32 = MagicMock()
    user32.IsWindow.side_effect = lambda h: 1 if (not isinstance(h, bool) and h == hwnd) else 0
    user32.IsWindowVisible.side_effect = lambda h: 1 if (not isinstance(h, bool) and h == hwnd) else 0
    user32.IsIconic.return_value = 0
    user32.IsZoomed.return_value = 0
    user32.IsHungAppWindow.return_value = 0
    user32.ShowWindow.return_value = 1
    user32.CloseWindow.return_value = 1
    user32.SetForegroundWindow.return_value = 1
    user32.PostMessageW.return_value = 1
    user32.SetWindowPos.return_value = 1
    user32.GetForegroundWindow.return_value = hwnd
    user32.GetWindowTextLengthW.return_value = 0
    user32.GetWindowTextW.return_value = 0
    user32.GetClassNameW.return_value = 0
    user32.GetWindowRect.return_value = 1
    user32.SendMessageTimeoutW.return_value = 1

    def _get_pid(h, ptr):
        if ptr is not None and hasattr(ptr, "_obj"):
            ptr._obj.value = pid
        return 1

    def _enum_windows(cb, lparam):
        cb(hwnd, lparam)
        return 1

    def _get_text(h, buf, max_len):
        if buf is not None and hasattr(buf, "value") and h == hwnd:
            buf.value = title
            return len(title)
        return 0

    user32.GetWindowThreadProcessId.side_effect = _get_pid
    user32.EnumWindows.side_effect = _enum_windows
    user32.GetWindowTextLengthW.side_effect = lambda h: len(title) if (not isinstance(h, bool) and h == hwnd) else 0
    user32.GetWindowTextW.side_effect = _get_text
    return user32, kernel32


def _make_win32_closer_mocks(hwnd=777, pid=9999):
    mock_win32 = MagicMock()
    mock_win32.IsWindowVisible.return_value = True
    mock_win32.GetWindowText.return_value = "Untitled - Notepad"
    mock_win32.GetForegroundWindow.return_value = hwnd
    mock_win32.SetForegroundWindow.return_value = 1
    mock_win32.EnumWindows.side_effect = lambda cb, arg: cb(hwnd, arg) or True

    mock_win32proc = MagicMock()
    mock_win32proc.GetWindowThreadProcessId.return_value = (1, pid)
    mock_pyauto = MagicMock()
    return mock_win32, mock_win32proc, mock_pyauto


def _make_plan(goal: str, *actions) -> Plan:
    return Plan(intent=Intent(goal=goal, raw_command=goal.lower()), actions=list(actions))


class TestArcEngineControllerModeSynchronization(unittest.TestCase):
    """Defect A: ArcEngine.controller_mode and ExecutionEngine.controller_mode stay synchronized."""

    def test_01_controller_mode_propagated_at_construction(self):
        """1. Initial constructor configuration and env freeze propagate to execution_engine."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            arc_default = ArcEngine()
            self.assertFalse(arc_default.controller_mode)
            self.assertFalse(arc_default.execution_engine.controller_mode)

            arc_explicit_true = ArcEngine(controller_mode=True)
            self.assertTrue(arc_explicit_true.controller_mode)
            self.assertTrue(arc_explicit_true.execution_engine.controller_mode)

        with patch.dict(os.environ, {**_make_clean_env(), "ANTIGRAVITY_AGENT": "1"}, clear=True):
            arc_frozen = ArcEngine()
            self.assertTrue(arc_frozen.controller_mode)
            self.assertTrue(arc_frozen.execution_engine.controller_mode)

            # Explicit controller_mode=False at init cannot bypass active ANTIGRAVITY_AGENT
            arc_no_bypass = ArcEngine(controller_mode=False)
            self.assertTrue(arc_no_bypass.controller_mode)
            self.assertTrue(arc_no_bypass.execution_engine.controller_mode)

    def test_02_post_init_controller_mode_changes_synchronize_and_enforce_freeze(self):
        """2. Changing ArcEngine.controller_mode after init toggles ExecutionEngine freeze deterministically."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            user32, kernel32 = _make_native_mocks()
            native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = _make_win32_closer_mocks()

            arc = ArcEngine(app_closer=closer, window_resolver=native_res, allow_close=True)
            arc.state = ArcEngine.STATE_ACTIVE
            # Swap observer/verifier on execution_engine to fast deterministic offline mocks
            arc.execution_engine.observer = MagicMock(spec=Observer)
            arc.execution_engine.observer.observe_state.return_value = {
                "telemetry_available": True,
                "process_running": False,
                "window_exists": False,
            }
            arc.execution_engine.verifier = MagicMock(spec=Verifier)
            arc.execution_engine.verifier.verify.return_value = VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details="Verified offline",
            )

            self.assertFalse(arc.controller_mode)
            self.assertFalse(arc.execution_engine.controller_mode)

            # Activate controller_mode programmatically after initialization
            arc.controller_mode = True
            self.assertTrue(arc.controller_mode)
            self.assertTrue(arc.execution_engine.controller_mode)

            # User-facing ArcEngine blocks close
            res_cmd = arc.process_command_to_result("close notepad")
            self.assertEqual(res_cmd.status, ExecutionStatus.BLOCKED)

            # Underlying ExecutionEngine also sees freeze and blocks both AppClose and WindowClose
            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run") as spied_subp:
                res_app = arc.execution_engine.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res_app.status, ExecutionStatus.BLOCKED)
                self.assertIn("development", res_app.error.lower())
                mock_pyauto.hotkey.assert_not_called()
                spied_subp.assert_not_called()

            res_win = arc.execution_engine.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res)))
            self.assertEqual(res_win.status, ExecutionStatus.BLOCKED)
            user32.PostMessageW.assert_not_called()

            c_mid = get_grant_audit_counters()
            self.assertEqual(c_mid["issued"] - c_before["issued"], 0)
            self.assertEqual(c_mid["consumed"] - c_before["consumed"], 0)

            # Deactivating controller_mode updates execution_engine cleanly too
            arc.controller_mode = False
            self.assertFalse(arc.controller_mode)
            self.assertFalse(arc.execution_engine.controller_mode)

            res_win_ok = arc.execution_engine.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res)))
            self.assertEqual(res_win_ok.status, ExecutionStatus.SUCCESS)
            self.assertEqual(user32.PostMessageW.call_count, 1)

            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

    def test_03_antigravity_agent_enforced_and_mid_run_arc_freeze_blocks_dispatch(self):
        """3. ANTIGRAVITY_AGENT blocks even when controller_mode=False; mid-run arc.controller_mode=True halts close."""
        # A. ANTIGRAVITY_AGENT independent of controller_mode=False
        user32, kernel32 = _make_native_mocks()
        native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
        with patch.dict(os.environ, {**_make_clean_env(), "ANTIGRAVITY_AGENT": "1"}, clear=True):
            arc = ArcEngine(window_resolver=native_res, allow_close=True)
            arc.state = ArcEngine.STATE_ACTIVE
            arc.controller_mode = False
            self.assertFalse(arc.controller_mode)
            self.assertFalse(arc.execution_engine.controller_mode)

            res_cmd = arc.process_command_to_result("close notepad")
            self.assertEqual(res_cmd.status, ExecutionStatus.BLOCKED)

            res_exec = arc.execution_engine.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res)))
            self.assertEqual(res_exec.status, ExecutionStatus.BLOCKED)
            user32.PostMessageW.assert_not_called()

        # B. Mid-run arc.controller_mode = True during active grant halts pre-PostMessageW via synchronized engine_ref
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32_m, kernel32_m = _make_native_mocks()
            native_res_m = WindowsApiResolver(user32=user32_m, kernel32=kernel32_m, allow_close=True)
            arc_m = ArcEngine(window_resolver=native_res_m, allow_close=True)
            in_close = [False]
            real_close = native_res_m.close_window

            def _close_window(hwnd):
                in_close[0] = True
                return real_close(hwnd)

            def _toggle_arc_freeze(hwnd):
                # Flip only inside WindowCloseAction -> close_window, however many validations ran before it
                if in_close[0]:
                    arc_m.controller_mode = True
                return 1

            native_res_m.close_window = _close_window
            user32_m.IsWindowVisible.side_effect = _toggle_arc_freeze
            res_mid = arc_m.execution_engine.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res_m)))
            self.assertTrue(in_close[0], "the close never reached dispatch")
            self.assertEqual(res_mid.status, ExecutionStatus.FAILED)
            user32_m.PostMessageW.assert_not_called()

    def test_04_direct_execution_engine_instances_unaffected(self):
        """4. Direct ExecutionEngine instances continue enforcing their own controller_mode and ANTIGRAVITY_AGENT."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32, kernel32 = _make_native_mocks()
            native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            obs = MagicMock(spec=Observer)
            obs.observe_state.return_value = {"telemetry_available": True, "window_exists": False}
            ver = MagicMock(spec=Verifier)
            ver.verify.return_value = VerificationResult(verified=True, status=ExecutionStatus.SUCCESS)

            eng_frozen = ExecutionEngine(
                observer=obs,
                verifier=ver,
                window_resolver=native_res,
                allow_close=True,
                controller_mode=True,
            )
            res_frozen = eng_frozen.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res)))
            self.assertEqual(res_frozen.status, ExecutionStatus.BLOCKED)
            user32.PostMessageW.assert_not_called()

            eng_open = ExecutionEngine(
                observer=obs,
                verifier=ver,
                window_resolver=native_res,
                allow_close=True,
                controller_mode=False,
            )
            res_open = eng_open.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res)))
            self.assertEqual(res_open.status, ExecutionStatus.SUCCESS)
            self.assertEqual(user32.PostMessageW.call_count, 1)


class TestStrictBooleanAndInvalidHwndValidation(unittest.TestCase):
    """Defect B: Strict boolean & invalid HWND rejection on WindowsApiResolver and MockWindowResolver."""

    INVALID_HWNDS = [True, False, 0, -1, -999, None, "", "1", "1001", 1.0, 1.5, [], {}]

    def test_05_native_resolver_rejects_booleans_and_invalid_hwnds_zero_win32_calls(self):
        """5. Native resolver rejects True, False, 0, negative ints, strings, None, floats with zero User32 calls."""
        user32 = MagicMock()
        kernel32 = MagicMock()
        resolver = WindowsApiResolver(
            user32=user32,
            kernel32=kernel32,
            allow_focus=True,
            allow_minimize=True,
            allow_restore=True,
            allow_maximize=True,
            allow_close=True,
            allow_move=True,
            allow_resize=True,
        )

        with patch.dict(os.environ, _make_clean_env(), clear=True):
            for bad_hwnd in self.INVALID_HWNDS:
                self.assertFalse(resolver.minimize_window(bad_hwnd), f"minimize accepted {bad_hwnd!r}")
                self.assertFalse(resolver.restore_window(bad_hwnd), f"restore accepted {bad_hwnd!r}")
                self.assertFalse(resolver.maximize_window(bad_hwnd), f"maximize accepted {bad_hwnd!r}")
                self.assertFalse(resolver.set_foreground_window(bad_hwnd), f"focus accepted {bad_hwnd!r}")
                self.assertFalse(resolver.close_window(bad_hwnd), f"close accepted {bad_hwnd!r}")
                self.assertFalse(resolver.move_window(bad_hwnd, 100, 100), f"move accepted {bad_hwnd!r}")
                self.assertFalse(resolver.resize_window(bad_hwnd, 800, 600), f"resize accepted {bad_hwnd!r}")
                self.assertIsNone(resolver.get_window_by_hwnd(bad_hwnd), f"get_window_by_hwnd accepted {bad_hwnd!r}")
                self.assertFalse(resolver.is_window_responsive(bad_hwnd), f"is_window_responsive accepted {bad_hwnd!r}")

        user32.IsWindow.assert_not_called()
        user32.IsWindowVisible.assert_not_called()
        user32.IsIconic.assert_not_called()
        user32.IsZoomed.assert_not_called()
        user32.IsHungAppWindow.assert_not_called()
        user32.ShowWindow.assert_not_called()
        user32.CloseWindow.assert_not_called()
        user32.SetForegroundWindow.assert_not_called()
        user32.PostMessageW.assert_not_called()
        user32.SetWindowPos.assert_not_called()

    def test_06_native_resolver_valid_positive_integer_hwnd_preserved(self):
        """6. Valid positive integer HWNDs continue operating properly on WindowsApiResolver."""
        user32, kernel32 = _make_native_mocks(hwnd=1001)
        resolver = WindowsApiResolver(
            user32=user32,
            kernel32=kernel32,
            allow_focus=True,
            allow_minimize=True,
            allow_restore=True,
            allow_maximize=True,
            allow_close=True,
            allow_move=True,
            allow_resize=True,
        )

        with patch.dict(os.environ, _make_clean_env(), clear=True):
            self.assertTrue(resolver.set_foreground_window(1001))
            self.assertTrue(resolver.minimize_window(1001))
            self.assertTrue(resolver.maximize_window(1001))
            self.assertTrue(resolver.move_window(1001, 50, 60))
            self.assertTrue(resolver.resize_window(1001, 640, 480))
            self.assertTrue(resolver.close_window(1001))

            # Restore requires window to be iconic
            user32.IsIconic.return_value = 1
            self.assertTrue(resolver.restore_window(1001))

        user32.SetForegroundWindow.assert_called_once_with(1001)
        user32.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)
        self.assertEqual(user32.ShowWindow.call_count, 3)
        self.assertEqual(user32.SetWindowPos.call_count, 2)

    def test_07_mock_resolver_rejects_booleans_even_when_hwnd_1_registered(self):
        """7. MockWindowResolver rejects True (==1 in Python) and all invalid HWNDs with zero state mutation."""
        resolver = MockWindowResolver()
        w1 = WindowInfo(
            hwnd=1,
            pid=1111,
            title="Window One",
            class_name="TestWnd",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=10,
            y=20,
            width=300,
            height=200,
        )
        w2 = WindowInfo(
            hwnd=2,
            pid=2222,
            title="Foreground Window Two",
            class_name="TestWnd",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
            x=50,
            y=50,
            width=400,
            height=400,
        )
        resolver.add_window(w1)
        resolver.add_window(w2)

        for bad_hwnd in self.INVALID_HWNDS:
            self.assertIsNone(resolver.get_window_by_hwnd(bad_hwnd))
            self.assertFalse(resolver.is_window_responsive(bad_hwnd))
            self.assertFalse(resolver.set_foreground_window(bad_hwnd))
            self.assertFalse(resolver.minimize_window(bad_hwnd))
            self.assertFalse(resolver.maximize_window(bad_hwnd))
            self.assertFalse(resolver.restore_window(bad_hwnd))
            self.assertFalse(resolver.set_window_display_state(bad_hwnd, WindowDisplayState.MINIMIZED))
            self.assertFalse(resolver.close_window(bad_hwnd))
            self.assertFalse(resolver.move_window(bad_hwnd, 999, 999))
            self.assertFalse(resolver.resize_window(bad_hwnd, 999, 999))

        # Verify hwnd=1 is completely untouched despite True == 1 in Python dicts/ints
        snap_1 = resolver.get_window_by_hwnd(1)
        self.assertIsNotNone(snap_1)
        self.assertEqual(snap_1.display_state, WindowDisplayState.NORMAL)
        self.assertFalse(snap_1.is_foreground)
        self.assertEqual((snap_1.x, snap_1.y, snap_1.width, snap_1.height), (10, 20, 300, 200))
        self.assertEqual(resolver.get_foreground_window().hwnd, 2)

    def test_08_mock_resolver_valid_positive_hwnd_1_preserved(self):
        """8. MockWindowResolver continues operating on valid integer hwnd=1 cleanly."""
        resolver = MockWindowResolver()
        resolver.add_window(WindowInfo(
            hwnd=1,
            pid=1111,
            title="Window One",
            class_name="TestWnd",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=10,
            y=20,
            width=300,
            height=200,
        ))

        self.assertIsNotNone(resolver.get_window_by_hwnd(1))
        self.assertTrue(resolver.is_window_responsive(1))
        self.assertTrue(resolver.set_foreground_window(1))
        self.assertTrue(resolver.minimize_window(1))
        self.assertEqual(resolver.get_window_by_hwnd(1).display_state, WindowDisplayState.MINIMIZED)
        self.assertTrue(resolver.restore_window(1))
        self.assertTrue(resolver.maximize_window(1))
        self.assertTrue(resolver.move_window(1, 100, 200))
        self.assertTrue(resolver.resize_window(1, 500, 400))
        self.assertTrue(resolver.close_window(1))
        self.assertIsNone(resolver.get_window_by_hwnd(1))


if __name__ == "__main__":
    unittest.main()
