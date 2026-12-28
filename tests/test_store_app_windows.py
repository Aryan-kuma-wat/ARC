"""
Closing every window of an app, and Store (UWP) app windows, such as Calculator and Settings.

Windows shows Store apps in windows owned by the shared ApplicationFrameHost.exe. The window layouts below were read from
real Windows (build 26100).

Threats covered:
- Closing, focusing or changing another Store app's window, because both windows have the same owner.
- Closing only the first window of an app, or whatever window has the focus. Closing the taskbar with File Explorer.
- Trusting a window title. Ending a process, or sending a key, to close an app.
- A window that changes owner between the approval or the listing and the close request.
- Reporting "closed" while a window is open, or when the desktop could not be read.
"""

import os
import unittest
from dataclasses import replace
from unittest import mock

from actions import STORE_APP_START_CHECKS, AppCloseAction, WindowFocusAction
from app_closer import AppCloser
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from executor import windows_program
from models import (
    ExecutionResult,
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    Intent,
    Plan,
    WindowDisplayState,
    WindowInfo,
)
from observer import Observer
from verifier import Verifier
from window_resolver import STORE_CORE_CLASS, STORE_FRAME_CLASS, MockWindowResolver
from windows_resolver import WindowsApiResolver

HOST = 2465  # one ApplicationFrameHost.exe for every Store app. Windows PIDs are multiples of 4, so never the test's own
CALC, SETTINGS, UNKNOWN, NOTEPAD = 10, 20, 30, 40


def frame(hwnd, app, title, **kwargs):
    return WindowInfo(**{**dict(hwnd=hwnd, pid=HOST, title=title, class_name=STORE_FRAME_CLASS, is_visible=True,
                                is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=False,
                                x=0, y=0, width=800, height=600, process_name=app), **kwargs})


HIDDEN = dict(is_visible=False, display_state=WindowDisplayState.HIDDEN)


class Desktop(MockWindowResolver):
    """In-memory desktop that records every close request."""

    def __init__(self, *windows):
        super().__init__()
        self.asked = []
        for window in windows:
            self.add_window(window)

    def close_window(self, hwnd):
        self.asked.append(hwnd)
        return super().close_window(hwnd)


class StoreAppCase(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k != "ANTIGRAVITY_AGENT"}
        self.keys = mock.MagicMock()
        for patch in (mock.patch.dict(os.environ, env, clear=True),
                      mock.patch.dict("sys.modules", {"pyautogui": self.keys}),
                      mock.patch("observer.time.sleep")):
            patch.start()
            self.addCleanup(patch.stop)
        # tasklist: the app's process keeps running after its window has closed.
        self.run_program = mock.patch("subprocess.run", return_value=mock.Mock(
            returncode=0, stdout='"CalculatorApp.exe","77"\r\n"SystemSettings.exe","78"\r\n')).start()
        self.addCleanup(mock.patch.stopall)
        self.desktop = Desktop(frame(CALC, "CalculatorApp.exe", "Calculator"),
                               frame(SETTINGS, "SystemSettings.exe", "Settings"),
                               frame(UNKNOWN, "ApplicationFrameHost.exe", "Calculator"),
                               frame(NOTEPAD, "notepad.exe", "Calculator - Notepad", pid=9, class_name="Notepad"))

    def close(self, app="calculator", desktop=None):
        desktop = desktop or self.desktop
        engine = ExecutionEngine(window_resolver=desktop, allow_close=True)
        action = AppCloseAction(app, app_closer=AppCloser(window_resolver=desktop))
        with mock.patch.object(Observer._observe_app_close, "__defaults__", (0.0,)):
            return engine.execute_plan(Plan(intent=Intent(goal="CLOSE_APP", raw_command=f"close {app}"),
                                            actions=[action]))

    def assert_no_other_way_was_used(self):
        self.assertEqual(self.keys.mock_calls, [])
        for call in self.run_program.call_args_list:
            self.assertEqual(call.args[0][0], windows_program("tasklist.exe"), "only reading is allowed")


