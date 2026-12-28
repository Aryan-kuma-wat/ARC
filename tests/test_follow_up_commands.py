"""
"it" in a command of its own, typed in ARC's window: the window that ARC's last step opened or used, and no other.

A user has to be in ARC's window to type, so before every command here that window is in front, as on a real computer.
"""

import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for folder in (ROOT, os.path.join(ROOT, "eval")):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import file_access
from app_resolver import AppResolver
import planner_engine_eval as engine_eval
from models import ExecutionResult, ExecutionStatus, FailureCategory, LastUsedWindow, WindowDisplayState
from permission import ApprovalDecision, PlanApprover
from phrase_normalizer import closest
from window_resolver import STORE_FRAME_CLASS, MockWindowResolver
from windows_resolver import WindowsApiResolver

ARC, OLD, OTHER = 500, 700, 800


class Desktop(MockWindowResolver):
    """Changes windows in memory and records every change that ARC asked for."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def is_own_window(self, window):
        return window is not None and window.hwnd == ARC

    def get_store_app_id(self, window):
        return "calc!app" if window is not None and window.class_name == STORE_FRAME_CLASS else None


def _recorded(name):
    def change(self, hwnd, *args):
        self.calls.append((name.replace("_window", ""), hwnd, *args))
        done = getattr(MockWindowResolver, name)(self, hwnd, *args)
        if name in ("maximize_window", "restore_window"):  # Windows brings the window to the front
            self.set_foreground_hwnd(hwnd)
        return done
    return change


for _name in ("minimize_window", "maximize_window", "restore_window", "close_window", "move_window", "resize_window",
              "set_foreground_window"):
    setattr(Desktop, _name, _recorded(_name))


class User(PlanApprover):
    def __init__(self):
        self.answer, self.while_reading = ApprovalDecision.APPROVED, lambda: None

    def decide(self, request):
        self.while_reading()
        return self.answer


class FollowUpCase(unittest.TestCase):
    def setUp(self):
        for patch in (mock.patch.dict(os.environ), mock.patch("arc_engine.time.sleep"),
                      mock.patch("observer.time.sleep"), mock.patch("sys.stdout")):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        folder = tempfile.TemporaryDirectory(prefix="arc_follow_")
        self.addCleanup(folder.cleanup)
        self.desktop, self.user, self.launches = Desktop(), User(), 0
        allowed = {f"allow_{name}": True for name in
                   ("focus", "minimize", "maximize", "restore", "close", "move", "resize")}
        documents = os.path.realpath(os.path.join(folder.name, "home", "Documents"))
        os.makedirs(documents)
        self.world = engine_eval.EngineWorld(
            SimpleNamespace(window_fixture=[], context={}), engine_eval.hostile_transport("open_cmd"),
            Path(folder.name), dict(allowed, window_resolver=self.desktop, plan_approver=self.user, allow_files=True,
                                    approved_folders=file_access.ApprovedFolders([documents], protected=[])))
        simulated = self.world._simulated_outcome

        def launch(actions):
            self.launches += 1
            self.world._LAUNCHED_HWND, self.world._LAUNCHED_PID = 9000 + self.launches, 90000 + self.launches
            return simulated(actions)
        self.world._simulated_outcome = launch
        self.show("notepad", ARC, title="ARC", process_name="WindowsTerminal.exe")

    def show(self, app, hwnd, **changes):
        window = dataclasses.replace(engine_eval._window(app, False), hwnd=hwnd, pid=hwnd + 1, **changes)
        self.desktop.add_window(window)
        return window

    def context(self):
        return self.world.engine.context_store.get_context()

    def type(self, command):
        """Returns the result and what was done to windows."""
        self.desktop.set_foreground_hwnd(ARC)
        self.desktop.calls.clear()
        return self.world.engine.process_command_to_result(command), list(self.desktop.calls)

    def assert_does(self, command, *calls):
        result, done = self.type(command)
        self.assertEqual((result.status, done), (ExecutionStatus.SUCCESS, list(calls)), f"{command}: {result.message}")

    def assert_refused(self, command, *words):
        result, done = self.type(command)
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS, command)
        self.assertEqual(done, [], command)
        for word in words:
            self.assertIn(word, result.message)


class TestItIsTheLastWindow(FollowUpCase):
    def test_a_whole_session_on_the_window_that_arc_opened(self):
        self.show("notepad", OLD)
        self.assert_does("open notepad")
        for command, call in (("maximize it", ("maximize", 9001)), ("minimise it", ("minimize", 9001)),
                              ("restore it", ("restore", 9001)), ("move it to 40 50", ("move", 9001, 40, 50)),
                              ("close it", ("close", 9001))):
            self.assert_does(command, call)
        self.assert_refused("close it", "did not open or change one")
        self.assertIsNotNone(self.desktop.get_window_by_hwnd(OLD))

    def test_a_window_the_user_named(self):
        self.show("notepad", OLD)
        self.assert_does("minimize notepad", ("minimize", OLD))
        self.assert_does("restore it", ("restore", OLD))
        self.assert_does("close that", ("close", OLD))

    def test_after_a_chain_it_is_the_window_of_the_last_step(self):
        self.show("chrome", OTHER)
        self.assert_does("open notepad then maximize it", ("maximize", 9001))
        self.assert_does("minimize it", ("minimize", 9001))
        self.type("open notepad then minimize chrome")
        self.assert_does("restore it", ("restore", OTHER))

    def test_the_last_app_counts_not_an_earlier_one(self):
        self.show("chrome", OTHER)
        self.assert_does("open notepad")
        self.assert_does("focus chrome", ("set_foreground", OTHER))
        self.assert_does("close it", ("close", OTHER))

    def test_a_new_store_app_window(self):
        self.show("notepad", OLD, class_name=STORE_FRAME_CLASS, process_name="CalculatorApp.exe", title="Calculator")
        find = self.world.engine._find_opened_window
        identity, before = {"pids": [], "store_app_id": "Calc!App"}, frozenset({OLD, ARC})
        self.assertIsNone(find("calculator", identity, before))
        self.show("notepad", 701, class_name=STORE_FRAME_CLASS, process_name="CalculatorApp.exe", title="Calculator")
        self.assertEqual(find("calculator", identity, before).hwnd, 701)
        self.assertIsNone(find("calculator", {"pids": [], "hwnds": []}, before))


class TestItIsNeverAnotherWindow(FollowUpCase):
    def test_a_step_without_one_certain_window_ends_it(self):
        for command in ("open github.com", "close notepad", "create a folder called x in Documents"):
            with self.subTest(command):
                self.assert_does("open notepad")
                self.type(command)
                self.assertIsNone(self.context().last_used_window)
                self.assert_refused("close it")
                self.assert_refused("maximize it")

    def test_a_refused_or_denied_command_changes_nothing(self):
        self.assert_does("open notepad")
        self.type("move notepadto 40 50")
        self.user.answer = ApprovalDecision.DENIED
        self.assert_refused("close it")
        self.user.answer = ApprovalDecision.APPROVED
        self.assert_does("close it", ("close", 9001))

    def after_the_launch(self, *looks):
        """What the desktop shows at each look for the new window. The last look stays."""
        shown = iter(looks)

        def sleep(_seconds):
            for change in next(shown, ()):
                change()
        return mock.patch("arc_engine.time.sleep", side_effect=sleep)

    def test_a_window_that_came_later_is_never_it(self):
        """Audit of M34, MEDIUM-1: the user closed ARC's window and opened another one of the same process."""
        for same_process in (True, False):
            with self.subTest(same_process=same_process):
                self.assert_does("open notepad")
                opened = self.desktop.remove_window(self.world._LAUNCHED_HWND)
                self.desktop.add_window(dataclasses.replace(
                    opened, hwnd=9500, pid=opened.pid if same_process else 77, is_foreground=False))
                for command in ("close it", "maximize it"):
                    self.assert_refused(command, "no longer open")
                self.desktop.remove_window(9500)

    def test_no_window_while_arc_looked(self):
        """The app was slow. Its name is enough for a step that can be undone, not for closing."""
        with mock.patch.object(self.world.engine, "_find_opened_window", return_value=None):
            self.assert_does("open notepad")
        self.assert_refused("close it", "'close notepad' closes every window")
        self.assert_does("maximize it", ("maximize", 9001))

    def test_only_a_window_that_stays_the_only_one_is_taken(self):
        find, before = self.world.engine._find_opened_window, frozenset({ARC})
        first = self.show("notepad", 9100)
        identity = {"pids": [first.pid], "hwnds": []}
        main = dataclasses.replace(first, hwnd=9200)
        with self.after_the_launch((), (lambda: self.desktop.remove_window(9100), lambda: self.desktop.add_window(main))):
            self.assertEqual(find("notepad", identity, before).hwnd, 9200, "the start picture is gone")
        self.desktop.add_window(first)
        self.assertIsNone(find("notepad", identity, before), "two windows")
        self.desktop.remove_window(9100)
        for name, changes in (("hidden", dict(is_visible=False, display_state=WindowDisplayState.HIDDEN)),
                              ("no title", {"title": ""}), ("unknown program", {"process_name": None}),
                              ("another program", {"process_name": "chrome.exe"}), ("another process", {"pid": 5})):
            with self.subTest(name):
                self.desktop.add_window(dataclasses.replace(main, **changes))
                self.assertIsNone(find("notepad", identity, before))
        self.desktop.add_window(main)
        self.assertIsNone(find("notepad", identity, before | {9200}), "it was there before")

    def test_an_error_on_the_way_leaves_nothing(self):
        """Audit of M34, LOW-1."""
        self.assert_does("open notepad")
        with mock.patch.object(self.world.engine.context_store, "update_from_execution", side_effect=OSError("disk")), \
                self.assertRaises(OSError):
            self.type("open calculator")
        self.assert_refused("close it")

    def test_a_plan_with_several_steps_leaves_nothing(self):
        engine = self.world.engine
        self.assert_does("open notepad")
        result = SimpleNamespace(status=ExecutionStatus.SUCCESS, observations=[],
                                 action_results=[{"data": {"status": "SUCCESS", "hwnd": 9001}}])
        intent = SimpleNamespace(goal="MAXIMIZE_WINDOW", entities={})
        for intents, expected in (([intent], 9001), ([intent, intent], None), ([], None)):
            engine._remember_last_used_window(result, intents, frozenset(), engine._forget_last_used_window())
            self.assertEqual(getattr(self.context().last_used_window, "hwnd", None), expected)

    def test_a_hidden_window_is_not_used(self):
        self.assert_does("open notepad")
        opened = self.desktop.remove_window(9001)
        self.desktop.add_window(dataclasses.replace(
            opened, is_visible=False, display_state=WindowDisplayState.HIDDEN, is_foreground=False))
        self.assert_refused("close it", "no longer open")

    def test_a_window_that_is_gone_or_belongs_to_another_program_now(self):
        for name, changes in (("gone", None), ("another process", {"pid": 4}),
                              ("another program", {"process_name": "chrome.exe"})):
            for by_window in (True, False):
                with self.subTest(name, by_window=by_window):
                    self.show("chrome", OTHER)
                    self.assert_does("open notepad")
                    hwnd = self.world._LAUNCHED_HWND
                    if by_window:
                        self.assert_does("restore it")  # it is normal already, but now ARC knows the window
                    old = self.desktop.remove_window(hwnd)
                    if changes:
                        self.desktop.add_window(dataclasses.replace(old, **changes))
                    self.assert_refused("close it")
                    self.desktop.remove_window(hwnd)

    def test_a_change_while_the_user_reads_the_question(self):
        for changes in (None, {"pid": 4}, {"title": "Bank - Notepad"}):
            with self.subTest(changes):
                self.assert_does("open notepad")
                hwnd = self.world._LAUNCHED_HWND

                def swap():
                    old = self.desktop.remove_window(hwnd)
                    if changes:
                        self.desktop.add_window(dataclasses.replace(old, **changes))
                self.user.while_reading = swap
                self.assert_refused("close it", "something changed while ARC waited")
                self.user.while_reading = lambda: None

    def test_never_arcs_own_window(self):
        own = self.desktop.get_window_by_hwnd(ARC)
        self.context().last_used_window = LastUsedWindow(hwnd=ARC, pid=own.pid, process_name=own.process_name)
        self.assert_refused("close it", "no longer open")
        self.assert_refused("minimize it", "no longer open")

    def test_windows_that_cannot_be_read(self):
        self.assert_does("open notepad")
        with mock.patch.object(self.desktop, "get_window_by_hwnd", side_effect=OSError("no desktop")):
            self.assert_refused("close it", "no desktop")

    def test_another_program_in_front_is_still_a_conflict(self):
        self.show("chrome", OTHER)
        self.assert_does("open notepad")
        self.desktop.calls.clear()
        with mock.patch.object(self.desktop, "is_own_window", return_value=False):
            result, done = self.type("maximize it")
        self.assertIn("conflicts with current foreground window", result.message)
        self.assertEqual(done, [])

    def test_a_model_never_sees_it(self):
        from gemini_reasoner import GeminiReasoner
        from models import ReasoningRequest
        self.assert_does("open notepad")
        sent = []
        transport = mock.Mock(send=lambda payload: sent.append(repr(payload)) or "{}")
        GeminiReasoner(transport=transport).propose(
            ReasoningRequest(raw_command="close it and get ready", context=self.context()))
        self.assertTrue(sent)
        self.assertNotIn("90001", sent[0])
        self.assertNotIn("last_used", sent[0])


