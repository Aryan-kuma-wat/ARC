"""
ARC Gate 5D Milestone M5D.1 Unit Tests
Window State Models, Resolver Interface, and Dependency Injection Contracts.

100% Offline, Deterministic, In-Memory Tests.
ZERO Win32 / ctypes calls, ZERO OS desktop manipulation, ZERO network calls.
"""

import math
import unittest
from dataclasses import FrozenInstanceError

from models import (
    AmbiguousWindowError,
    ExpectedWindowState,
    WindowDisplayState,
    WindowInfo,
    WindowState,
)
from window_resolver import (
    IWindowResolver,
    MockWindowResolver,
    StaleWindowHandleError,
    WindowNotFoundError,
    WindowResolverError,
    WindowResponsivenessTimeoutError,
    require_window_resolver,
    resolve_unique_window,
)


class TestWindowDisplayState(unittest.TestCase):
    """Test suite for WindowDisplayState enum."""

    def test_enum_members_and_values(self):
        expected = {
            "NORMAL": "NORMAL",
            "MINIMIZED": "MINIMIZED",
            "MAXIMIZED": "MAXIMIZED",
            "HIDDEN": "HIDDEN",
            "UNKNOWN": "UNKNOWN",
        }
        for name, value in expected.items():
            member = WindowDisplayState[name]
            self.assertEqual(member.value, value)
        self.assertEqual(len(WindowDisplayState), 5)


class TestWindowInfo(unittest.TestCase):
    """Test suite for WindowInfo immutable snapshot model."""

    def _create_valid_window(self, **kwargs) -> WindowInfo:
        defaults = {
            "hwnd": 1001,
            "pid": 500,
            "title": "Untitled - Notepad",
            "class_name": "Notepad",
            "is_visible": True,
            "is_responsive": True,
            "display_state": WindowDisplayState.NORMAL,
            "is_foreground": False,
        }
        defaults.update(kwargs)
        return WindowInfo(**defaults)

    def test_valid_construction(self):
        w = self._create_valid_window()
        self.assertEqual(w.hwnd, 1001)
        self.assertEqual(w.pid, 500)
        self.assertEqual(w.title, "Untitled - Notepad")
        self.assertEqual(w.class_name, "Notepad")
        self.assertTrue(w.is_visible)
        self.assertTrue(w.is_responsive)
        self.assertEqual(w.display_state, WindowDisplayState.NORMAL)
        self.assertFalse(w.is_foreground)

    def test_immutability(self):
        w = self._create_valid_window()
        with self.assertRaises(FrozenInstanceError):
            w.hwnd = 9999
        with self.assertRaises(FrozenInstanceError):
            w.title = "New Title"
        with self.assertRaises(FrozenInstanceError):
            w.is_foreground = True

    def test_invalid_hwnd(self):
        invalid_hwnds = [0, -1, -999, "1001", None, 3.14]
        for bad_hwnd in invalid_hwnds:
            with self.subTest(bad_hwnd=bad_hwnd):
                with self.assertRaises(ValueError):
                    self._create_valid_window(hwnd=bad_hwnd)

    def test_invalid_pid(self):
        invalid_pids = [-1, -100, "500", None, 2.5]
        for bad_pid in invalid_pids:
            with self.subTest(bad_pid=bad_pid):
                with self.assertRaises(ValueError):
                    self._create_valid_window(pid=bad_pid)

    def test_invalid_types(self):
        with self.assertRaises(ValueError):
            self._create_valid_window(title=123)
        with self.assertRaises(ValueError):
            self._create_valid_window(class_name=None)
        with self.assertRaises(ValueError):
            self._create_valid_window(is_visible="True")
        with self.assertRaises(ValueError):
            self._create_valid_window(is_responsive=1)
        with self.assertRaises(ValueError):
            self._create_valid_window(display_state="NORMAL")
        with self.assertRaises(ValueError):
            self._create_valid_window(is_foreground=None)