class TestCloseStoreApp(StoreAppCase):
    def test_only_that_apps_window_is_closed_and_its_process_may_live_on(self):
        for app, hwnd in (("calculator", CALC), ("settings", SETTINGS)):
            with self.subTest(app=app):
                self.desktop.asked.clear()
                result = self.close(app)
                self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
                self.assertEqual(self.desktop.asked, [hwnd])
        self.assertEqual({w.hwnd for w in self.desktop.enumerate_windows()}, {UNKNOWN, NOTEPAD})
        self.assert_no_other_way_was_used()

    def test_every_window_of_the_app_is_closed(self):
        self.desktop.add_window(frame(11, "CalculatorApp.exe", "Calculator",
                                      display_state=WindowDisplayState.MINIMIZED))
        self.desktop.add_window(frame(12, "CalculatorApp.exe", "Calculator", **HIDDEN))
        self.assertEqual(self.close().status, ExecutionStatus.SUCCESS)
        self.assertEqual(sorted(self.desktop.asked), [CALC, 11, 12])

    def test_the_inner_part_of_the_app_is_not_asked(self):
        self.desktop.add_window(frame(13, "CalculatorApp.exe", "Calculator", pid=77, class_name=STORE_CORE_CLASS))
        self.close()
        self.assertEqual(self.desktop.asked, [CALC])

    def test_a_window_that_stays_open_is_not_reported_closed(self):
        self.desktop.set_prompt_blocked(CALC)
        result = self.close()
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("still open", result.message)
        self.assert_no_other_way_was_used()

    def test_windows_refusing_the_request_is_a_failure(self):
        self.desktop.set_close_failure(CALC)
        self.assertEqual(self.close().status, ExecutionStatus.FAILED)
        self.assert_no_other_way_was_used()

    def test_a_frame_that_now_shows_another_app_is_left_alone(self):
        changes = {"another app": dict(process_name="SystemSettings.exe"),
                   "unknown app": dict(process_name="ApplicationFrameHost.exe"), "no name": dict(process_name=None),
                   "another owner": dict(pid=99), "another kind": dict(class_name="Notepad")}
        for name, change in changes.items():
            with self.subTest(name):
                desktop = Desktop(frame(CALC, "CalculatorApp.exe", "Calculator"))
                live = replace(desktop.get_window_by_hwnd(CALC), **change)
                with mock.patch.object(desktop, "get_window_by_hwnd", return_value=live):
                    result = self.close(desktop=desktop)
                self.assertEqual(result.status, ExecutionStatus.FAILED)
                self.assertEqual(desktop.asked, [])
        self.assert_no_other_way_was_used()

    def test_a_window_that_fails_to_resolve_stops_the_close(self):
        with mock.patch.object(self.desktop, "enumerate_windows", side_effect=OSError("no desktop")):
            self.assertEqual(self.close().status, ExecutionStatus.FAILED)
        self.assertEqual(self.desktop.asked, [])
        self.assert_no_other_way_was_used()

    def test_background_process_without_a_window_is_never_ended(self):
        desktop = Desktop(frame(SETTINGS, "SystemSettings.exe", "Settings"),
                          WindowInfo(hwnd=13, pid=77, title="Calculator", class_name=STORE_CORE_CLASS,
                                     is_responsive=True, is_foreground=False, process_name="CalculatorApp.exe",
                                     **HIDDEN))
        result = self.close(desktop=desktop)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("no open window", result.message)
        self.assertEqual(desktop.asked, [])
        self.assert_no_other_way_was_used()

    def test_direct_calls_are_refused(self):
        closer = AppCloser(window_resolver=self.desktop)
        self.assertFalse(closer.close_app("calculator")[0])
        self.assertFalse(closer._close_windows("calculator", "CalculatorApp.exe")[0])
        self.assertEqual(self.desktop.asked, [])

    def test_denied_when_close_is_not_allowed(self):
        engine = ExecutionEngine(window_resolver=self.desktop)
        action = AppCloseAction("calculator", app_closer=AppCloser(window_resolver=self.desktop))
        result = engine.execute_plan(Plan(intent=Intent(goal="CLOSE_APP", raw_command="x"), actions=[action]))
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.desktop.asked, [])

    def test_the_engine_gives_the_closer_its_own_resolver(self):
        engine = ArcEngine(window_resolver=self.desktop, allow_close=True)
        self.assertIs(engine.app_closer.window_resolver, self.desktop)


def window(hwnd, app, title="x", class_name="Window", pid=9, **kwargs):
    return frame(hwnd, app, title, pid=pid, class_name=class_name, **kwargs)