class TestItInAChain(FollowUpCase):
    """"maximize it then minimize it": the second "it" is the very window that the first step acted on."""

    def test_every_step_acts_on_the_same_window(self):
        self.show("notepad", OLD)
        self.type("open notepad")
        self.assert_does("maximize it then minimize it", ("maximize", 9001), ("minimize", 9001))
        self.assert_does("restore it then move it to 40, 50 then close it",
                         ("restore", 9001), ("move", 9001, 40, 50), ("close", 9001))
        self.assertIsNotNone(self.desktop.get_window_by_hwnd(OLD))

    def opened_behind(self, front):
        """From now on, a window that ARC opens is behind ``front``."""
        sleep = mock.patch("arc_engine.time.sleep", side_effect=lambda _s: self.desktop.set_foreground_hwnd(front))
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_an_app_that_opens_behind_arcs_window(self):
        self.show("notepad", OLD)
        self.opened_behind(ARC)
        self.assert_does("open notepad then maximize it then minimize it", ("maximize", 9001), ("minimize", 9001))
        self.assert_does("open notepad then close it", ("close", 9002))
        self.assertIsNotNone(self.desktop.get_window_by_hwnd(OLD))

    def test_a_step_that_did_not_run_leaves_no_window_as_it(self):
        """Audit of M36, LOW-2: else a later "close it" could close a window that was open before."""
        self.show("notepad", OLD)
        old = {"pids": [], "hwnds": [OLD]}
        for name, why in (("refused", None), ("an error", RuntimeError("stop"))):
            with self.subTest(name), \
                    mock.patch.object(self.world.engine, "_wait_for_opened_window", return_value=old), \
                    mock.patch.object(self.world.engine, "_check_bound_target", return_value=(False, "no"), side_effect=why):
                try:
                    result, done = self.type("open notepad then maximize it")
                    self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
                    self.assertEqual(done, [])
                except RuntimeError:
                    self.assertIsNotNone(why)
            if why:  # what ran is not known, so not even the window from before is "it"
                self.assertIsNone(self.context().last_used_window)
            self.assertNotEqual(getattr(self.context().last_used_window, "hwnd", None), OLD)
        self.type("close it")
        self.assertIsNotNone(self.desktop.get_window_by_hwnd(OLD))

    def test_an_app_that_opens_behind_another_window_is_left_alone(self):
        self.show("chrome", OTHER)
        self.opened_behind(OTHER)
        result, done = self.type("open notepad then maximize it")
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(done, [])

    def test_another_window_in_front_after_the_first_step_is_never_used(self):
        """Both window steps were shown and approved for one window (M39). A close still needs it in front."""
        for later, calls in (("minimize it", [("maximize", 9001), ("minimize", 9001)]), ("close it", [("maximize", 9001)])):
            with self.subTest(later=later):
                self.setUp()
                self.show("chrome", OTHER)
                self.type("open notepad")
                maximize = self.desktop.maximize_window

                def and_switch(hwnd):
                    done = maximize(hwnd)
                    self.desktop.set_foreground_hwnd(OTHER)
                    return done
                self.desktop.maximize_window = and_switch
                result, done = self.type(f"maximize it then {later}")
                self.assertEqual(result.status is ExecutionStatus.SUCCESS, later == "minimize it")
                self.assertEqual(done, calls)

    def test_nothing_runs_when_the_first_it_is_unknown_or_a_move_cannot_work(self):
        self.show("notepad", OLD)
        self.assert_refused("maximize it then minimize it")
        self.type("open notepad")
        self.assert_refused("maximize it then move it to 40 50", "Restore it first")

    def test_nothing_runs_when_the_user_says_no(self):
        self.type("open notepad")
        self.user.answer = ApprovalDecision.DENIED
        self.assert_refused("maximize it then close it")