class TestWindowState(unittest.TestCase):
    """Test suite for WindowState observational collection model."""

    def setUp(self):
        self.w1 = WindowInfo(
            hwnd=101, pid=200, title="Document 1 - Word", class_name="OpusApp",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True
        )
        self.w2 = WindowInfo(
            hwnd=102, pid=200, title="Document 2 - Word", class_name="OpusApp",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False
        )
        self.w3 = WindowInfo(
            hwnd=103, pid=200, title="Word Tool Window", class_name="OpusApp",
            is_visible=False, is_responsive=True, display_state=WindowDisplayState.HIDDEN,
            is_foreground=False
        )
        self.w4 = WindowInfo(
            hwnd=104, pid=200, title="Word Dialog (Hung)", class_name="OpusApp",
            is_visible=True, is_responsive=False, display_state=WindowDisplayState.NORMAL,
            is_foreground=False
        )

    def test_empty_window_state(self):
        state = WindowState()
        self.assertIsNone(state.process_name)
        self.assertIsNone(state.pid)
        self.assertEqual(state.window_count, 0)
        self.assertEqual(state.visible_windows, [])
        self.assertEqual(state.responsive_windows, [])
        self.assertIsNone(state.active_window)

    def test_populated_window_state(self):
        state = WindowState(
            process_name="WINWORD.EXE",
            pid=200,
            windows=[self.w1, self.w2, self.w3, self.w4],
            active_window=self.w1,
        )
        self.assertEqual(state.process_name, "WINWORD.EXE")
        self.assertEqual(state.pid, 200)
        self.assertEqual(state.window_count, 4)
        self.assertEqual(len(state.visible_windows), 3)
        self.assertEqual(len(state.responsive_windows), 3)
        self.assertEqual(state.active_window.hwnd, 101)

    def test_find_windows_by_title_substring(self):
        state = WindowState(windows=[self.w1, self.w2, self.w3, self.w4])
        # Case-insensitive search
        matches = state.find_windows_by_title_substring("document")
        self.assertEqual(len(matches), 2)
        self.assertEqual({m.hwnd for m in matches}, {101, 102})

        # Case-sensitive search
        matches_case = state.find_windows_by_title_substring("Document", case_sensitive=True)
        self.assertEqual(len(matches_case), 2)
        matches_case_lower = state.find_windows_by_title_substring("document", case_sensitive=True)
        self.assertEqual(len(matches_case_lower), 0)

        # Non-matching search
        self.assertEqual(state.find_windows_by_title_substring("Excel"), [])

    def test_get_unique_window_by_title(self):
        state = WindowState(windows=[self.w1, self.w2, self.w3, self.w4])
        # Exactly one match
        unique = state.get_unique_window_by_title("Document 1")
        self.assertIsNotNone(unique)
        self.assertEqual(unique.hwnd, 101)

        # Zero matches -> returns None
        self.assertIsNone(state.get_unique_window_by_title("Calculator"))

        # Multiple matches -> raises AmbiguousWindowError (FAIL-CLOSED)
        with self.assertRaises(AmbiguousWindowError) as ctx:
            state.get_unique_window_by_title("Document")
        self.assertIn("Ambiguous window resolution: 2 windows match 'Document'", str(ctx.exception))
        self.assertIn("101", str(ctx.exception))
        self.assertIn("102", str(ctx.exception))

    def test_invalid_construction(self):
        with self.assertRaises(ValueError):
            WindowState(process_name=123)
        with self.assertRaises(ValueError):
            WindowState(pid=-1)
        with self.assertRaises(ValueError):
            WindowState(windows="not a list")
        with self.assertRaises(ValueError):
            WindowState(windows=[self.w1, "not a window"])
        with self.assertRaises(ValueError):
            WindowState(active_window="not a window")