class TestCloseOrdinaryApp(StoreAppCase):
    """ARC used to press Alt+F4 in the first window it found, although the prompt says that every window closes."""

    def test_every_window_of_that_app_and_no_other(self):
        for hwnd, app in ((41, "notepad.exe"), (42, "NOTEPAD.EXE"), (43, "notepad++.exe"), (44, "mynotepad.exe"),
                          (45, None), (46, "explorer.exe")):
            self.desktop.add_window(window(hwnd, app, "notepad.exe", pid=hwnd))
        self.desktop.add_window(window(47, "notepad.exe", display_state=WindowDisplayState.MINIMIZED))
        result = self.close("notepad")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertEqual(sorted(self.desktop.asked), [NOTEPAD, 41, 42, 47])
        self.assert_no_other_way_was_used()

    def test_one_window_that_asks_about_unsaved_work_means_not_closed(self):
        self.desktop.add_window(window(41, "notepad.exe"))
        self.desktop.set_prompt_blocked(41)
        result = self.close("notepad")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("still open", result.message)
        self.assert_no_other_way_was_used()

    def test_file_explorer_means_its_folder_windows(self):
        for hwnd, kind in ((50, "Shell_TrayWnd"), (51, "Progman"), (52, "WorkerW"), (53, "Shell_SecondaryTrayWnd")):
            self.desktop.add_window(window(hwnd, "explorer.exe", class_name=kind))
        result = self.close("file explorer")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("no open window", result.message)
        self.desktop.add_window(window(54, "explorer.exe", class_name="CabinetWClass"))
        self.run_program.return_value.stdout = '"explorer.exe","4"\r\n'  # it always runs: it is also the taskbar
        self.assertEqual(self.close("file explorer").status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.desktop.asked, [54])
        self.assert_no_other_way_was_used()

    def test_without_a_resolver_file_explorers_process_is_never_asked(self):
        """It is also the taskbar and the desktop."""
        engine = ExecutionEngine(window_resolver=self.desktop, allow_close=True)
        result = engine.execute_plan(Plan(intent=Intent(goal="CLOSE_APP", raw_command="x"),
                                          actions=[AppCloseAction("file explorer", app_closer=AppCloser())]))
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("Safety abort", result.message)
        self.assert_no_other_way_was_used()

    def test_arc_never_closes_itself(self):
        """The installed ARC.exe has the same name as the Arc browser."""
        self.desktop.add_window(window(60, "ARC.exe", pid=5))
        with mock.patch("app_closer.sys.executable", os.path.join("x", "ARC.exe")):
            self.assertEqual(self.close("arc").status, ExecutionStatus.FAILED)
        self.assertEqual(self.desktop.asked, [])
        with mock.patch("app_closer.sys.executable", os.path.join("x", "ARC-Window.exe")), \
                mock.patch("app_closer.sys.frozen", True, create=True):
            self.assertEqual(self.close("arc").status, ExecutionStatus.FAILED)
        self.assertEqual(self.desktop.asked, [])
        self.desktop.add_window(window(61, "Arc.exe", pid=os.getpid()))
        self.assertEqual(self.close("arc").status, ExecutionStatus.FAILED)  # its own window is left, and it says so
        self.assertEqual(self.desktop.asked, [60])
        for app in ("command prompt", "powershell"):
            self.assertIn("Safety abort", self.close(app).message)
        self.assert_no_other_way_was_used()

    def test_a_window_that_only_hides_is_not_reported_closed(self):
        """Many apps go to the tray instead of closing."""
        def hide(hwnd):
            self.desktop.add_window(window(hwnd, "notepad.exe", **HIDDEN))
            return True

        with mock.patch.object(self.desktop, "close_window", side_effect=hide):
            result = self.close("notepad")
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertIn("tray", result.message)

    def test_a_program_that_runs_on_without_a_window_is_reported(self):
        """Discord, Slack and others keep running in the tray after their window is gone."""
        for tasks, expected, text in (('"NOTEPAD.EXE","9"\r\n', ExecutionStatus.PARTIAL, "is still running"),
                                      ("", ExecutionStatus.PARTIAL, "could not be checked"),
                                      ('"notepad++.exe","9"\r\n', ExecutionStatus.SUCCESS, "")):
            with self.subTest(tasks=tasks):
                self.run_program.return_value.stdout = tasks
                self.desktop.add_window(window(NOTEPAD, "notepad.exe"))
                result = self.close("notepad")
                self.assertEqual(result.status, expected, result.message)
                self.assertIn(text, result.verification_results[0].details)

    def test_a_hidden_helper_window_that_stays_does_not_matter(self):
        self.desktop.add_window(window(41, "notepad.exe", "Default IME", class_name="IME", **HIDDEN))
        self.desktop.set_close_failure(41)  # Windows' own rule: ARC never asks a hidden window
        self.assertEqual(self.close("notepad").status, ExecutionStatus.SUCCESS)

    def test_only_hidden_windows_means_nothing_to_close(self):
        desktop = Desktop(window(41, "notepad.exe", **HIDDEN))
        self.assertIn("no open window", self.close("notepad", desktop).message)
        self.assertEqual(desktop.asked, [])