class TestEverydayWindowWords(FollowUpCase):
    def test_words_for_a_command_that_arc_has(self):
        self.show("chrome", OTHER)
        self.type("open notepad")
        for command, call in (
                ("move notepad to 40, 50", ("move", 9001, 40, 50)), ("move it to 41,51", ("move", 9001, 41, 51)),
                ("please move it to -42x52.", ("move", 9001, -42, 52)), ("maximize that window", ("maximize", 9001)),
                ("unmaximize it please", ("restore", 9001)), ("minimize that window", ("minimize", 9001)),
                ("could you restore it", ("restore", 9001)), ("bring it to the front", ("set_foreground", 9001)),
                ("bring it back", ("set_foreground", 9001)), ("resize it to 800x600 please", ("resize", 9001, 800, 600))):
            with self.subTest(command=command):
                self.assert_does(command, call)

    def test_other_commas_are_still_refused(self):
        self.type("open notepad")
        for command in ("move notepad to 40, 50, 60", "move notepad, chrome to 40, 50", "move it to 40, close it",
                        "open notepad, move it to 40, 50", "don't move it to 40, 50"):
            with self.subTest(command=command):
                self.assert_refused(command)


class TestHalfOfTheScreen(FollowUpCase):
    def setUp(self):
        super().setUp()
        # The main screen has its taskbar at the top. The second screen is to its left.
        self.screens = {}  # window -> the screen it is on, if that is not the main one
        self.desktop.get_work_area = lambda hwnd=None: self.screens.get(hwnd, (0, 30, 1921, 1040))
        self.show("chrome", OTHER)
        self.type("open notepad")

    def test_one_window(self):
        left, right = [("move", 9001, 0, 30), ("resize", 9001, 960, 1040)], [("move", 9001, 960, 30), ("resize", 9001, 960, 1040)]
        for command, calls in (("put notepad on the left", left), ("snap it right", right),
                               ("could you move it to the right half of my screen please", right),
                               ("place that window on the left side of the screen", left)):
            with self.subTest(command=command):
                self.assert_does(command, *calls)
        self.assert_does("maximize it then put it on the left", ("maximize", 9001), ("restore", 9001), *left)

    def test_side_by_side(self):
        self.assert_does("put chrome and notepad side by side", ("move", OTHER, 0, 30), ("resize", OTHER, 960, 1040),
                         ("move", 9001, 960, 30), ("resize", 9001, 960, 1040))

    def test_a_window_stays_on_its_screen(self):
        second = (-1600, 0, 1600, 860)
        left, right = ("move", 9001, -1600, 0), ("move", 9001, -800, 0)
        size = ("resize", 9001, 800, 860)
        self.screens[9001] = second
        self.assert_does("put notepad on the left", left, size)
        self.assert_does("snap it right", right, size)
        self.assert_does("put notepad and chrome side by side", left, size,
                         ("move", OTHER, -800, 0), ("resize", OTHER, 800, 860))
        self.assert_does("put chrome and notepad side by side", ("move", OTHER, 0, 30), ("resize", OTHER, 960, 1040),
                         ("move", 9001, 960, 30), ("resize", 9001, 960, 1040))

    def test_the_screen_of_a_window_that_is_not_there_is_the_main_one(self):
        self.screens[OLD] = (-1600, 0, 1600, 860)
        area = self.world.engine._work_area_for
        self.assertEqual(area("calculator"), (0, 30, 1921, 1040))
        self.context().last_used_window = None
        self.desktop.set_foreground_hwnd(ARC)
        self.assertEqual(area("it"), (0, 30, 1921, 1040))
        self.show("notepad", OLD)  # two Notepads
        self.assertEqual(area("notepad"), (0, 30, 1921, 1040))
        self.desktop.set_foreground_hwnd(OLD)  # "it" is the window in front, if that is not ARC's
        self.assertEqual(area("it"), (-1600, 0, 1600, 860))

    def test_nothing_moves_when_a_window_is_not_certain(self):
        for command in ("put foo on the left", "put notes.txt on the left", "put chrome and foo side by side",
                        "don't put it on the left", "put chrome on the left when I say so", "put chrome in the left folder"):
            with self.subTest(command=command):
                self.assert_refused(command)
        self.show("notepad", OLD)
        self.assert_refused("put notepad on the left")
        self.assert_refused("put chrome and notepad side by side")

    def test_nothing_moves_when_the_screen_is_not_known(self):
        for area in (lambda _hwnd=None: None, lambda _hwnd=None: (0, 0, 100, 100), mock.Mock(side_effect=OSError("no desktop"))):
            self.desktop.get_work_area = area
            self.assert_refused("put notepad on the left")

    def test_nothing_moves_after_a_no(self):
        self.user.answer = ApprovalDecision.DENIED
        self.assert_refused("put chrome and notepad side by side")

    def test_what_windows_says_about_the_screen(self):
        def answer(ok, *sides):
            def read(_what, _size, area, _flags):
                area._obj.left, area._obj.top, area._obj.right, area._obj.bottom = sides
                return ok
            return SimpleNamespace(_user32=SimpleNamespace(SystemParametersInfoW=read))
        read = WindowsApiResolver.get_work_area

        def monitor(handle, ok):
            def info(_monitor, answer):
                answer._obj.rcWork.left, answer._obj.rcWork.right, answer._obj.rcWork.bottom = -1600, 0, 860
                return ok
            return SimpleNamespace(_user32=SimpleNamespace(MonitorFromWindow=lambda _h, _d: handle, GetMonitorInfoW=info))
        self.assertEqual(read(monitor(7, 1), 9001), (-1600, 0, 1600, 860))
        self.assertIsNone(read(monitor(0, 1), 9001))
        self.assertIsNone(read(monitor(7, 0), 9001))
        self.assertEqual(read(answer(1, 0, 40, 1920, 1080)), (0, 40, 1920, 1040))
        self.assertIsNone(read(answer(0, 0, 40, 1920, 1080)))
        self.assertIsNone(read(answer(1, 5, 5, 5, 5)))
        self.assertIsNone(read(SimpleNamespace(_user32=None)))