class TestExpectedWindowState(unittest.TestCase):
    """Test suite for ExpectedWindowState verification criteria model."""

    def test_valid_configurations(self):
        exp1 = ExpectedWindowState(target_app="notepad")
        self.assertEqual(exp1.target_app, "notepad")
        self.assertIsNone(exp1.expected_title_contains)
        self.assertTrue(exp1.require_visible)
        self.assertTrue(exp1.require_responsive)
        self.assertFalse(exp1.require_foreground)
        self.assertEqual(exp1.timeout_seconds, 3.0)

        exp2 = ExpectedWindowState(
            expected_title_contains="report.txt",
            require_foreground=True,
            expected_display_state=WindowDisplayState.MAXIMIZED,
            timeout_seconds=5.5,
        )
        self.assertEqual(exp2.expected_title_contains, "report.txt")
        self.assertTrue(exp2.require_foreground)
        self.assertEqual(exp2.expected_display_state, WindowDisplayState.MAXIMIZED)
        self.assertEqual(exp2.timeout_seconds, 5.5)

    def test_missing_both_targets_raises(self):
        with self.assertRaises(ValueError):
            ExpectedWindowState()
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app=None, expected_title_contains=None)
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="", expected_title_contains="   ")

    def test_timeout_validations(self):
        # Negative timeout prohibited
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds=-0.1)
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds=-10.0)

        # Unbounded timeout prohibited (> 60s)
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds=60.1)
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds=1000.0)

        # Non-finite timeouts prohibited
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds=float("inf"))
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds=float("-inf"))
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds=float("nan"))

        # Non-numeric timeout prohibited
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", timeout_seconds="3.0")

        # Zero and boundary timeouts allowed
        exp_zero = ExpectedWindowState(target_app="calc", timeout_seconds=0.0)
        self.assertEqual(exp_zero.timeout_seconds, 0.0)
        exp_max = ExpectedWindowState(target_app="calc", timeout_seconds=60.0)
        self.assertEqual(exp_max.timeout_seconds, 60.0)

    def test_invalid_types(self):
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", require_visible="yes")
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", require_responsive=None)
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", require_foreground=1)
        with self.assertRaises(ValueError):
            ExpectedWindowState(target_app="calc", expected_display_state="NORMAL")


class TestIWindowResolverInterface(unittest.TestCase):
    """Test suite ensuring IWindowResolver is an abstract base class."""

    def test_cannot_instantiate_interface(self):
        with self.assertRaises(TypeError):
            IWindowResolver()

    def test_incomplete_subclass_cannot_instantiate(self):
        class IncompleteResolver(IWindowResolver):
            def enumerate_windows(self):
                return []
        with self.assertRaises(TypeError):
            IncompleteResolver()


class TestMockWindowResolver(unittest.TestCase):
    """Test suite for deterministic MockWindowResolver test harness."""

    def setUp(self):
        self.resolver = MockWindowResolver()
        self.w_notepad = WindowInfo(
            hwnd=501, pid=100, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.w_calc = WindowInfo(
            hwnd=502, pid=200, title="Calculator", class_name="ApplicationFrameWindow",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )

    def test_resolver_compliance(self):
        self.assertIsInstance(self.resolver, IWindowResolver)

    def test_enumerate_and_add_windows(self):
        self.assertEqual(self.resolver.enumerate_windows(), [])
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)

        windows = self.resolver.enumerate_windows()
        self.assertEqual(len(windows), 2)
        hwnds = {w.hwnd for w in windows}
        self.assertEqual(hwnds, {501, 502})

    def test_find_windows_for_process(self):
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)

        notepad_windows = self.resolver.find_windows_for_process(100)
        self.assertEqual(len(notepad_windows), 1)
        self.assertEqual(notepad_windows[0].hwnd, 501)

        empty_windows = self.resolver.find_windows_for_process(999)
        self.assertEqual(empty_windows, [])

        with self.assertRaises(ValueError):
            self.resolver.find_windows_for_process(-1)

    def test_find_windows_by_title(self):
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)

        calc_matches = self.resolver.find_windows_by_title("calc")
        self.assertEqual(len(calc_matches), 1)
        self.assertEqual(calc_matches[0].hwnd, 502)

        no_matches = self.resolver.find_windows_by_title("Word")
        self.assertEqual(no_matches, [])

        with self.assertRaises(ValueError):
            self.resolver.find_windows_by_title(123)

    def test_get_and_set_foreground_window(self):
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)

        # w_calc was initialized with is_foreground=True
        fg = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 502)

        # Transition foreground to w_notepad
        success = self.resolver.set_foreground_window(501)
        self.assertTrue(success)

        fg_after = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg_after)
        self.assertEqual(fg_after.hwnd, 501)
        self.assertTrue(fg_after.is_foreground)

        # Old foreground window is no longer foreground
        old_fg = [w for w in self.resolver.enumerate_windows() if w.hwnd == 502][0]
        self.assertFalse(old_fg.is_foreground)

    def test_set_foreground_invalid_or_stale_hwnd(self):
        self.resolver.add_window(self.w_notepad)

        # Non-existent HWND returns False
        self.assertFalse(self.resolver.set_foreground_window(9999))
        self.assertFalse(self.resolver.set_foreground_window(0))
        self.assertFalse(self.resolver.set_foreground_window(-1))

    def test_activation_failure_simulation(self):
        self.resolver.add_window(self.w_notepad)
        self.resolver.set_activation_failure(501, fail=True)

        # Activation fails per configuration
        self.assertFalse(self.resolver.set_foreground_window(501))

        # Reset activation failure
        self.resolver.set_activation_failure(501, fail=False)
        self.assertTrue(self.resolver.set_foreground_window(501))

    def test_is_window_responsive(self):
        self.resolver.add_window(self.w_notepad)
        self.assertTrue(self.resolver.is_window_responsive(501))

        # Mark hung
        self.resolver.mark_window_hung(501, hung=True)
        self.assertFalse(self.resolver.is_window_responsive(501))

        # Unmark hung
        self.resolver.mark_window_hung(501, hung=False)
        self.assertTrue(self.resolver.is_window_responsive(501))

        # Non-existent HWND
        self.assertFalse(self.resolver.is_window_responsive(9999))

    def test_stale_handle_exceptions(self):
        with self.assertRaises(StaleWindowHandleError):
            self.resolver.set_foreground_hwnd(9999)
        with self.assertRaises(StaleWindowHandleError):
            self.resolver.mark_window_hung(9999)

    def test_remove_and_clear_window(self):
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)
        self.resolver.mark_window_hung(501)
        self.resolver.set_activation_failure(502)

        removed = self.resolver.remove_window(501)
        self.assertIsNotNone(removed)
        self.assertEqual(removed.hwnd, 501)
        self.assertEqual(len(self.resolver.enumerate_windows()), 1)

        self.resolver.clear()
        self.assertEqual(self.resolver.enumerate_windows(), [])
        self.assertIsNone(self.resolver.get_foreground_window())


