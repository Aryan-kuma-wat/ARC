"""
Replies to ARC's own questions (M39): the number of one window, and "y" to "Did you mean ...?". They run through the real
Session, so every step gets the usual checks, plan and question.
"""

import dataclasses
import os
import sys
import unittest
from unittest import mock

for folder in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import arc
from file_access import ApprovedFolders
from models import LastUsedWindow, WindowDisplayState
from permission import ApprovalDecision
from saved_sites import SavedSites
from test_follow_up_commands import ARC, OLD, OTHER, FollowUpCase
from window_resolver import STORE_FRAME_CLASS, is_app_popup, shows_app

SECOND, POPUP = 710, 720
MINIMIZED, MAXIMIZED = WindowDisplayState.MINIMIZED, WindowDisplayState.MAXIMIZED


class SessionCase(FollowUpCase):
    def setUp(self):
        super().setUp()
        folder = os.path.dirname(os.path.dirname(self.world.engine.approved_folders.folders[0]))
        for module in ("file_access", "saved_sites", "window_setting", "execution_memory"):
            patch = mock.patch(f"{module}.settings_dir", lambda: folder)
            patch.start()
            self.addCleanup(patch.stop)
        self.asked = []
        answer = self.user.decide

        def decide(request):
            self.asked.append(request)
            return answer(request)
        self.user.decide = decide

        def build(_live, memory, *_settings):
            self.world.engine.execution_engine._plan_approver = memory
            return self.world.engine
        with mock.patch("arc.build_engine", build), mock.patch.object(ApprovedFolders, "load", return_value=mock.Mock()), \
                mock.patch.object(SavedSites, "load", return_value=mock.Mock()):
            self.session = arc.Session(self.user)
        self.session.window_setting = mock.Mock(on=True)
        self.session.folders, self.session.saved_sites = mock.Mock(), mock.Mock()

    def say(self, line):
        """Returns ARC's reply, what was done to windows, and the plans the user was asked about."""
        self.desktop.set_foreground_hwnd(ARC)
        self.desktop.calls.clear()
        self.asked.clear()
        return self.session.answer(line), list(self.desktop.calls), list(self.asked)

    def assert_nothing(self, line, *words):
        reply, done, asked = self.say(line)
        self.assertEqual((done, asked, self.launches), ([], [], 0), f"{line}: {reply}")
        for word in words:
            self.assertIn(word, reply)
        return reply


class TestSmallThingsFromRealUse(SessionCase):
    def test_a_mistyped_word_of_arcs_own_is_named_and_runs_nothing(self):
        for word, meant in (("versiom", "version"), ("hlep", "help"), ("histroy", "history")):
            self.assert_nothing(word, f"ARC has a command '{meant}'.")
        for line in ("versiom 2", "zzqq", "delete report.txt"):
            self.assertNotIn("ARC has a command '", self.assert_nothing(line))

    def test_undo_gets_one_plain_answer(self):
        for line in ("undo", "Undo that!"):
            self.assertEqual(self.assert_nothing(line), "ARC can't undo a step. Nothing was changed.")


