"""
ARC Gate 5D Milestone M5D.5 Unit Tests
Windows Desktop Observation Resolver & Security Boundary Tests.

READ-ONLY SECURITY BOUNDARY ENFORCED:
- Zero desktop manipulation
- Zero focus modifications
- Zero display-state transitions
- Controlled deterministic ctypes mocking & live Windows platform guards
"""

import ctypes
import os
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch
from typing import List, Optional

from models import (
    AmbiguousWindowError,
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    FailureCategory,
    Intent,
    Plan,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import (
    IWindowResolver,
    MockWindowResolver,
    resolve_unique_window,
)
from windows_resolver import WindowsApiResolver, running_processes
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


class TestWindowsApiResolverInterface(unittest.TestCase):
    """Test suite verifying IWindowResolver compliance and read-only fail-closed boundary."""

    def test_implements_iwindow_resolver(self):
        resolver = WindowsApiResolver()
        self.assertIsInstance(resolver, IWindowResolver)
        self.assertTrue(issubclass(WindowsApiResolver, IWindowResolver))

    def test_all_interface_methods_present(self):
        resolver = WindowsApiResolver()
        for method_name in [
            "enumerate_windows",
            "find_windows_for_process",
            "find_windows_by_title",
            "get_window_by_hwnd",
            "get_foreground_window",
            "set_foreground_window",
            "is_window_responsive",
            "set_window_display_state",
            "minimize_window",
            "maximize_window",
            "restore_window",
        ]:
            self.assertTrue(hasattr(resolver, method_name), f"Missing method {method_name}")
            self.assertTrue(callable(getattr(resolver, method_name)))

    def test_mutation_methods_fail_closed(self):
        """CRITICAL: All mutation methods MUST fail closed and return False."""
        resolver = WindowsApiResolver()
        self.assertFalse(resolver.set_foreground_window(101))
        self.assertFalse(resolver.set_window_display_state(101, WindowDisplayState.MINIMIZED))
        self.assertFalse(resolver.minimize_window(101))
        self.assertFalse(resolver.maximize_window(101))
        self.assertFalse(resolver.restore_window(101))

    def test_actions_with_windows_resolver_fail_closed(self):
        """Window actions executed against WindowsApiResolver MUST fail closed."""
        # Use a controlled resolver with 1 valid window
        mock_user32 = MagicMock()
        mock_user32.IsWindow.return_value = 1
        mock_user32.GetWindowThreadProcessId.return_value = 1
        mock_user32.GetWindowTextLengthW.return_value = 7
        mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", "Notepad")
        mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "NotepadClass")
        mock_user32.IsWindowVisible.return_value = 1
        mock_user32.IsIconic.return_value = 0
        mock_user32.IsZoomed.return_value = 0
        mock_user32.IsHungAppWindow.return_value = 0
        mock_user32.GetForegroundWindow.return_value = 101
        mock_user32.SetForegroundWindow.return_value = 0

        def fake_enum(cb, lparam):
            cb(101, 0)
            return True
        mock_user32.EnumWindows.side_effect = fake_enum

        mock_kernel32 = MagicMock()
        mock_kernel32.OpenProcess.return_value = 0

        resolver = WindowsApiResolver(user32=mock_user32, kernel32=mock_kernel32)

        action_focus = WindowFocusAction(target="101", window_resolver=resolver)
        succ, msg, data = action_focus.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "ACTION_FAILED")

        action_min = WindowMinimizeAction(target="101", window_resolver=resolver)
        succ_min, msg_min, data_min = action_min.execute()
        self.assertFalse(succ_min)
        self.assertEqual(data_min["status"], "ACTION_FAILED")

        action_max = WindowMaximizeAction(target="101", window_resolver=resolver)
        succ_max, msg_max, data_max = action_max.execute()
        self.assertFalse(succ_max)
        self.assertEqual(data_max["status"], "ACTION_FAILED")

        # A window at its normal size needs no restore (M33), so this one is maximized.
        mock_user32.IsZoomed.return_value = 1
        action_res = WindowRestoreAction(target="101", window_resolver=resolver)
        succ_res, msg_res, data_res = action_res.execute()
        self.assertFalse(succ_res)
        self.assertEqual(data_res["status"], "ACTION_FAILED")
        mock_user32.ShowWindow.assert_not_called()


