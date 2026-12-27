"""
M18: the desktop window. The approver and the worker are tested without a screen. The window itself is tested with
real Tk, which Windows CI always has; elsewhere those tests are skipped if Tk or a screen is missing.

Threats covered: a plan that runs without a deliberate yes (Enter, Escape, early or hidden clicks, a late answer to an
older question, closing the window), a plan that can't be shown in full, and a window that allows more than the terminal.
"""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import arc
import arc_window
from arc_window import ArcWindow, Question, WindowApprover, Worker
from file_access import ApprovedFolders
from permission import ApprovalDecision, PermissionRequest, PlanStep, UnshowablePlanError, render_request
from saved_sites import SavedSites
from window_setting import WindowSetting

YES, NO = ApprovalDecision.APPROVED, ApprovalDecision.DENIED


def plan(*titles, command="do it", exact_open=False, value="C:\\x"):
    return PermissionRequest(command, tuple(PlanStep(t, (("Path", value),)) for t in titles or ("Open file",)), exact_open)


def wait_for(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        time.sleep(0.005)


class FakeSession:
    """Asks about ``plans`` in turn for the command 'go', and records the answers."""

    def __init__(self, approver, plans=(), start=None):
        self.approver, self.plans, self.decisions, self.ran, self._start = approver, plans, [], [], start

    def start(self, say):
        if self._start:
            self._start(say)

    def answer(self, command):
        self.ran.append(command)
        if command == "break":
            raise ValueError("bad\u202evalue")
        for request in self.plans if command == "go" else ():
            self.decisions.append(self.approver.decide(request))
        return f"report of {command}"


class TestApprover(unittest.TestCase):

    def setUp(self):
        self.posted = []
        self.approver = WindowApprover(lambda kind, value: self.posted.append((kind, value)))

    def decide(self, request, act):
        result = []
        thread = threading.Thread(target=lambda: result.append(self.approver.decide(request)), daemon=True)
        thread.start()
        wait_for(lambda: self.posted)
        act(self.posted[-1][1])
        thread.join(5)
        return result[0]

    def test_only_true_is_a_yes(self):
        for answer, expected in ((True, YES), (False, NO), (None, NO), ("yes", NO), (1, NO)):
            with self.subTest(answer=answer):
                self.posted.clear()
                self.assertIs(self.decide(plan(), lambda q: q.answer(answer)), expected)

    def test_the_first_answer_counts(self):
        question = Question("x")
        self.assertFalse(question.answer(False))
        self.assertFalse(question.answer(True))
        self.assertFalse(question.wait())

    def test_it_shows_what_the_terminal_shows(self):
        request = plan("Move file", "Close window")
        self.decide(request, lambda q: q.answer(False))
        self.assertEqual(self.posted[0][1].text, render_request(request))

    def test_a_plan_that_cannot_be_shown_is_not_asked(self):
        for exact in (False, True):
            with self.assertRaises(UnshowablePlanError):
                self.approver.decide(plan(value="x" * 3000, exact_open=exact))
        self.assertEqual(self.posted, [])

    def test_only_one_exact_open_is_announced(self):
        self.assertIs(self.approver.decide(plan("Open app", exact_open=True)), YES)
        self.assertEqual(self.posted, [("say", 'Open app: "C:\\x"')])
        for request in (plan("Open app", "Open app", exact_open=True), plan("Open app", exact_open=1)):
            self.posted.clear()
            self.assertIs(self.decide(request, lambda q: q.answer(False)), NO)
            self.assertEqual(self.posted[0][0], "ask")

    def test_closing_answers_no_from_then_on(self):
        self.assertIs(self.decide(plan(), lambda _q: self.approver.close()), NO)
        self.posted.clear()
        self.assertIs(self.approver.decide(plan("Open app", exact_open=True)), NO)
        self.assertEqual(self.posted, [])


class TestWorker(unittest.TestCase):

    def run_worker(self, make_session, *commands):
        posted = []
        worker = Worker(make_session, lambda kind, value: posted.append((kind, value)))
        for command in commands:
            worker.send(command)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        return posted

    def test_an_error_does_not_end_the_session(self):
        posted = self.run_worker(FakeSession, "break", "next", None)
        said = [value for kind, value in posted if kind == "say"]
        self.assertEqual(said, ["Error: bad\\u202evalue", "report of next"])

    def test_exit_ends_it(self):
        for word in ("Exit", "close", "quit"):
            with self.subTest(word=word):
                posted = self.run_worker(FakeSession, word, "never")
                self.assertEqual(posted[-2:], [("ready", None), ("ended", None)], "the session must not get it")

    def test_a_failed_start_is_said(self):
        def broken(_approver):
            raise OSError("no settings")

        self.assertEqual(self.run_worker(broken), [("say", "ARC could not start: no settings"), ("ended", None)])


_tk = None


def new_window():
    """
    A window for one test. All of them share one Tk, because starting Tk reads dozens of files from Python's folder,
    and on the CI machines one of those reads fails now and then ("couldn't read file .../icons.tcl").
    """
    global _tk
    try:
        import tkinter
    except ImportError as exc:
        if os.name == "nt":
            raise
        raise unittest.SkipTest(f"no Tk here: {exc}")
    for attempts_left in (2, 1, 0) if _tk is None else ():
        try:
            _tk = tkinter.Tk()
            _tk.withdraw()
            break
        except tkinter.TclError as exc:
            if os.name != "nt":
                raise unittest.SkipTest(f"no screen here: {exc}")
            if not attempts_left or "couldn't read file" not in str(exc):
                raise
            time.sleep(1)
    return tkinter.Toplevel(_tk)


class WindowCase(unittest.TestCase):

    def open(self, *plans, make=None, start=None):
        self.root = new_window()
        self.addCleanup(self._destroy)
        sessions = self.sessions = []

        def make_session(approver):
            sessions.append(make(approver) if make else FakeSession(approver, plans, start))
            return sessions[-1]

        self.window = ArcWindow(self.root, make_session, "mode text")
        return self.window

    def _destroy(self):
        if self.alive():
            self.window._worker.approver.close()
            self.window._worker.send(None)
            self.window._destroy()

    def alive(self):
        try:
            return bool(self.root.winfo_exists())
        except Exception:
            return False

    def until(self, check, seconds=5.0):
        def pumped():
            if self.alive():
                self.root.update()
            return check()
        wait_for(pumped, seconds)

    def ready(self):
        self.until(lambda: not self.window._busy)

    def ask(self, command="go"):
        self.ready()
        self.window.send(command)
        self.until(lambda: self.window._question is not None)

    def yes_enabled(self):
        return self.window.yes.instate(["!disabled"])

    def talk(self):
        return self.window.talk.get("1.0", "end")


class TestWindow(WindowCase):

    def test_yes_runs_the_plan(self):
        self.open(plan())
        self.ask()
        self.assertEqual(self.window.plan.get("1.0", "end-1c"), render_request(plan()))
        self.until(self.yes_enabled)
        self.window.yes.invoke()
        self.ready()
        self.assertEqual(self.sessions[0].decisions, [YES])
        self.assertIn("You answered yes.", self.talk())
        self.assertIn("report of go", self.talk())

    def test_the_title_says_what_arc_is_doing(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.open(plan(), start=lambda say: release.wait(10))
        titles = [self.root.title()]
        release.set()
        self.ready()
        titles.append(self.root.title())
        self.ask()
        titles.append(self.root.title())
        self.window.no.invoke()
        titles.append(self.root.title())
        self.ready()
        titles.append(self.root.title())
        self.assertEqual(titles, ["ARC is working", "ARC", "ARC needs your answer", "ARC is working", "ARC"])

    def test_yes_does_nothing_at_first(self):
        self.open(plan())
        self.ask()
        self.window.yes.invoke()
        self.window.reply(True)
        self.assertIsNotNone(self.window._question)
        self.assertEqual(self.sessions[0].decisions, [])
        asked = self.window._asked_at
        self.until(self.yes_enabled)
        self.assertGreaterEqual(time.monotonic() - asked, arc_window.YES_DELAY)

    def test_keys_that_mean_no(self):
        for widget, key in (("no", "<Return>"), ("yes", "<Return>"), ("no", "<Escape>"), ("yes", "<Escape>")):
            with self.subTest(widget=widget, key=key):
                self.open(plan())
                self.ask()
                self.until(self.yes_enabled)
                target = getattr(self.window, widget)
                target.focus_force()
                self.root.update()
                target.event_generate(key)
                self.ready()
                self.assertEqual(self.sessions[0].decisions, [NO])
                self._destroy()

    def test_a_long_plan_must_be_scrolled_to_its_end(self):
        self.open(plan(*["Open file"] * 60))
        self.ask()
        self.until(lambda: time.monotonic() - self.window._asked_at > arc_window.YES_DELAY + 0.3)
        self.assertFalse(self.yes_enabled())
        self.assertIn("Scroll down", self.window.hint.cget("text"))
        self.window.plan.yview_moveto(1)
        self.until(self.yes_enabled)

    def test_each_question_starts_again(self):
        self.open(plan("First"), plan(*["Second"] * 60))
        self.ask()
        self.until(self.yes_enabled)
        first = self.window._question
        self.window.yes.invoke()
        self.until(lambda: self.window._question not in (None, first))
        self.assertFalse(self.yes_enabled())
        self.window.yes.invoke()
        first.answer(True)
        self.assertEqual(self.sessions[0].decisions, [YES])
        self.until(lambda: time.monotonic() - self.window._asked_at > arc_window.YES_DELAY + 0.3)
        self.assertFalse(self.yes_enabled())  # having seen the first plan says nothing about this one
        self.window.no.invoke()
        self.ready()
        self.assertEqual(self.sessions[0].decisions, [YES, NO])

    def test_one_command_at_a_time(self):
        self.open(plan())
        self.ask()
        self.window.send("another")
        self.window.no.invoke()
        self.ready()
        self.assertEqual(self.sessions[0].ran, ["go"])

    def test_closing_during_a_question_means_no(self):
        self.open(plan(), plan())
        self.ask()
        self.until(self.yes_enabled)
        self.window.close()
        self.until(lambda: not self.alive())
        self.assertEqual(self.sessions[0].decisions, [NO, NO])

    def test_a_question_that_closing_answered_is_not_shown(self):
        """Audit LOW-1: closed after the plan was posted and before the window showed it, it could show a false yes."""
        self.open(plan())
        self.ready()
        self.window.send("go")
        wait_for(lambda: self.window._worker.approver._open_question)  # without letting the window look
        time.sleep(0.05)
        self.window.close()
        self.until(lambda: not self.alive() or self.window._ended)
        self.assertEqual(self.sessions[0].decisions, [NO])
        self.assertIsNone(self.window._question)

    def test_the_window_reports_the_answer_that_counted(self):
        self.open(plan())
        self.ask()
        self.until(self.yes_enabled)
        self.window._question.answer(False)
        self.window.yes.invoke()
        self.ready()
        self.assertEqual(self.sessions[0].decisions, [NO])
        self.assertIn("You answered no.", self.talk())
        self.assertNotIn("You answered yes.", self.talk())

    def test_closing_waits_for_the_running_step(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.open(start=lambda say: release.wait(10))
        self.root.update()
        self.window.close()
        self.root.update()
        self.assertTrue(self.alive())
        self.assertIn("Close again", self.window.status.cget("text"))
        release.set()
        self.until(lambda: not self.alive())

    def test_closing_twice_does_not_wait(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.open(start=lambda say: release.wait(10))
        self.window.close()
        self.window.close()
        self.assertFalse(self.alive())

    def test_exit_closes_and_a_failed_start_stays_readable(self):
        self.open()
        self.ready()
        self.window.send("exit")
        self.until(lambda: not self.alive())

        def broken(_approver):
            raise OSError("no settings")

        self.open(make=broken)
        self.until(lambda: self.window._ended)
        self.assertTrue(self.alive())
        self.assertIn("could not start: no settings", self.talk())
        self.window.close()
        self.assertFalse(self.alive())

    def test_earlier_lines_come_back(self):
        self.open()
        for command in ("one", "two"):
            self.ready()
            self.window.send(command)
        self.ready()
        seen = []
        for step in (-1, -1, -1, 1, 1):
            self.window._recall(step)
            seen.append(self.window.entry.get())
        self.assertEqual(seen, ["two", "one", "one", "two", ""])

    def test_programs_that_arc_opens_do_not_inherit_tk_settings(self):
        """They would break other Tk programs. The installed ARC: test_installer.py, and the test below."""
        self.open()
        self.ready()
        code = "import os; print([n for n in os.environ if n in ('TCL_LIBRARY', 'TK_LIBRARY')])"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip(), "[]")


class TestStartTk(unittest.TestCase):
    """What the installed program does. Tk itself is replaced, because only a build has a copy of its files."""

    def start(self, packed, effect=None):
        seen = []

        def tk():
            seen.append({n: os.environ.get(n) for n in ("TCL_LIBRARY", "TK_LIBRARY")})
            if effect:
                raise effect

        with mock.patch.dict(sys.modules, tkinter=mock.Mock(Tk=tk)), \
                mock.patch.object(sys, "_MEIPASS", packed, create=True):
            try:
                arc_window.start_tk()
            except ValueError:
                pass
        return seen[0]

    def test_the_folders_are_set_only_while_tk_starts(self):
        for effect in (None, ValueError("no screen")):
            with self.subTest(effect=effect), mock.patch.dict(os.environ, TK_LIBRARY="mine"):
                os.environ.pop("TCL_LIBRARY", None)
                self.assertEqual(self.start("inside", effect), {"TCL_LIBRARY": os.path.join("inside", "_tcl_data"),
                                                                "TK_LIBRARY": os.path.join("inside", "_tk_data")})
                self.assertNotIn("TCL_LIBRARY", os.environ)
                self.assertEqual(os.environ["TK_LIBRARY"], "mine")

    def test_from_source_nothing_is_set(self):
        with mock.patch.dict(os.environ, TK_LIBRARY="mine"):
            os.environ.pop("TCL_LIBRARY", None)
            self.assertEqual(self.start(None), {"TCL_LIBRARY": None, "TK_LIBRARY": "mine"})


class TestRealSession(WindowCase):
    """The window with arc.Session and a real engine. Only the settings files and the executor are replaced."""

    def real(self, folder):
        self.executor = mock.MagicMock()
        real_engine = arc.ArcEngine
        engine = mock.Mock(side_effect=lambda **options: real_engine(executor=self.executor, **options))
        engine.STATE_ACTIVE = real_engine.STATE_ACTIVE
        for patch in (mock.patch("arc.ArcEngine", engine), mock.patch("arc.offer_default_folders"),
                      mock.patch("arc.SavedSites.load", SavedSites), mock.patch("arc.WindowSetting.load", WindowSetting),
                      mock.patch("arc.ApprovedFolders.load", ApprovedFolders)):
            patch.start()
            self.addCleanup(patch.stop)
        path = os.path.join(os.path.realpath(folder), "notes.txt")
        open(path, "w").close()
        self.open(make=arc.Session)
        return path

    def test_a_file_is_opened_only_after_yes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.real(folder)
            self.executor.execute_file.return_value = (True, "opened")
            self.ask(f"open {path}")
            self.assertIn("notes.txt", self.window.plan.get("1.0", "end"))
            self.window.no.invoke()
            self.ready()
            self.assertEqual(self.executor.execute_file.call_count, 0)
            self.assertIn("Nothing was changed.", self.talk())
            self.ask(f"open {path}")
            self.until(self.yes_enabled)
            self.window.yes.invoke()
            self.until(lambda: not self.window._busy, 30)
            self.assertEqual(self.executor.execute_file.call_count, 1)

    def test_settings_commands_ask_here_too(self):
        with tempfile.TemporaryDirectory() as folder:
            self.real(folder)
            self.ask("windows on")
            self.window.no.invoke()
            self.ready()
            self.assertIn("Window controls stay off", self.talk())
            self.window.shortcuts[0].invoke()
            self.ready()
            self.assertIn("Type what you want, for example", self.talk())


class TestFlag(unittest.TestCase):

    def start(self, *flags, show=None):
        out = io.StringIO()
        with mock.patch("sys.argv", ["arc.py", "--window", *flags]), contextlib.redirect_stdout(out), \
                mock.patch("arc_window.show_window", side_effect=show) as window, \
                mock.patch("builtins.input", side_effect=AssertionError("the terminal must not start")):
            arc.main()
        return out.getvalue(), window

    def test_the_flag_opens_the_window(self):
        for flags, key, mode in (((), "", arc.OFFLINE_DISCLOSURE), (("--live",), "not-a-real-key", arc.LIVE_DISCLOSURE),
                                 (("--live",), "", arc.NO_KEY_DISCLOSURE)):
            with self.subTest(flags=flags, key=key), mock.patch.dict("os.environ", {"GEMINI_API_KEY": key}):
                _out, window = self.start(*flags)
                self.assertEqual(window.call_args.args[1], mode)

    def test_it_does_not_take_a_command(self):
        for flags in (("open", "notepad"), ("--trace",), ("--trace-json",), ("--live", "--local")):
            with self.subTest(flags):
                out, window = self.start(*flags)
                window.assert_not_called()
                self.assertIn("--live or --local", out)

    def test_without_a_terminal_the_window_opens(self):
        """pythonw.exe and ARC-Window.exe have no stdin. A command given as an argument is refused."""
        with mock.patch("sys.stdin", None), mock.patch("sys.argv", ["arc.py"]), \
                mock.patch("arc_window.show_window") as window:
            arc.main()
        window.assert_called_once()
        with mock.patch("sys.stdin", None), mock.patch("sys.argv", ["arc.py", "windows", "on"]), \
                mock.patch("arc.Session") as session, mock.patch("arc_window.show_window") as window, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            arc.main()
        window.assert_not_called()
        session.assert_not_called()
        self.assertIn("doesn't run commands", out.getvalue())

    def test_without_a_terminal_a_problem_is_shown_in_a_box(self):
        box = mock.Mock()
        with mock.patch("sys.stdout", None), mock.patch("sys.platform", "win32"), \
                mock.patch("ctypes.windll", box, create=True):
            arc.say_why_not("Use --window alone")
        self.assertEqual(box.user32.MessageBoxW.call_args.args[1], "Use --window alone")

    def test_no_screen_or_no_tk(self):
        for error in (RuntimeError("no display name"), ImportError("No module named 'tkinter'")):
            out, _window = self.start(show=error)
            self.assertIn("Start ARC without --window.", out)


if __name__ == "__main__":
    unittest.main()