class TestDependencyInjectionContract(unittest.TestCase):
    """Test suite for dependency-injection boundary validation."""

    def test_valid_injection(self):
        resolver = MockWindowResolver()
        result = require_window_resolver(resolver, "TestComponent")
        self.assertIs(result, resolver)

    def test_missing_resolver_fails_closed(self):
        with self.assertRaises(ValueError) as ctx:
            require_window_resolver(None, "WindowFocusAction")
        self.assertIn("WindowFocusAction requires an explicitly injected IWindowResolver", str(ctx.exception))
        self.assertIn("Implicit real-desktop fallbacks", str(ctx.exception))

    def test_invalid_resolver_type_fails_closed(self):
        with self.assertRaises(TypeError) as ctx:
            require_window_resolver(object(), "WindowFocusAction")
        self.assertIn("must implement IWindowResolver", str(ctx.exception))


class TestAmbiguitySafetyHelper(unittest.TestCase):
    """Test suite for resolve_unique_window ambiguity safety helper."""

    def setUp(self):
        self.w1 = WindowInfo(
            hwnd=101, pid=10, title="Document 1", class_name="App",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.w2 = WindowInfo(
            hwnd=102, pid=10, title="Document 2", class_name="App",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )

    def test_zero_matches_raises_not_found(self):
        with self.assertRaises(WindowNotFoundError) as ctx:
            resolve_unique_window([], "target window 'calc'")
        self.assertIn("No window found matching target window 'calc'", str(ctx.exception))

    def test_single_match_returns_window(self):
        unique = resolve_unique_window([self.w1], "target window 'doc1'")
        self.assertEqual(unique.hwnd, 101)

    def test_multiple_matches_raises_ambiguous_window_error(self):
        with self.assertRaises(AmbiguousWindowError) as ctx:
            resolve_unique_window([self.w1, self.w2], "target window 'doc'")
        self.assertIn("Ambiguous window resolution: 2 windows match target window 'doc'", str(ctx.exception))
        self.assertIn("101", str(ctx.exception))
        self.assertIn("102", str(ctx.exception))
        self.assertIn("Silent first-match selection is prohibited", str(ctx.exception))


class TestGate5D2Remediations(unittest.TestCase):
    """Test suite covering M5D.2-R audit remediations (R-1, R-2, R-3, R-4)."""

    def setUp(self):
        self.resolver = MockWindowResolver()

    # --- R-1 Tests: Single Foreground Window Invariant ---

    def test_r1_adding_two_foreground_windows_enforces_single_foreground(self):
        w1 = WindowInfo(
            hwnd=10, pid=1, title="Win 1", class_name="C1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        w2 = WindowInfo(
            hwnd=20, pid=1, title="Win 2", class_name="C2",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        self.resolver.add_window(w1)
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 10)
        self.assertEqual(sum(1 for w in self.resolver.enumerate_windows() if w.is_foreground), 1)

        # Adding second foreground window demotes the first
        self.resolver.add_window(w2)
        fg = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 20)
        self.assertTrue(fg.is_foreground)

        # Enforce exactly one foreground window in enumerate_windows()
        fg_windows = [w for w in self.resolver.enumerate_windows() if w.is_foreground]
        self.assertEqual(len(fg_windows), 1)
        self.assertEqual(fg_windows[0].hwnd, 20)

        # Verify w1 in enumerate_windows is updated with is_foreground=False
        w1_in_resolver = [w for w in self.resolver.enumerate_windows() if w.hwnd == 10][0]
        self.assertFalse(w1_in_resolver.is_foreground)

    def test_r1_removing_foreground_window_does_not_resurrect_stale_foreground(self):
        w1 = WindowInfo(
            hwnd=10, pid=1, title="Win 1", class_name="C1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        w2 = WindowInfo(
            hwnd=20, pid=1, title="Win 2", class_name="C2",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        self.resolver.add_window(w1)
        self.resolver.add_window(w2)

        # Remove the active foreground window (w2)
        self.resolver.remove_window(20)

        # Foreground must be None; w1 must NOT be resurrected
        self.assertIsNone(self.resolver.get_foreground_window())
        self.assertEqual(sum(1 for w in self.resolver.enumerate_windows() if w.is_foreground), 0)

    def test_r1_removing_non_foreground_window_preserves_foreground(self):
        w1 = WindowInfo(
            hwnd=10, pid=1, title="Win 1", class_name="C1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        w2 = WindowInfo(
            hwnd=20, pid=1, title="Win 2", class_name="C2",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.resolver.add_window(w1)
        self.resolver.add_window(w2)

        self.resolver.remove_window(20)
        fg = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 10)

    def test_r1_repeated_foreground_transitions(self):
        w1 = WindowInfo(
            hwnd=10, pid=1, title="Win 1", class_name="C1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        w2 = WindowInfo(
            hwnd=20, pid=1, title="Win 2", class_name="C2",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        w3 = WindowInfo(
            hwnd=30, pid=1, title="Win 3", class_name="C3",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.resolver.add_window(w1)
        self.resolver.add_window(w2)
        self.resolver.add_window(w3)

        for target_hwnd in [10, 20, 30, 10, 30, 20]:
            self.assertTrue(self.resolver.set_foreground_window(target_hwnd))
            fg = self.resolver.get_foreground_window()
            self.assertEqual(fg.hwnd, target_hwnd)
            fg_list = [w for w in self.resolver.enumerate_windows() if w.is_foreground]
            self.assertEqual(len(fg_list), 1)
            self.assertEqual(fg_list[0].hwnd, target_hwnd)

    # --- R-2 Tests: Cross-Field Window State Validation ---

    def test_r2_hidden_and_visible_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            WindowInfo(
                hwnd=1, pid=1, title="T", class_name="C",
                is_visible=True, is_responsive=True,
                display_state=WindowDisplayState.HIDDEN, is_foreground=False,
            )
        self.assertIn("display_state HIDDEN is incompatible with is_visible=True", str(ctx.exception))

    def test_r2_invisible_and_foreground_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            WindowInfo(
                hwnd=1, pid=1, title="T", class_name="C",
                is_visible=False, is_responsive=True,
                display_state=WindowDisplayState.NORMAL, is_foreground=True,
            )
        self.assertIn("Invisible window", str(ctx.exception))
        self.assertIn("cannot hold foreground focus", str(ctx.exception))

    def test_r2_minimized_and_foreground_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            WindowInfo(
                hwnd=1, pid=1, title="T", class_name="C",
                is_visible=True, is_responsive=True,
                display_state=WindowDisplayState.MINIMIZED, is_foreground=True,
            )
        self.assertIn("Minimized window", str(ctx.exception))
        self.assertIn("cannot hold foreground focus", str(ctx.exception))

    def test_r2_valid_boundary_states(self):
        # Valid: Hidden window with is_visible=False
        w_hidden = WindowInfo(
            hwnd=1, pid=1, title="T", class_name="C",
            is_visible=False, is_responsive=True,
            display_state=WindowDisplayState.HIDDEN, is_foreground=False,
        )
        self.assertFalse(w_hidden.is_visible)

        # Valid: Minimized window with is_foreground=False
        w_min = WindowInfo(
            hwnd=2, pid=1, title="T", class_name="C",
            is_visible=True, is_responsive=True,
            display_state=WindowDisplayState.MINIMIZED, is_foreground=False,
        )
        self.assertEqual(w_min.display_state, WindowDisplayState.MINIMIZED)

        # Valid: Normal foreground window
        w_normal_fg = WindowInfo(
            hwnd=3, pid=1, title="T", class_name="C",
            is_visible=True, is_responsive=True,
            display_state=WindowDisplayState.NORMAL, is_foreground=True,
        )
        self.assertTrue(w_normal_fg.is_foreground)

        # Valid: Maximized foreground window
        w_max_fg = WindowInfo(
            hwnd=4, pid=1, title="T", class_name="C",
            is_visible=True, is_responsive=True,
            display_state=WindowDisplayState.MAXIMIZED, is_foreground=True,
        )
        self.assertTrue(w_max_fg.is_foreground)

    # --- R-3 Tests: timeout_ms Validation ---

    def test_r3_timeout_ms_validation(self):
        w = WindowInfo(
            hwnd=1, pid=1, title="T", class_name="C",
            is_visible=True, is_responsive=True,
            display_state=WindowDisplayState.NORMAL, is_foreground=False,
        )
        self.resolver.add_window(w)

        # Valid timeouts
        self.assertTrue(self.resolver.is_window_responsive(1, timeout_ms=500))
        self.assertTrue(self.resolver.is_window_responsive(1, timeout_ms=1))
        self.assertTrue(self.resolver.is_window_responsive(1, timeout_ms=10000))

        # Invalid timeouts: booleans, zero, negative, floats, strings, None
        invalid_timeouts = [True, False, 0, -1, -500, 3.14, "500", None, [], {}]
        for bad_timeout in invalid_timeouts:
            with self.subTest(bad_timeout=bad_timeout):
                with self.assertRaises(ValueError) as ctx:
                    self.resolver.is_window_responsive(1, timeout_ms=bad_timeout)
                self.assertIn("timeout_ms must be a positive integer strictly greater than zero", str(ctx.exception))

    # --- R-4 Tests: Empty/Whitespace Title Query Rejection ---

    def test_r4_empty_title_queries_rejected_in_mock_resolver(self):
        w = WindowInfo(
            hwnd=1, pid=1, title="Untitled - Notepad", class_name="C",
            is_visible=True, is_responsive=True,
            display_state=WindowDisplayState.NORMAL, is_foreground=False,
        )
        self.resolver.add_window(w)

        with self.assertRaises(ValueError) as ctx:
            self.resolver.find_windows_by_title("")
        self.assertIn("title_query must be a non-empty string", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            self.resolver.find_windows_by_title("   ")
        self.assertIn("title_query must be a non-empty string", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            self.resolver.find_windows_by_title("\t \n ")
        self.assertIn("title_query must be a non-empty string", str(ctx.exception))

        # Valid non-empty queries still work
        self.assertEqual(len(self.resolver.find_windows_by_title("Notepad")), 1)
        self.assertEqual(len(self.resolver.find_windows_by_title("notepad", case_sensitive=False)), 1)
        self.assertEqual(len(self.resolver.find_windows_by_title("notepad", case_sensitive=True)), 0)

    def test_r4_empty_title_queries_rejected_in_window_state(self):
        w = WindowInfo(
            hwnd=1, pid=1, title="Untitled - Notepad", class_name="C",
            is_visible=True, is_responsive=True,
            display_state=WindowDisplayState.NORMAL, is_foreground=False,
        )
        state = WindowState(windows=[w])

        with self.assertRaises(ValueError) as ctx:
            state.find_windows_by_title_substring("")
        self.assertIn("substring must be a non-empty string", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            state.find_windows_by_title_substring("   ")
        self.assertIn("substring must be a non-empty string", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            state.get_unique_window_by_title("")
        self.assertIn("substring must be a non-empty string", str(ctx.exception))

        # Valid non-empty queries still work
        self.assertEqual(len(state.find_windows_by_title_substring("Notepad")), 1)
        self.assertIsNotNone(state.get_unique_window_by_title("Notepad"))


if __name__ == "__main__":
    unittest.main()