class TestWindowsApiResolverControlledQueries(unittest.TestCase):
    """Controlled deterministic tests using injected native library test doubles."""

    def setUp(self):
        self.mock_user32 = MagicMock()
        # Default mock behavior: window exists, visible, normal, responsive
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.IsWindowVisible.return_value = 1
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0
        self.mock_user32.IsHungAppWindow.return_value = 0
        self.mock_user32.GetWindowThreadProcessId.return_value = 1
        self.mock_user32.GetWindowTextLengthW.return_value = 64
        self.mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", f"Window-{h}")
        self.mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "SampleClass")
        self.mock_user32.GetForegroundWindow.return_value = 100
        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.return_value = 0

        self.resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)

    def test_controlled_enumeration(self):
        def fake_enum(cb, lparam):
            cb(100, 0)
            cb(200, 0)
            return True

        self.mock_user32.EnumWindows.side_effect = fake_enum

        windows = self.resolver.enumerate_windows()
        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[0].hwnd, 100)
        self.assertEqual(windows[0].title, "Window-100")
        self.assertTrue(windows[0].is_foreground)
        self.assertEqual(windows[1].hwnd, 200)
        self.assertFalse(windows[1].is_foreground)

    def test_controlled_invalid_hwnd(self):
        self.assertIsNone(self.resolver.get_window_by_hwnd(-1))
        self.assertIsNone(self.resolver.get_window_by_hwnd(0))
        self.assertIsNone(self.resolver.get_window_by_hwnd("not-int"))

    def test_controlled_stale_hwnd(self):
        self.mock_user32.IsWindow.return_value = 0  # Window closed / stale
        self.assertIsNone(self.resolver.get_window_by_hwnd(100))

    def test_controlled_foreground_query(self):
        self.mock_user32.GetForegroundWindow.return_value = 100
        fg = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 100)
        self.assertTrue(fg.is_foreground)

    def test_controlled_no_foreground_window(self):
        self.mock_user32.GetForegroundWindow.return_value = 0
        fg = self.resolver.get_foreground_window()
        self.assertIsNone(fg)

    def test_controlled_visibility_query(self):
        self.mock_user32.IsWindowVisible.return_value = 0
        w = self.resolver.get_window_by_hwnd(100)
        self.assertIsNotNone(w)
        self.assertFalse(w.is_visible)
        self.assertEqual(w.display_state, WindowDisplayState.HIDDEN)
        self.assertFalse(w.is_foreground)

    def test_controlled_display_states(self):
        # Minimized
        self.mock_user32.IsIconic.return_value = 1
        self.mock_user32.IsZoomed.return_value = 0
        w_min = self.resolver.get_window_by_hwnd(100)
        self.assertEqual(w_min.display_state, WindowDisplayState.MINIMIZED)
        self.assertFalse(w_min.is_foreground)

        # Maximized
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 1
        w_max = self.resolver.get_window_by_hwnd(100)
        self.assertEqual(w_max.display_state, WindowDisplayState.MAXIMIZED)

        # Normal
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0
        w_norm = self.resolver.get_window_by_hwnd(100)
        self.assertEqual(w_norm.display_state, WindowDisplayState.NORMAL)

    def test_controlled_responsiveness(self):
        self.mock_user32.IsHungAppWindow.return_value = 1
        self.assertFalse(self.resolver.is_window_responsive(100))

        self.mock_user32.IsHungAppWindow.return_value = 0
        self.assertTrue(self.resolver.is_window_responsive(100))

    def test_controlled_responsiveness_invalid_timeout(self):
        with self.assertRaises(ValueError):
            self.resolver.is_window_responsive(100, timeout_ms=-50)
        with self.assertRaises(ValueError):
            self.resolver.is_window_responsive(100, timeout_ms=0)
        with self.assertRaises(ValueError):
            self.resolver.is_window_responsive(100, timeout_ms=True)

    def test_controlled_duplicate_titles_and_ambiguity(self):
        def fake_enum(cb, lparam):
            cb(101, 0)
            cb(102, 0)
            return True

        self.mock_user32.EnumWindows.side_effect = fake_enum
        self.mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", "Document - Word")

        matches = self.resolver.find_windows_by_title("Word")
        self.assertEqual(len(matches), 2)
        with self.assertRaises(AmbiguousWindowError):
            resolve_unique_window(matches, "query 'Word'")

    def test_controlled_windows_disappearing_during_enumeration(self):
        def fake_enum(cb, lparam):
            cb(101, 0)
            # Window 102 closes right before callback
            cb(102, 0)
            return True

        self.mock_user32.EnumWindows.side_effect = fake_enum

        def is_window_dynamic(h):
            return 1 if h == 101 else 0

        self.mock_user32.IsWindow.side_effect = is_window_dynamic

        windows = self.resolver.enumerate_windows()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].hwnd, 101)

    def test_controlled_native_api_failure(self):
        self.mock_user32.EnumWindows.side_effect = OSError("Access denied")
        windows = self.resolver.enumerate_windows()
        self.assertEqual(windows, [])