class TestVerification(StoreAppCase):
    def verify(self, desktop):
        state = ExpectedState(expect_process_running=False, action_kind="app_close", description="closed",
                              app_close={"process": "CalculatorApp.exe", "windows": [CALC], "store": True})
        with mock.patch.object(Observer._observe_app_close, "__defaults__", (0.0,)):
            seen = Observer(window_resolver=desktop).observe_state(state)
        return Verifier().verify(state, seen, "AppClose").status

    def test_outcomes(self):
        calc, other = frame(CALC, "CalculatorApp.exe", "Calculator"), frame(SETTINGS, "SystemSettings.exe", "Settings")
        cases = [
            ("gone", [other], ExecutionStatus.SUCCESS),
            ("its handle now shows another app", [replace(other, hwnd=CALC)], ExecutionStatus.SUCCESS),
            ("only an empty hidden frame is left",
             [other, replace(calc, process_name="ApplicationFrameHost.exe", **HIDDEN)], ExecutionStatus.SUCCESS),
            ("moved to another desktop", [other, replace(calc, **HIDDEN)], ExecutionStatus.NOT_VERIFIED),
            ("still open", [calc], ExecutionStatus.FAILED),
            ("still open, app not identified", [replace(calc, process_name="ApplicationFrameHost.exe")],
             ExecutionStatus.FAILED),
            ("still open, no name", [replace(calc, process_name=None)], ExecutionStatus.FAILED),
            ("another window open", [replace(calc, hwnd=11)], ExecutionStatus.FAILED),
            ("another hidden window", [replace(calc, hwnd=11, **HIDDEN)], ExecutionStatus.NOT_VERIFIED),
            ("nothing could be read", [], ExecutionStatus.NOT_VERIFIED),
        ]
        for name, windows, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.verify(Desktop(*windows)), expected)

    def test_one_window_that_only_left_the_screen_is_not_closed(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator", **HIDDEN)
        for name, app, closed in (("still shows the app", "CalculatorApp.exe", False),
                                  ("no name", None, False), ("empty frame", "ApplicationFrameHost.exe", True)):
            with self.subTest(name):
                desktop = Desktop(replace(calc, process_name=app))
                seen = Observer(window_resolver=desktop).observe_window_state(ExpectedWindowState(
                    target_hwnd=CALC, expect_closed=True, require_visible=False, require_responsive=False,
                    timeout_seconds=0.0))
                self.assertIs(seen["is_closed"], closed)

    def test_no_resolver_and_a_failing_resolver_are_not_verified(self):
        self.assertEqual(self.verify(None), ExecutionStatus.NOT_VERIFIED)
        broken = Desktop(frame(CALC, "CalculatorApp.exe", "Calculator"))
        with mock.patch.object(broken, "get_process_name", side_effect=OSError("x")):
            self.assertEqual(self.verify(broken), ExecutionStatus.NOT_VERIFIED)


class TestWindowActionsOnStoreApps(StoreAppCase):
    def test_a_name_means_that_app_and_not_a_title(self):
        for target, hwnd in (("calculator", CALC), ("settings", SETTINGS)):
            with self.subTest(target=target):
                action = WindowFocusAction(target, window_resolver=self.desktop)
                self.assertTrue(action.validate()[0])
                self.assertEqual(action.resolved_hwnd, hwnd)

    def test_two_windows_of_the_app_are_ambiguous(self):
        self.desktop.add_window(frame(11, "CalculatorApp.exe", "Calculator"))
        self.assertFalse(WindowFocusAction("calculator", window_resolver=self.desktop).validate()[0])


class TestAStoreAppThatIsStillStarting(StoreAppCase):
    """Windows shows the frame first. Until the app is inside, nobody can tell which app it is."""

    def looks(self, target="settings", known_after=None, windows=None):
        starting = frame(UNKNOWN, "ApplicationFrameHost.exe", "Settings")
        desktop = Desktop(*([starting] if windows is None else windows))
        waits = []

        def sleep(_seconds):
            waits.append(1)
            if len(waits) == known_after:
                desktop.add_window(frame(UNKNOWN, "SystemSettings.exe", "Settings"))

        action = WindowFocusAction(target, window_resolver=desktop)
        with mock.patch("actions.time.sleep", side_effect=sleep):
            ok, message = action.validate()
        return ok, message, action, len(waits)

    def test_the_command_waits_until_the_app_is_known(self):
        ok, message, action, waits = self.looks(known_after=3)
        self.assertEqual((ok, action.resolved_hwnd, waits), (True, UNKNOWN, 3), message)

    def test_a_frame_that_is_never_known_is_refused_whatever_its_title_says(self):
        ok, message, action, waits = self.looks()
        self.assertEqual((ok, action.resolved_hwnd, waits), (False, None, STORE_APP_START_CHECKS))
        self.assertIn("Window not found", message)

    def test_it_is_not_taken_for_the_app_if_it_turns_out_to_be_another(self):
        self.assertFalse(self.looks("calculator", known_after=3)[0])

    def test_no_wait_without_such_a_window(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        hidden = frame(UNKNOWN, "ApplicationFrameHost.exe", "Settings", **HIDDEN)
        other = window(41, "ApplicationFrameHost.exe")
        for windows in ([], [calc], [calc, hidden], [other]):
            with self.subTest(windows=len(windows)):
                self.assertEqual(self.looks(windows=windows)[::3], (False, 0))
        self.assertEqual(self.looks("calculator", windows=[calc, frame(UNKNOWN, "ApplicationFrameHost.exe", "x")])[::3],
                         (True, 0))

    def test_no_second_wait_once_the_window_was_approved(self):
        _ok, _message, action, _waits = self.looks(known_after=1)
        action.window_resolver.add_window(frame(UNKNOWN, "ApplicationFrameHost.exe", "Settings"))
        with mock.patch("actions.time.sleep") as sleep:
            self.assertFalse(action.validate()[0])
        sleep.assert_not_called()


class StoreDesktop(Desktop):
    IDS = {"SystemSettings.exe": "Settings!App", "CalculatorApp.exe": "Calc!App"}

    def get_store_app_id(self, window):
        return self.IDS.get(window.process_name)


class TestTheWindowOfAStoreAppThatACommandOpened(StoreAppCase):
    """"open calculator then maximize it": ARC knows the application id it opened, but no process."""

    OPENED = {"pids": [], "hwnds": [], "store_app_id": "calc!app"}

    def wait(self, windows, front, before=frozenset(), after=(), closes=False):
        desktop = StoreDesktop(*windows)
        desktop.set_foreground_hwnd(front)

        def sleep(_seconds):
            for new in after:
                desktop.add_window(new)
                desktop.set_foreground_hwnd(new.hwnd)

        with mock.patch("arc_engine.time.sleep", side_effect=sleep):
            return ArcEngine(window_resolver=desktop)._wait_for_opened_window(
                {**self.OPENED, "windows_before": before}, closes=closes)

    def test_a_new_window_or_the_only_one(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        settings = frame(SETTINGS, "SystemSettings.exe", "Settings")
        second = replace(calc, hwnd=11)
        for name, args in {"new": ([calc, settings], CALC), "new, next to an old one": ([calc, second], 11, {CALC}),
                           "it was open, and Windows showed it again": ([calc, settings], CALC, {CALC, SETTINGS}),
                           "it appears later": ([settings], SETTINGS, {SETTINGS}, [calc])}.items():
            with self.subTest(name):
                expected = 11 if "old one" in name else CALC
                self.assertEqual(self.wait(*args), {"pids": [], "hwnds": [expected]})

    def test_an_app_that_opens_behind_arcs_own_window(self):
        """Home computer, 0.9.2: Settings opened behind ARC.exe, so "open settings then maximize it" was refused."""
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        second = replace(calc, hwnd=11)
        arc = WindowInfo(hwnd=5, pid=55, title="ARC.exe", class_name="ConsoleWindowClass", is_visible=True,
                         is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True)
        for name, windows, before, closes, own, expected in (
                ("its new window", [calc], set(), False, True, [CALC]),
                ("its new window, to close it", [calc], set(), True, True, [CALC]),
                ("a new one next to an old one", [calc, second], {CALC}, True, True, [11]),
                ("its only window, open before", [calc], {CALC}, False, True, [CALC]),
                ("the same, to close it", [calc], {CALC}, True, True, []),
                ("two new ones", [calc, second], set(), False, True, []),
                ("two old ones", [calc, second], {CALC, 11}, False, True, []),
                ("the window in front is not ARC's", [calc], set(), False, False, [])):
            with self.subTest(name):
                desktop = StoreDesktop(arc, *windows)
                desktop.set_foreground_hwnd(5)
                desktop.is_own_window = lambda window, own=own: own and window.hwnd == 5
                with mock.patch("arc_engine.time.sleep"):
                    got = ArcEngine(window_resolver=desktop)._wait_for_opened_window(
                        {**self.OPENED, "windows_before": frozenset(before)}, closes=closes)
                self.assertEqual(got["hwnds"], expected)

    def test_a_known_program_behind_arcs_own_window(self):
        arc = WindowInfo(hwnd=5, pid=55, title="ARC.exe", class_name="ConsoleWindowClass", is_visible=True,
                         is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True)
        its = replace(arc, hwnd=20, pid=77, title="notes", class_name="Notepad", is_foreground=False)
        opened = {"pids": [77], "hwnds": [], "windows_before": frozenset()}
        for name, windows, expected in (("one window", [its], [20]), ("two windows", [its, replace(its, hwnd=21)], []),
                                        ("one with a title", [its, replace(its, hwnd=21, title=" ")], [20])):
            with self.subTest(name):
                desktop = StoreDesktop(arc, *windows)
                desktop.set_foreground_hwnd(5)
                desktop.is_own_window = lambda window: window.hwnd == 5
                with mock.patch("arc_engine.time.sleep"):
                    got = ArcEngine(window_resolver=desktop)._wait_for_opened_window(opened)
                self.assertEqual(got["hwnds"], expected)

    def test_a_close_behind_arcs_own_window_waits_until_the_window_settles(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        arc = WindowInfo(hwnd=5, pid=55, title="ARC.exe", class_name="ConsoleWindowClass", is_visible=True,
                         is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True)
        desktop = StoreDesktop(arc, calc)
        desktop.set_foreground_hwnd(5)
        desktop.is_own_window = lambda window: window.hwnd == 5
        with mock.patch("arc_engine.time.sleep") as slept:
            got = ArcEngine(window_resolver=desktop)._wait_for_opened_window(
                {**self.OPENED, "windows_before": frozenset()}, closes=True)
        self.assertEqual((got["hwnds"], slept.call_count), ([CALC], ArcEngine._SETTLED_AFTER))

    def test_a_window_that_was_already_open_is_not_taken_while_a_new_one_may_come(self):
        """Audit of M26, MEDIUM-1. At the first look the old window is still the only one."""
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        for closes in (False, True):
            with self.subTest(closes=closes):
                got = self.wait([calc], CALC, {CALC}, [replace(calc, hwnd=11)], closes)
                self.assertEqual(got, {"pids": [], "hwnds": [11]})

    def test_a_new_window_must_settle_before_a_step_changes_it(self):
        """Settings went back to its old size right after ARC had maximized it, because it was still starting."""
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        settled = ArcEngine._SETTLED_AFTER
        for name, closes, changes_until, looks in (("it stays as it is", False, 0, settled + 1),
                                                   ("it changes size for a while", False, 7, settled + 8),
                                                   ("it never stops", False, 999, ArcEngine._OLD_WINDOW_CHECKS),
                                                   ("a step that closes", True, 7, 1)):
            with self.subTest(name):
                desktop = StoreDesktop(calc)
                desktop.set_foreground_hwnd(CALC)
                slept = []

                def sleep(_seconds):
                    slept.append(1)
                    if len(slept) <= changes_until:
                        desktop.add_window(replace(desktop.remove_window(CALC), width=300 + len(slept)))
                        desktop.set_foreground_hwnd(CALC)

                with mock.patch("arc_engine.time.sleep", side_effect=sleep):
                    got = ArcEngine(window_resolver=desktop)._wait_for_opened_window(
                        {**self.OPENED, "windows_before": frozenset()}, closes=closes)
                self.assertEqual((got["hwnds"], len(slept) + 1), ([CALC], looks))

    def test_a_new_window_that_leaves_the_front_while_it_settles_is_not_taken(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        settings = frame(SETTINGS, "SystemSettings.exe", "Settings")
        self.assertEqual(self.wait([calc], CALC, after=[settings])["hwnds"], [])

    def test_the_refusal_says_what_arc_saw(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        settings = frame(SETTINGS, "SystemSettings.exe", "Settings")
        unnamed = replace(calc, process_name="ApplicationFrameHost.exe")
        for why, args in {"open, but not in front ('Settings' is in front)": ([calc, settings], SETTINGS),
                          "ARC saw no window of it within 15 seconds ('Settings' is in front)": ([settings], SETTINGS),
                          "did not say which app the window in front belongs to": ([unnamed], CALC),
                          "several windows that were open before": ([calc, replace(calc, hwnd=11)], CALC, {CALC, 11}),
                          "already open before this command": ([calc], CALC, {CALC}, (), True),
                          "did not tell ARC which program it started": ([calc], CALC, None)}.items():
            with self.subTest(why):
                got = self.wait(*args)
                self.assertEqual((got["pids"], got["hwnds"]), ([], []))
                self.assertIn(why, got["why"])

    def test_an_app_that_needs_more_than_five_seconds_is_waited_for(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        settings = frame(SETTINGS, "SystemSettings.exe", "Settings")
        for opened, expected in ((self.OPENED, {"pids": [], "hwnds": [CALC]}), ({"pids": [calc.pid]}, None)):
            with self.subTest(opened):
                desktop = StoreDesktop(settings)
                desktop.set_foreground_hwnd(SETTINGS)
                identity = {**opened, "windows_before": frozenset({SETTINGS})}
                slept = []

                def sleep(_seconds):
                    slept.append(1)
                    if len(slept) == 100:
                        desktop.add_window(calc)
                        desktop.set_foreground_hwnd(CALC)

                with mock.patch("arc_engine.time.sleep", side_effect=sleep):
                    got = ArcEngine(window_resolver=desktop)._wait_for_opened_window(identity, closes=False)
                self.assertEqual(got, expected or identity)

    def test_a_hidden_window_of_the_app_does_not_count(self):
        """Home computer, 0.9.0: Windows kept a second, hidden Settings window, so "maximize it" was always refused."""
        settings = frame(SETTINGS, "SystemSettings.exe", "Settings")
        second = replace(settings, hwnd=11)
        hidden = replace(second, is_visible=False, display_state=WindowDisplayState.HIDDEN, is_foreground=False)
        before = {SETTINGS, 11}
        with mock.patch.dict(self.OPENED, store_app_id=StoreDesktop(settings).get_store_app_id(settings)):
            self.assertEqual(self.wait([settings, hidden], SETTINGS, before)["hwnds"], [SETTINGS])
            self.assertEqual(self.wait([settings, second], SETTINGS, before)["hwnds"], [], "two that can be seen")
            self.assertEqual(self.wait([settings, hidden], SETTINGS, before, closes=True)["hwnds"], [])

    def test_a_step_that_closes_never_gets_a_window_that_was_already_open(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        self.assertEqual(self.wait([calc], CALC, {CALC}, closes=True)["hwnds"], [])
        self.assertEqual(self.wait([calc], CALC, closes=True)["hwnds"], [CALC], "a new one may be closed")

    def test_anything_else_is_not_accepted(self):
        calc = frame(CALC, "CalculatorApp.exe", "Calculator")
        settings = frame(SETTINGS, "SystemSettings.exe", "Settings")
        fake = window(50, "evil.exe", "Calculator")
        for name, args in {"another app is in front": ([calc, settings], SETTINGS),
                           "one of two old windows": ([calc, replace(calc, hwnd=11)], CALC, {CALC, 11}),
                           "an old window next to a new one": ([calc, replace(calc, hwnd=11)], CALC, {CALC}),
                           "only the title fits": ([fake], 50),
                           "still starting": ([replace(calc, process_name="ApplicationFrameHost.exe")], CALC),
                           "no list from before": ([calc], CALC, None)}.items():
            with self.subTest(name):
                self.assertEqual(self.wait(*args)["hwnds"], [])

    def test_the_id_comes_only_from_a_launch_that_worked(self):
        result = ExecutionResult(status=ExecutionStatus.SUCCESS, message="",
                                 action_results=[{"data": {"uwp_app_id": "Calc!App"}}])
        self.assertEqual(ArcEngine._launch_identity_from_result(result),
                         {"pids": [], "hwnds": [], "store_app_id": "Calc!App"})
        for status in (ExecutionStatus.PARTIAL, ExecutionStatus.NOT_VERIFIED, ExecutionStatus.FAILED):
            self.assertIsNone(ArcEngine._launch_identity_from_result(replace(result, status=status)))


class FakeUser32:
    """Top-level windows and their children: {hwnd: (class, pid, cloaked)} and {parent: [child, ...]}."""

    def __init__(self, windows, children):
        self.windows, self.children = windows, children

    def EnumWindows(self, callback, lparam):
        inner = {c for group in self.children.values() for c in group}
        return all(callback(h, lparam) for h in self.windows if h not in inner)

    def EnumChildWindows(self, parent, callback, lparam):
        return all(callback(h, lparam) for h in self.children.get(parent, ()))

    def IsWindow(self, hwnd):
        return hwnd in self.windows

    def IsWindowVisible(self, hwnd):
        return True  # Windows says so for a cloaked window as well

    def GetClassNameW(self, hwnd, buf, _size):
        buf.value = self.windows[hwnd][0]

    def GetWindowThreadProcessId(self, hwnd, pid):
        pid._obj.value = self.windows[hwnd][1]

    def GetWindowTextLengthW(self, _hwnd):
        return 10

    def GetWindowTextW(self, _hwnd, buf, _size):
        buf.value = "Calculator"  # every window has the same title

    def IsIconic(self, _hwnd):
        return False

    IsZoomed = IsHungAppWindow = IsIconic

    def GetForegroundWindow(self):
        return 0


class FakeResolver(WindowsApiResolver):
    IMAGES = {HOST: "ApplicationFrameHost.exe", 77: "CalculatorApp.exe", 78: "SystemSettings.exe", 9: "notepad.exe"}
    APP_IDS = {77: "Calc!App", 78: "Settings!App"}

    def __init__(self, windows, children, frame_ids=None):
        super().__init__(user32=FakeUser32(windows, children), kernel32=mock.MagicMock())
        self.frame_ids = frame_ids or {}

    def _process_image_name(self, pid):
        return self.IMAGES.get(pid)

    def _process_app_id(self, pid):
        return self.APP_IDS.get(pid)

    def _frame_app_id(self, hwnd):
        return self.frame_ids.get(hwnd)

    def _is_cloaked(self, hwnd):
        return self._user32.windows[hwnd][2]


class TestWhichAppAFrameShows(unittest.TestCase):
    def names(self, windows, children, frame_ids=None):
        found = FakeResolver(windows, children, frame_ids).enumerate_windows()
        return {w.hwnd: (w.process_name, w.is_visible) for w in found}

    def test_open_windows_of_two_apps_in_one_host(self):
        names = self.names({CALC: (STORE_FRAME_CLASS, HOST, False), 11: (STORE_CORE_CLASS, 77, False),
                            12: ("ApplicationFrameTitleBarWindow", HOST, False),
                            SETTINGS: (STORE_FRAME_CLASS, HOST, False), 21: (STORE_CORE_CLASS, 78, False)},
                           {CALC: [12, 11], SETTINGS: [21]})
        self.assertEqual(names, {CALC: ("CalculatorApp.exe", True), SETTINGS: ("SystemSettings.exe", True)})

    def test_minimized_windows_use_the_application_id(self):
        windows = {CALC: (STORE_FRAME_CLASS, HOST, False), 11: (STORE_CORE_CLASS, 77, True),
                   SETTINGS: (STORE_FRAME_CLASS, HOST, False), 21: (STORE_CORE_CLASS, 78, True)}
        names = self.names(windows, {}, {CALC: "calc!app", SETTINGS: "Settings!App"})
        self.assertEqual(names[CALC], ("CalculatorApp.exe", True))
        self.assertEqual(names[SETTINGS], ("SystemSettings.exe", True))
        self.assertFalse(names[11][1], "the part left behind is not a window that the user can see")

    def test_a_frame_that_cannot_be_identified_matches_no_app(self):
        core = {11: (STORE_CORE_CLASS, 77, False), 21: (STORE_CORE_CLASS, 78, False)}
        host = {CALC: (STORE_FRAME_CLASS, HOST, False)}
        unknown = ("ApplicationFrameHost.exe", True)
        for name, args in {
            "nothing inside": ({**host, **core}, {}, {}),
            "another app's id": ({**host, 11: core[11]}, {}, {CALC: "Settings!App"}),
            "two apps inside": ({**host, **core}, {CALC: [11, 21]}, {CALC: "Calc!App"}),
            "only the host inside": ({**host, 11: (STORE_CORE_CLASS, HOST, False)}, {CALC: [11]}, {}),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.names(*args)[CALC], unknown)

    def test_the_application_id_is_read_only_from_a_genuine_and_known_frame(self):
        windows = {CALC: (STORE_FRAME_CLASS, HOST, False), 11: (STORE_CORE_CLASS, 77, False),
                   SETTINGS: (STORE_FRAME_CLASS, HOST, False), 50: (STORE_FRAME_CLASS, 9, False),
                   NOTEPAD: ("Notepad", 9, False)}
        resolver = FakeResolver(windows, {CALC: [11]}, dict.fromkeys((CALC, SETTINGS, 50, NOTEPAD), "Calc!App"))
        ids = {w.hwnd: resolver.get_store_app_id(w) for w in resolver.enumerate_windows()}
        self.assertEqual({h for h, app_id in ids.items() if app_id}, {CALC})

    def test_arcs_own_window_is_known_by_its_handle_or_process_only(self):
        resolver = FakeResolver({}, {})
        own = window(50, "ARC.exe", "ARC")
        for name, console, owner, shown, expected in (
                ("the console itself", 50, 50, own, True), ("the terminal that owns the console", 60, 50, own, True),
                ("this process", 0, 0, replace(own, pid=os.getpid()), True), ("same title", 60, 61, own, False),
                ("no console", 0, 50, own, False), ("no answer", mock.Mock(__int__=None), 50, own, False),
                ("no window", 50, 50, None, False)):
            with self.subTest(name):
                resolver._kernel32.GetConsoleWindow.return_value = console
                resolver._user32.GetAncestor = lambda hwnd, _flag, owner=owner: owner
                self.assertIs(resolver.is_own_window(shown), expected)

    def test_other_windows_keep_their_owner(self):
        names = self.names({NOTEPAD: ("Notepad", 9, True), 11: (STORE_CORE_CLASS, 77, False),
                            50: (STORE_FRAME_CLASS, 9, False), 11111: (STORE_CORE_CLASS, 77, False),
                            60: ("Other", HOST, False)}, {NOTEPAD: [11], 50: [11111], 60: []})
        self.assertEqual(names, {NOTEPAD: ("notepad.exe", True), 50: ("notepad.exe", True),
                                 60: ("ApplicationFrameHost.exe", True)})


if __name__ == "__main__":
    unittest.main()