class TestChooseAWindow(SessionCase):
    def setUp(self):
        super().setUp()
        self.show("notepad", OLD, title="Untitled - Notepad", x=5, y=6, width=700, height=500)
        self.show("notepad", SECOND, title="plan - Notepad", display_state=MINIMIZED)

    def test_the_number_picks_the_window_and_arc_still_asks(self):
        reply = self.assert_nothing("maximize notepad", '2 windows fit "notepad"', '1. "Untitled - Notepad", at 5, 6, 700 x 500',
                                    '2. "plan - Notepad", minimized', "Type 1 or 2", "Nothing was changed.")
        self.assertNotIn("HWND", reply)
        reply, done, asked = self.say("2")
        self.assertEqual(done, [("maximize", SECOND)], reply)
        self.assertEqual([r.command for r in asked], ["maximize notepad"])
        self.assertIn("plan - Notepad", str(asked[0].steps))
        self.assertFalse(asked[0].exact_open)

    def test_no_means_no(self):
        self.say("maximize notepad")
        self.user.answer = ApprovalDecision.DENIED
        reply, done, asked = self.say("1")
        self.assertEqual((done, len(asked)), ([], 1), reply)
        self.user.answer = ApprovalDecision.APPROVED
        self.assert_nothing("1")
        self.say("maximize notepad")
        self.assertEqual(self.assert_nothing("no"), "OK. Nothing was changed.")
        self.assert_nothing("1")

    def test_only_an_exact_reply_on_the_next_line_counts(self):
        for between in ("help", "trace", "0", "3", "12", "1 2", "-1", "\u0661", "\uff11", "yes", "hello"):
            with self.subTest(between=between):
                self.say("maximize notepad")
                self.assert_nothing(between)
                self.assert_nothing("1")

    def test_one_command_from_the_command_line_offers_nothing(self):
        self.desktop.set_foreground_hwnd(ARC)
        report, _traces = self.session.run("maximize notepad")
        self.assertIn("Ambiguous target", report)
        self.assert_nothing("1")

    def test_a_window_that_is_gone_or_was_replaced_is_not_used(self):
        for change in (lambda: self.desktop.remove_window(OLD),
                       lambda: self.show("chrome", OLD),
                       lambda: self.show("notepad", OLD, process_name="other.exe")):
            self.desktop.remove_window(SECOND)
            self.show("notepad", OLD)
            self.show("notepad", SECOND)
            self.say("maximize notepad")
            change()
            self.assert_nothing("1", "no longer open")

    def test_a_window_replaced_while_the_user_reads_the_plan(self):
        self.say("maximize notepad")

        def replace():
            self.desktop.add_window(dataclasses.replace(self.desktop.get_window_by_hwnd(OLD), pid=4242))
        self.user.while_reading = replace
        reply, done, _asked = self.say("1")
        self.assertEqual(done, [], reply)

<<<<<<< HEAD
=======
    def test_a_window_replaced_while_the_user_reads_stops_a_chain_before_its_first_step(self):
        """The first step is about another app, so nothing else would notice before Chrome is minimized."""
        self.show("chrome", OTHER)
        self.say("minimize chrome then maximize notepad")

        def replace():
            self.desktop.add_window(dataclasses.replace(self.desktop.get_window_by_hwnd(SECOND), pid=4242))
        self.user.while_reading = replace
        reply, done, asked = self.say("2")
        self.assertEqual((done, len(asked)), ([], 1), reply)