class TestWindowsApiResolverLivePlatform(unittest.TestCase):
    """
    Live platform tests on actual Windows OS.
    Guarded with platform check; skipped on non-Windows platforms.
    """

    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("Live Windows API tests require a Windows platform.")
        self.resolver = WindowsApiResolver()

    def test_live_instantiation(self):
        self.assertIsNotNone(self.resolver)
        self.assertTrue(self.resolver._is_windows)

    def test_live_enumeration_returns_list(self):
        windows = self.resolver.enumerate_windows()
        self.assertIsInstance(windows, list)
        for w in windows:
            self.assertIsInstance(w, WindowInfo)
            self.assertIsInstance(w.hwnd, int)
            self.assertGreater(w.hwnd, 0)

    def test_live_foreground_query(self):
        fg = self.resolver.get_foreground_window()
        if fg is not None:
            self.assertIsInstance(fg, WindowInfo)
            self.assertTrue(fg.is_foreground)

    def test_live_invalid_hwnd_query(self):
        self.assertIsNone(self.resolver.get_window_by_hwnd(-999))
        self.assertIsNone(self.resolver.get_window_by_hwnd(0))

    def test_live_responsiveness_query(self):
        # Non-existent handle returns False
        self.assertFalse(self.resolver.is_window_responsive(99999999))

    def test_live_mutation_methods_return_false(self):
        self.assertFalse(self.resolver.set_foreground_window(1))
        self.assertFalse(self.resolver.set_window_display_state(1, WindowDisplayState.MINIMIZED))
        self.assertFalse(self.resolver.minimize_window(1))
        self.assertFalse(self.resolver.maximize_window(1))
        self.assertFalse(self.resolver.restore_window(1))


class TestObserverAndVerifierWithWindowsResolver(unittest.TestCase):
    """Verify Observer and Verifier operate correctly when injected with WindowsApiResolver."""

    def setUp(self):
        self.mock_user32 = MagicMock()
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.IsWindowVisible.return_value = 1
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0
        self.mock_user32.IsHungAppWindow.return_value = 0
        self.mock_user32.GetWindowThreadProcessId.return_value = 500
        self.mock_user32.GetWindowTextLengthW.return_value = 7
        self.mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", "Notepad")
        self.mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "Notepad")
        self.mock_user32.GetForegroundWindow.return_value = 101
        self.mock_kernel32 = MagicMock()
        self.mock_kernel32.OpenProcess.return_value = 0

        self.resolver = WindowsApiResolver(user32=self.mock_user32, kernel32=self.mock_kernel32)

    def test_observer_with_windows_resolver_queries_state(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_hwnd=101)
        obs = observer.observe_window_state(exp)

        self.assertTrue(obs["telemetry_available"])
        self.assertTrue(obs["exists"])
        self.assertEqual(obs["hwnd"], 101)
        self.assertEqual(obs["title"], "Notepad")
        self.assertTrue(obs["is_foreground"])
        self.assertEqual(obs["display_state"], "NORMAL")

    def test_observer_read_only_invariance(self):
        observer = Observer(window_resolver=self.resolver)
        exp = ExpectedWindowState(target_hwnd=101)

        # Call observe multiple times
        for _ in range(5):
            obs = observer.observe_window_state(exp)
            self.assertTrue(obs["exists"])

        # Invariant: mutation methods were NEVER called on User32
        self.assertFalse(hasattr(self.mock_user32, "SetForegroundWindow") and self.mock_user32.SetForegroundWindow.called)
        self.assertFalse(hasattr(self.mock_user32, "ShowWindow") and self.mock_user32.ShowWindow.called)

    def test_verifier_evaluates_windows_resolver_telemetry(self):
        observer = Observer(window_resolver=self.resolver)
        verifier = Verifier()

        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                require_foreground=True,
                expected_display_state=WindowDisplayState.NORMAL,
            )
        )
        obs_data = observer.observe_state(exp_state)
        res = verifier.verify(exp_state, obs_data, "WindowFocus")

        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)

    def test_false_success_with_windows_resolver(self):
        """Action claims success, but WindowsApiResolver observes unmutated state -> FAILED."""
        # Simulated scenario: window 101 is NOT the foreground window (foreground is 201)
        self.mock_user32.GetForegroundWindow.return_value = 201

        observer = Observer(window_resolver=self.resolver)
        verifier = Verifier()

        exp_state = ExpectedState(
            window_state=ExpectedWindowState(
                target_hwnd=101,
                require_foreground=True,
            )
        )
        obs_data = observer.observe_state(exp_state)
        res = verifier.verify(exp_state, obs_data, "WindowFocus")

        # Must NOT be verified!
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.category, FailureCategory.VERIFICATION_FAILED)