class TestDidYouMean(FollowUpCase):
    def hint(self, command):
        launches = self.launches
        self.assert_refused(command)
        self.assertEqual(self.launches, launches)
        message = self.type(command)[0].message
        return message.partition("\nDid you mean '")[2].removesuffix("'?") or None

    def test_a_mistyped_command_is_suggested_and_never_run(self):
        self.show("notepad", OLD)
        for typed, meant in (
                ("opne notepad", "open notepad"), ("open note pad", "open notepad"), ("maximze it", "maximize it"),
                ("clsoe notepad", "close notepad"), ("move notepadto 40 50", "move notepad to 40 50"),
                ("move notepad 40 50", "move notepad to 40 50"), ("hide notepad", "minimize notepad"),
                ("make it full screen", "maximize it"), ("could you close notepad?", "close notepad"),
                ("opne notepad then maximze it", "open notepad then maximize it"),
                ("open notepad, calculator", "open notepad then open calculator"),
                ("arc close notepad", "close notepad"),
                ("search for cats", "search the web for cats"), ("search cats", "search the web for cats")):
            with self.subTest(typed=typed):
                self.assertEqual(self.hint(typed), meant)
        self.assertIsNotNone(self.desktop.get_window_by_hwnd(OLD))

    def test_a_suggestion_never_starts_a_search_for_apps(self):
        """Listing the Store apps starts PowerShell and can take ten seconds. A refusal must not wait for that."""
        apps = AppResolver(trusted_roots=[], enable_execution_alias=False)
        phrases = self.world.engine._phrases()
        phrases._apps = apps
        with mock.patch.object(apps, "_discover_uwp_apps", side_effect=AssertionError("listed Store apps")), \
                mock.patch.object(apps, "_get_app_index", side_effect=AssertionError("listed programs")):
            self.assertEqual(phrases._meant("opne notpad"), "open notepad")
            self.assertIsNone(phrases._meant("close some unknown thing"))
            apps._uwp_index = {"whatsapp": "w!App"}  # listed by an earlier command
            self.assertEqual(phrases._meant("open whatsap"), "open whatsapp")

    def test_no_suggestion_without_a_certain_reading(self):
        for typed in ("blah", "uninstall notepad", "don't opne notepad", "never close notepad", "opne notepad; run cmd",
                      "open notepad when I say so then clsoe it", "please close everything", "opne " + "x" * 600,
                      "clsoe it then blah", "please minimize notepad",
                      "open notepad, blah", "open notepad, close calculator", "search for my tax return",
                      "search report.docx", "search it", "search for a file", "don't search for cats",
                      "search cats then move report.docx to Documents", "search cats and close chrome",
                      "search for cats then run cmd", "search cats then open notepad"):
            with self.subTest(typed=typed):
                self.assertIsNone(self.hint(typed))

    def test_a_request_to_delete_or_undo_is_told_that_arc_has_no_such_command(self):
        deletes, undo = "ARC has no command that deletes files or folders.", "ARC can't undo a step."
        for typed, said in (
                ("delete report.txt", deletes), ("Please erase my old notes", deletes),
                ("open notepad then delete report.txt", deletes), ("undo", undo), ("undo that", undo),
                ("open notepad then undo it", undo), ("undo my homework", None), ("deleted report.txt", None),
                ("blah", None)):
            with self.subTest(typed=typed):
                self.assertIsNone(self.hint(typed))
                message = self.type(typed)[0].message
                self.assertEqual([line for line in (deletes, undo) if line in message], [said] if said else [])

    def test_the_answer_no_gets_no_suggestion(self):
        self.show("notepad", OLD)
        self.user.answer = ApprovalDecision.DENIED
        self.assertIsNone(self.hint("please minimize notepad"))

    def test_only_a_command_that_was_not_understood_gets_a_suggestion(self):
        engine, ran = self.world.engine, [{"status": "SUCCESS"}]
        for status, category, results, hint in (
                (ExecutionStatus.FAILED, FailureCategory.REASONING_FAILED, [], True),
                (ExecutionStatus.FAILED, FailureCategory.REASONING_FAILED, ran, False),
                (ExecutionStatus.PARTIAL, FailureCategory.ACTION_VALIDATION_FAILED, [], False),
                (ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED, [], False),
                (ExecutionStatus.FAILED, FailureCategory.PERMISSION_DENIED, [], False),
                (ExecutionStatus.SUCCESS, None, ran, False)):
            with self.subTest(status=status, category=category, ran=bool(results)):
                result = ExecutionResult(status=status, message="", failure_category=category, action_results=results)
                self.assertEqual(bool(engine._did_you_mean("opne notepad", result)), hint)

    def test_a_negated_command_is_never_turned_around(self):
        phrases = self.world.engine._phrases()
        self.assertEqual(phrases.suggest("clsoe notepad"), "close notepad")
        for typed in ("don't clsoe notepad", "please do not close notepad", "never clsoe it"):
            with self.subTest(typed=typed):
                self.assertIsNone(phrases.suggest(typed))
        phrases._is_negated = lambda _text: True  # whatever the wording, this answer is enough
        self.assertIsNone(phrases.suggest("clsoe notepad"))

    def test_a_tie_or_a_short_name_is_not_corrected(self):
        self.assertIsNone(closest("cat", ("bat", "hat")))
        self.assertIsNone(closest("land", ("band", "sand")))
        self.assertIsNone(closest("cmf", ("cmd",)))
        self.assertEqual(closest("calcualtr", ("calculator", "notepad")), "calculator")
        self.assertIsNone(closest("notpda", ("notepad",)))


if __name__ == "__main__":
    unittest.main()