>>>>>>> origin/main
    def test_a_close_is_never_offered_by_number(self):
        for command in ("close window notepad", "focus chrome then close window notepad", "close notepad's window"):
            with self.subTest(command=command):
                self.assertNotIn("Type 1", self.say(command)[0])
                self.assert_nothing("1")

    def test_a_close_in_the_same_command_keeps_its_own_meaning(self):
        self.say("restore notepad then close it")
        reply, done, asked = self.say("2")
        self.assertEqual((done, len(asked)), ([("restore", SECOND), ("close", SECOND)], 1), reply)

    def test_half_of_the_screen_for_each_of_two_apps(self):
        self.show("chrome", OTHER, title="One", display_state=MINIMIZED)
        self.show("chrome", OTHER + 1, title="Two")
        areas = {None: (0, 0, 1600, 800), SECOND: (2000, 0, 1000, 600)}
        self.desktop.get_work_area = lambda hwnd=None: areas.get(hwnd)
        self.assert_nothing("put notepad and chrome side by side", '2 windows fit "notepad"')
        self.assert_nothing("2", '2 windows fit "chrome"', '1. "One"')
        reply, done, asked = self.say("1")
        self.assertEqual(done, [("restore", SECOND), ("move", SECOND, 2000, 0), ("resize", SECOND, 500, 600),
                                ("restore", OTHER), ("move", OTHER, 2500, 0), ("resize", OTHER, 500, 600)], reply)
        self.assertEqual([r.command for r in asked], [
            "restore notepad, then move notepad to 2000 0, then resize notepad to 500x600, then restore chrome, "
            "then move chrome to 2500 0, then resize chrome to 500x600"])

    def test_titles_cannot_add_lines_and_ten_windows_are_not_listed(self):
        self.show("notepad", OLD, title="a\n  2. fake\x1b[2J")
        reply = self.assert_nothing("maximize notepad")
        self.assertEqual(len(reply.splitlines()), 5, reply)
        self.assertNotIn("\x1b", reply)
        for hwnd in range(900, 910):
            self.show("notepad", hwnd)
        self.assert_nothing("maximize notepad", "Ambiguous target")
        self.assert_nothing("1")

    def test_hidden_windows_are_never_a_choice(self):
        """WhatsApp has eight hidden helper windows before its own one appears (seen on windows-latest)."""
        for hwnd in (SECOND + 1, SECOND + 2):
            self.show("notepad", hwnd, title="Default IME", is_visible=False)
        self.assertNotIn("Default IME", self.assert_nothing("maximize notepad", "2 windows fit"))
        for hwnd in (OLD, SECOND):
            self.desktop.remove_window(hwnd)
        self.assertNotIn("Default IME", self.assert_nothing("maximize notepad", "'notepad' has no window on the screen."))
        self.assert_nothing("1")

    def test_a_refusal_for_another_reason_offers_nothing(self):
        for command in ("do not maximize notepad", "maximize notepad then blah blah", "maximize notepad then close tab"):
            with self.subTest(command=command):
                self.assertNotIn("Type 1", self.assert_nothing(command))
                self.assert_nothing("1")

    def test_the_history_keeps_what_the_user_typed(self):
        self.say("maximize notepad")
        with mock.patch("arc.remember", return_value="") as remember:
            self.say("2")
        self.assertEqual(remember.call_args.args[1], "maximize notepad")


class TestYes(SessionCase):
    def test_y_runs_the_suggestion_after_the_usual_question(self):
        self.show("notepad", OLD)
        for yes in ("y", "Y", "yes"):
            self.assert_nothing("maximze notepad", "Did you mean 'maximize notepad'?", "Type y for yes")
            reply, done, asked = self.say(yes)
            self.show("notepad", OLD)
            self.assertEqual((done, len(asked)), ([("maximize", OLD)], 1), reply)

    def test_even_an_exact_open_is_asked_because_it_was_not_typed(self):
        self.say("opne notepad")
        _reply, _done, asked = self.say("y")
        self.assertEqual([r.exact_open for r in asked], [False])
        self.assertEqual(self.launches, 1)

    def test_a_close_needs_both_answers(self):
        self.show("notepad", OLD)
        self.assert_nothing("clsoe notepad", "Did you mean 'close notepad'?")
        self.user.answer = ApprovalDecision.DENIED
        reply, done, asked = self.say("y")
        self.assertEqual((done, len(asked)), ([], 1), reply)

    def test_y_means_nothing_at_any_other_time(self):
        self.show("notepad", OLD)
        self.assert_nothing("y")
        self.say("maximze notepad")
        self.assert_nothing("help")
        self.assert_nothing("y")
        self.say("maximze notepad")
        for reply in ("yy", "gy", "yes please", "1", "\u0443"):
            self.assert_nothing(reply)
        self.assert_nothing("y")

    def test_a_suggestion_can_lead_to_a_choice(self):
        self.show("notepad", OLD)
        self.show("notepad", SECOND)
        self.say("maximze notepad")
        self.assert_nothing("y", "Type 1 or 2")
        self.assertEqual(self.say("2")[1], [("maximize", SECOND)])