class TestArcEngineDependencyInjection(unittest.TestCase):
    """Test suite verifying explicit dependency injection without hidden fallbacks."""

    def test_arc_engine_default_has_no_windows_resolver(self):
        engine = ArcEngine()
        self.assertIsNone(engine.window_resolver)
        self.assertIsNone(engine.planner.window_resolver)
        self.assertIsNone(engine.execution_engine.window_resolver)

    def test_arc_engine_explicit_windows_resolver_flag(self):
        engine = ArcEngine(use_real_windows_resolver=True)
        self.assertIsInstance(engine.window_resolver, WindowsApiResolver)
        self.assertIs(engine.planner.window_resolver, engine.window_resolver)
        self.assertIs(engine.execution_engine.window_resolver, engine.window_resolver)

    def test_arc_engine_explicit_injected_instance(self):
        custom_res = MockWindowResolver()
        engine = ArcEngine(window_resolver=custom_res)
        self.assertIs(engine.window_resolver, custom_res)


class TestRunningProcesses(unittest.TestCase):
    """The list of running programs that decides whether a launch is confirmed. Half a list must never count."""

    def read(self, programs, last_error=18, snapshot=5):
        left = list(programs)

        def step(_snapshot, entry):
            if not left:
                return 0
            entry._obj.th32ProcessID, entry._obj.szExeFile = left.pop(0)
            return 1
        kernel32 = MagicMock()
        kernel32.CreateToolhelp32Snapshot.return_value = snapshot
        kernel32.Process32FirstW.side_effect = kernel32.Process32NextW.side_effect = step
        with patch("ctypes.get_last_error", return_value=last_error, create=True):
            return running_processes(kernel32), kernel32.CloseHandle.call_count

    def test_every_program_is_read_in_lower_case(self):
        self.assertEqual(self.read([(4, "System"), (70, "Notepad.exe")]), ([(4, "system"), (70, "notepad.exe")], 1))

    def test_a_list_that_ended_early_or_is_empty_is_no_list(self):
        self.assertEqual(self.read([(4, "System")], last_error=5), (None, 1))
        self.assertEqual(self.read([]), (None, 1))
        for bad in (0, None, ctypes.c_void_p(-1).value):
            self.assertEqual(self.read([(4, "System")], snapshot=bad), (None, 0))

    def test_the_observer_uses_it_only_when_tasklist_gives_no_answer(self):
        listed = MagicMock(returncode=0, stdout='"Chrome.exe","9","Console","1","1 K"\n')
        observer = Observer()
        with patch("observer.windows_program", side_effect=lambda name: name), \
                patch("observer.subprocess.CREATE_NO_WINDOW", 0, create=True), \
                patch("observer.running_processes", return_value=[(70, "notepad.exe")]) as direct:
            with patch("observer.subprocess.run", return_value=listed):
                self.assertEqual(observer._get_running_processes(), [(9, "chrome.exe")])
                self.assertTrue(observer._check_process_running_once("Chrome"))
                direct.assert_not_called()
            for failed in ({"side_effect": subprocess.TimeoutExpired("tasklist", 5)},
                           {"return_value": MagicMock(returncode=1, stdout="")}):
                with self.subTest(failed=failed), patch("observer.subprocess.run", **failed):
                    direct.return_value = [(70, "notepad.exe")]
                    self.assertEqual(observer._get_running_processes(), [(70, "notepad.exe")])
                    self.assertIs(observer._check_process_running_once("Notepad"), True)
                    self.assertIs(observer._check_process_running_once("pad.exe"), False)
                    direct.return_value = None  # unknown, never "not running"
                    self.assertIsNone(observer._get_running_processes())
                    self.assertIsNone(observer._check_process_running_once("Notepad"))

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_the_real_list_has_this_program_and_agrees_with_tasklist(self):
        listed = dict(running_processes())
        self.assertEqual(listed[os.getpid()], os.path.basename(sys.executable).lower())
        with patch("observer.running_processes", return_value=None), patch("observer.TASKLIST_TIMEOUT_S", 60):
            slow = dict(Observer()._get_running_processes())
        both = listed.keys() & slow.keys() - {0}  # Windows has two names for process 0
        self.assertGreater(len(both), 10)
        self.assertEqual({pid: listed[pid] for pid in both}, {pid: slow[pid] for pid in both})


if __name__ == "__main__":
    unittest.main()