class TestOneQuestionAboutIt(SessionCase):
    def setUp(self):
        super().setUp()
        self.show("notepad", OLD, title="Notes 40", display_state=MINIMIZED)
        self.show("notepad", SECOND)
        self.say("open calculator")
        self.context().last_used_window = arc_last_used(self.desktop.get_window_by_hwnd(OLD))

    def test_steps_about_it_are_one_plan(self):
        reply, done, asked = self.say("maximize it then minimize it")
        self.assertEqual(done, [("maximize", OLD), ("minimize", OLD)], reply)
        self.assertEqual([r.command for r in asked], ["maximize it, then minimize it"])
        self.assertEqual(str(asked[0].steps).count("Notes 40"), 2)
        self.assertNotIn(str(OLD), reply)
        self.assertEqual(self.say("restore it")[1], [("restore", OLD)])

    def test_a_close_is_still_about_that_one_window(self):
        reply, done, asked = self.say("restore it then close it")
        self.assertEqual((done, len(asked)), ([("restore", OLD), ("close", OLD)], 1), reply)
        self.assertIsNotNone(self.desktop.get_window_by_hwnd(SECOND))

    def test_denied_or_gone_changes_nothing(self):
        self.user.answer = ApprovalDecision.DENIED
        self.assertEqual(self.say("maximize it then minimize it")[1], [])
        self.user.answer = ApprovalDecision.APPROVED
        self.desktop.remove_window(OLD)
        reply, done, _asked = self.say("maximize it then minimize it")
        self.assertEqual(done, [], reply)

    def test_with_another_window_in_front_nothing_is_known_before(self):
        engine = self.world.engine
        steps = [engine.intent_parser.parse(step) for step in ("maximize it", "minimize it", "close it")]
        self.desktop.set_foreground_hwnd(ARC)
        self.assertEqual(engine._window_known_before(steps[:2]).hwnd, OLD)
        self.assertIsNone(engine._window_known_before(steps))
        self.desktop.set_foreground_hwnd(SECOND)
        self.assertIsNone(engine._window_known_before(steps[:2]))

    def test_an_earlier_step_about_something_else_leaves_it_to_that_step(self):
        self.show("chrome", OTHER)
        self.assertEqual(self.say("minimize chrome then restore it")[1], [("minimize", OTHER), ("restore", OTHER)])

    def test_a_window_replaced_while_the_user_reads_stops_before_the_first_step(self):
        self.user.while_reading = lambda: self.show("chrome", OLD)
        reply, done, asked = self.say("maximize it then minimize it")
        self.assertEqual((done, len(asked)), ([], 1), reply)


def arc_last_used(window):
    return LastUsedWindow(hwnd=window.hwnd, pid=window.pid, process_name=window.process_name)


class TestPopups(SessionCase):
    """Calculator keeps its last tooltip as a "visible" window, so it looked like several Calculators."""

    def setUp(self):
        super().setUp()
        self.show("notepad", OTHER, title="Calculator", class_name=STORE_FRAME_CLASS, process_name="CalculatorApp.exe")
        for hwnd in (POPUP, POPUP + 1, POPUP + 2):
            self.popup(hwnd)

    def popup(self, hwnd, **changes):
        return self.show("notepad", hwnd, **{"title": "PopupHost", "class_name": "Xaml_WindowedPopupClass",
                                                "process_name": "CalculatorApp.exe", **changes})

    def test_a_tooltip_is_not_a_second_calculator(self):
        reply, done, _asked = self.say("maximize calculator")
        self.assertEqual(done, [("maximize", OTHER)], reply)

    def test_closing_the_app_asks_its_window_and_not_the_tooltip(self):
        windows = {w.hwnd: shows_app(w, w.process_name, "CalculatorApp.exe") for w in self.desktop.enumerate_windows()}
        self.assertEqual(windows, {ARC: False, OTHER: True, POPUP: False, POPUP + 1: False, POPUP + 2: False})

    def test_only_that_kind_of_window_is_left_out(self):
        for changes in ({"title": "Calculator"}, {"class_name": "Window"}):
            with self.subTest(changes):
                self.assertFalse(is_app_popup(self.popup(POPUP, **changes)))
                self.assert_nothing("maximize calculator", "2 windows fit")

    def test_a_tooltip_alone_is_never_acted_on(self):
        self.desktop.remove_window(OTHER)
        self.assertEqual(self.say("maximize calculator")[1], [])


if __name__ == "__main__":
    unittest.main()
