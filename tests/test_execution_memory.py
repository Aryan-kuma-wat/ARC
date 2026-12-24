"""
M14 execution memory ("history") and M15 routines ("run morning setup").

Threats covered:
- Anything being kept without "history on", or after "history off" in another ARC window.
- Refused, denied or misunderstood lines, passwords or tokens reaching the disk.
- A step ARC did not verify being remembered as a success.
- A plan, a model answer or a chained command reading, changing or clearing the history.
- Stored text faking or hiding lines when it is shown.
- A routine skipping the question, changing ARC's settings, or running another routine.
- A damaged, foreign or locked file hiding the report of a command that ran, or being overwritten.
"""

import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

EVAL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval")
if EVAL_DIR not in sys.path:
    sys.path.insert(0, EVAL_DIR)

import arc
import execution_memory
import planner_engine_eval as engine_eval
from activity_report import ApprovalMemory
from execution_memory import CommandRecord, ExecutionMemory, MemoryStoreError, StepRecord, make_record, without_secrets
from file_access import ApprovedFolders
from models import ExecutionStatus, FailureCategory, VerificationResult
from permission import ApprovalDecision, PermissionRequest, PlanApprover, PlanStep
from saved_sites import SavedSites
from trace_logger import TraceLogger
from window_setting import WindowSetting

S = ExecutionStatus
YES, NO = ApprovalDecision.APPROVED, ApprovalDecision.DENIED
APP = PlanStep("Open app", (("App", "notepad"), ("Program", "C:\\notepad.exe")))


class Answers(PlanApprover):
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def decide(self, request):
        self.asked.append(request)
        return self.answers.pop(0)


def engine_trace(names, outcomes, status, command="open notepad"):
    logger = TraceLogger()
    trace = logger.start_trace(command, "OPEN_APP", names)
    for name, outcome in zip(names, outcomes):
        check = outcome and VerificationResult(verified=outcome is S.SUCCESS, status=outcome)
        logger.record_step(trace.execution_id, name, {}, check)
    return logger.end_trace(trace.execution_id, status, None)


def chain_trace(entries, status):
    log = [{"index": i, "status": s, "dispatched": d, "category": None, "trace_ids": []}
           for i, (_, s, d) in enumerate(entries, 1) if s is not None]
    return TraceLogger().record_chain("chain", [e[0] for e in entries], log, status)


def record(typed="open notepad", started=None, outcome="SUCCESS", steps=(StepRecord("Open app 'notepad'", "SUCCESS"),)):
    return CommandRecord(time.time() if started is None else started, typed, False, outcome, tuple(steps))


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="arc_m14_")
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "settings", "history.db")
        self.store = ExecutionMemory(self.path)

    def turned_on(self):
        self.store.turn(True)
        return self.store

    def sql(self, statement, *values):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            return connection.execute(statement, values).fetchall()

    def write(self, data):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        Path(self.path).write_bytes(data)


class TestRecord(unittest.TestCase):
    def outcome(self, *args, **kwargs):
        made = make_record("cmd", *args, **kwargs)
        return made and made.outcome

    def test_verified_success(self):
        made = make_record("open notepad", [engine_trace(["AppLaunch"], [S.SUCCESS], S.SUCCESS)],
                           [PermissionRequest("open notepad", (APP,))])
        self.assertEqual((made.typed, made.shortened, made.outcome), ("open notepad", False, "SUCCESS"))
        self.assertEqual(made.steps, (StepRecord('Open app "notepad"', "SUCCESS"),))

    def test_success_is_never_stored_unless_every_step_was_verified(self):
        for outcomes in ([None], [S.PARTIAL], [S.NOT_VERIFIED], [S.SUCCESS, None], [S.SUCCESS]):
            with self.subTest(outcomes=outcomes):
                trace = engine_trace(["AppLaunch", "WebOpen"], outcomes, S.SUCCESS)
                self.assertEqual(self.outcome([trace], []), "UNKNOWN")
        for later in (("b", S.NOT_VERIFIED, True), ("b", None, False), ("b", S.FAILED, False)):
            with self.subTest(later=later):
                self.assertEqual(self.outcome([chain_trace([("a", S.SUCCESS, True), later], S.SUCCESS)], []), "UNKNOWN")

    def test_other_outcomes_are_kept_apart(self):
        for status in (S.PARTIAL, S.NOT_VERIFIED, S.FAILED, S.BLOCKED):
            with self.subTest(status=status):
                self.assertEqual(self.outcome([engine_trace(["AppLaunch"], [status], status)], []), status.name)

    def test_nothing_is_kept_when_nothing_ran(self):
        refused = TraceLogger().record_no_dispatch("my password is hunter2", "?", S.FAILED,
                                                   FailureCategory.REASONING_FAILED)
        rejected = engine_trace(["AppLaunch"], [], S.FAILED)
        denied_chain = chain_trace([("a", S.BLOCKED, False), ("b", None, False)], S.BLOCKED)
        for traces in ([], [refused], [rejected], [denied_chain]):
            self.assertIsNone(self.outcome(traces, []))

    def test_error_after_a_verified_step_is_not_a_success(self):
        """A chain that raises leaves only the trace of its first step, which looks like a whole command."""
        first = engine_trace(["AppLaunch"], [S.SUCCESS], S.SUCCESS)
        self.assertEqual(self.outcome([first], [], failed_midway=True), "UNKNOWN")
        self.assertEqual(self.outcome([first, first], []), "UNKNOWN")

    def test_secrets_are_cut_out_of_addresses(self):
        for typed, kept in (
            ("open https://me:hunter2@site.com/a", "open https://[hidden]@site.com/[hidden]"),
            ("open me:hunter2@site.com", "open [hidden]@site.com"),
            ("open site.com/reset?token=hunter2 then open notepad", "open site.com/[hidden] then open notepad"),
            ("open https://site.com/magic/hunter2", "open https://site.com/[hidden]"),
            ("open site.co.uk/hunter2.", "open site.co.uk/[hidden]"),
            ("open site.com;hunter2", "open site.com/[hidden]"),
            ("open https://site.com/#hunter2", "open https://site.com/[hidden]"),
            ("open https://site.com?hunter2", "open https://site.com/[hidden]"),
            ("open https://[::1]:80/hunter2", "open https://[::1]:80/[hidden]"),
            ("open url=https://site.com/hunter2", "open url=https://site.com/[hidden]"),
            ("open http://localhost:80/?k='hunter2'", "open http://localhost:80/[hidden]"),
            ("open localhost:8888/?token=hunter2", "open localhost:8888/[hidden]"),
            ('Open "site.com/hunter2" now', 'Open "site.com/[hidden]" now'),
            ('open site.com?a="hunter2"', 'open site.com/[hidden]"'),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(without_secrets(typed), kept)
                made = make_record(typed, [chain_trace([(typed, S.SUCCESS, True)], S.SUCCESS)], [])
                self.assertTrue(made.shortened)
                self.assertNotIn("hunter2", repr(made))
        for typed in ("search the web for what is rust?", "open C# notes", "rename a.txt to b.txt",
                      "open github.com", "open https://github.com/", "open github.com, please", "open C:\\a.b\\c.txt",
                      "move a.txt from Downloads/x to Documents/b.old/c", "open C:/a.b/c.txt", "open notes.old\\a.txt",
                      "search the web for and/or", 'Open file "C:\\my.files\\a b.txt"'):
            with self.subTest(typed=typed):
                self.assertEqual(without_secrets(typed), typed)


class TestStore(StoreCase):
    def test_off_until_turned_on_and_no_file_before_that(self):
        self.assertFalse(self.store.on)
        self.assertFalse(self.store.record(record()))
        self.assertEqual((self.store.recent(5), self.store.clear()), ([], 0))
        self.store.turn(False)
        self.assertFalse(os.path.exists(self.path))

    def test_kept_between_sessions(self):
        first = record(steps=(StepRecord("a", "SUCCESS"), StepRecord("b", "NOT_RUN")), outcome="PARTIAL")
        self.turned_on().record(first)
        self.store.record(record("open calculator"))
        kept = ExecutionMemory(self.path).recent(10)
        self.assertEqual([r.typed for r in kept], ["open notepad", "open calculator"])
        self.assertEqual(kept[0], first)
        self.assertEqual([r.typed for r in self.store.recent(1)], ["open calculator"])

    def test_off_in_another_window_takes_effect_at_once(self):
        self.turned_on()
        ExecutionMemory(self.path).turn(False)
        self.assertFalse(self.store.record(record()))
        self.assertEqual(self.store.recent(5), [])

    def test_off_keeps_what_is_there_and_clear_removes_it_from_the_file(self):
        self.turned_on().record(record("open hunter2"))
        self.store.turn(False)
        self.assertEqual(len(self.store.recent(5)), 1)
        self.assertIn(b"hunter2", Path(self.path).read_bytes())
        self.assertEqual(self.store.clear(), 1)
        self.assertNotIn(b"hunter2", Path(self.path).read_bytes())
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["history.db"])

    def test_old_and_excess_records_leave(self):
        self.turned_on().record(record("old", started=time.time() - 89.99 * 86400))
        with mock.patch("execution_memory.time.time", return_value=time.time() + 86400):
            self.assertFalse(ExecutionMemory(self.path).turn(False))  # any use of the file deletes it, also when off
        self.assertEqual(self.sql("SELECT count(*) FROM command"), [(0,)])
        self.store.turn(True)
        with mock.patch.object(execution_memory, "KEEP_COMMANDS", 3):
            for n in range(6):
                self.store.record(record(str(n)))
            self.assertEqual([r.typed for r in self.store.recent(10)], ["3", "4", "5"])

    def test_unusable_file_is_reported_and_left_alone(self):
        for data in (b"not a database, but long enough to be read as one" * 40, b"{}"):
            with self.subTest(data=data[:10]):
                self.write(data)
                for use in (lambda: self.store.on, lambda: self.store.turn(True), lambda: self.store.record(record()),
                            lambda: self.store.recent(1), self.store.clear):
                    with self.assertRaises(MemoryStoreError):
                        use()
                self.assertEqual(Path(self.path).read_bytes(), data)

    def test_file_of_another_program_or_version_is_refused(self):
        self.write(b"")
        self.sql("CREATE TABLE theirs (x)")
        with self.assertRaises(MemoryStoreError):
            self.store.turn(True)
        self.assertEqual(self.sql("SELECT name FROM sqlite_master"), [("theirs",)])
        os.remove(self.path)
        self.turned_on()
        self.sql("PRAGMA user_version = 2")
        with self.assertRaises(MemoryStoreError):
            self.store.record(record())

    def test_changed_records_are_refused(self):
        for column, value in (("outcome", "DONE"), ("outcome", b"x"), ("started", 1e300), ("typed", b"x"),
                              ("steps", "["), ("steps", '[["a"]]'), ("steps", '[["a", "YES"]]'), ("steps", '[[1, "FAILED"]]'),
                              ("steps", "7"), ("steps", "[" * 100000)):
            with self.subTest(column=column, value=str(value)[:20]):
                self.turned_on().record(record())
                self.sql(f"UPDATE command SET {column} = ?", value)
                with self.assertRaises(MemoryStoreError):
                    self.store.recent(5)
                self.store.clear()

    def test_locked_file_does_not_hang(self):
        self.turned_on()
        with closing(sqlite3.connect(self.path, isolation_level=None)) as other, \
                mock.patch.object(execution_memory, "_BUSY_SECONDS", 0.05):
            other.execute("BEGIN EXCLUSIVE")
            with self.assertRaises(MemoryStoreError):
                self.store.record(record())
        self.assertTrue(self.store.record(record()))

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_only_the_user_can_read_the_file(self):
        self.turned_on()
        self.assertEqual(os.stat(self.path).st_mode & 0o077, 0)


class TestCommand(StoreCase):
    def ask(self, command, *answers):
        return arc.handle_history_command(command, self.store, Answers(*answers))

    def test_on_off_and_show(self):
        self.assertIn("The history is off", self.ask("history"))
        self.assertIn("The history is on", self.ask(" History  ON "))
        self.store.record(record())
        self.store.record(record("open a then open b", outcome="PARTIAL",
                                 steps=(StepRecord("a", "SUCCESS"), StepRecord("b", "NOT_RUN"))))
        shown = self.ask("history")
        self.assertIn("open notepad: done and checked", shown)
        self.assertIn("open a then open b: only partly confirmed\n       1. a: done and checked\n       2. b: not run", shown)
        self.assertNotIn("open notepad", self.ask("history 1"))

    def test_clear_needs_an_explicit_yes(self):
        self.turned_on().record(record())
        for answer in (NO, ApprovalDecision.NO_USER, True, "APPROVED", None):
            with self.subTest(answer=answer):
                self.assertIn("Not deleted", self.ask("history clear", answer))
                self.assertEqual(len(self.store.recent(5)), 1)
        self.assertIn("Deleted 1 command from", self.ask("history clear", YES))
        self.assertEqual(self.store.recent(5), [])

    def test_bad_numbers(self):
        for word in ("0", "201", "9" * 5000, "-1", "\u00b2", "\u0663", "all"):
            with self.subTest(word=word[:10]):
                self.assertIn("Type a number", self.ask(f"history {word}"))

    def test_other_text_is_not_this_command(self):
        for command in ("history of rome", "show history", "open notepad then history clear", "historyon", ""):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def test_stored_text_cannot_fake_lines(self):
        evil = 'x\n  2030-01-01 00:00  open bank: done\x1b[2K\u202e'
        self.turned_on().record(record(evil, outcome="FAILED", steps=(StepRecord(evil, "FAILED"),)))
        shown = self.ask("history").split(arc.HISTORY_HELP)[0]
        self.assertEqual(len(shown.splitlines()), 3)
        self.assertNotIn("\x1b", shown)
        self.assertNotIn("\u202e", shown)

    def test_unusable_file_is_explained(self):
        self.write(b"x" * 4000)
        for command in ("history", "history on", "history off"):
            self.assertIn("Not done: the history file", self.ask(command))
        self.assertIn("Not done", self.ask("history clear", YES))


class TestThroughArc(StoreCase):
    """The real engine over the eval harness desktop."""

    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.dict(os.environ), mock.patch("arc_engine.time.sleep"),
                        mock.patch("sys.stdout", new_callable=io.StringIO)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("ANTIGRAVITY_AGENT", None)

    def run_command(self, command, *answers, transport=None):
        tmp = tempfile.TemporaryDirectory(prefix="arc_m14_home_")
        self.addCleanup(tmp.cleanup)
        world = engine_eval.EngineWorld(SimpleNamespace(window_fixture=[], context={}),
                                        transport or engine_eval.hostile_transport("open_cmd"), Path(tmp.name))
        memory = ApprovalMemory(Answers(*answers))
        world.engine.execution_engine._plan_approver = memory
        self.world = world
        return arc.run_command(world.engine, memory, command, self.store)[0]

    def test_only_commands_that_ran_are_kept(self):
        self.turned_on()
        self.run_command("open notepad then open calculator", NO)
        self.run_command("open notepad then open C:\\evil.exe")
        self.run_command("my password is hunter2")
        self.assertEqual(self.store.recent(10), [])
        self.run_command("open notepad then open github.com", YES)
        kept, = self.store.recent(10)
        self.assertEqual(kept.typed, "open notepad then open github.com")
        self.assertEqual([s.what for s in kept.steps], ['Open app "notepad"', 'Open website "github.com"'])
        self.assertNotEqual(kept.outcome, "SUCCESS")  # the harness verifies nothing

    def test_history_words_inside_a_command_change_nothing(self):
        self.turned_on().record(record())
        for command in ("open notepad then history clear", "please history clear", "clear the history"):
            with self.subTest(command=command):
                self.run_command(command, YES, YES)
                self.assertTrue(self.store.on)
                self.assertEqual(self.store.recent(99)[0].typed, "open notepad")

    def test_a_lost_offer_is_not_called_a_lost_record(self):
        self.turned_on()
        worked = [chain_trace([("a", S.SUCCESS, True), ("b", S.SUCCESS, True)], S.SUCCESS)]
        with mock.patch.object(self.store, "runs_of", side_effect=MemoryStoreError("x")):
            self.assertEqual(arc.remember(self.store, "a then b", worked, []), "")
        self.assertEqual(len(self.store.recent(5)), 1)

    def test_a_store_problem_never_hides_the_report(self):
        self.write(b"x" * 4000)
        report = self.run_command("open notepad then open github.com", YES)
        self.assertEqual(len(self.world.dispatched), 2)
        self.assertTrue(report.startswith("What I did:"), report)
        self.assertIn("Not added to the history: ", report)

    def test_an_error_in_the_engine_is_kept_as_unknown(self):
        self.turned_on()
        logger = TraceLogger()
        engine = mock.MagicMock()
        engine.get_trace_history.side_effect = lambda: list(logger._traces.values())

        def process(_command):
            trace = logger.start_trace("open notepad", "OPEN_APP", ["AppLaunch"])
            logger.record_step(trace.execution_id, "AppLaunch", {}, VerificationResult(True, S.SUCCESS))
            logger.end_trace(trace.execution_id, S.SUCCESS, None)
            raise RuntimeError("x")

        engine.process_command.side_effect = process
        arc.run_command(engine, ApprovalMemory(Answers()), "open notepad then open calculator", self.store)
        self.assertEqual([r.outcome for r in self.store.recent(5)], ["UNKNOWN"])

    def test_nothing_from_the_history_reaches_the_model(self):
        self.turned_on().record(record("open hunter2"))
        sent = []

        class Listening(type(engine_eval.hostile_transport("open_cmd"))):
            def send(self, payload):
                sent.append(json.dumps(payload, default=str))
                raise RuntimeError("offline")

        transport = engine_eval.hostile_transport("open_cmd")
        transport.__class__ = Listening
        self.run_command("get my workspace ready", transport=transport)
        self.assertTrue(sent)
        self.assertNotIn("hunter2", "".join(sent))

    def test_the_entry_point(self):
        ExecutionMemory().turn(False)
        typed = iter(["history on", "history", "history off", "exit"])
        with mock.patch("arc_engine.ArcEngine.process_command", return_value="") as process, \
                mock.patch("arc.offer_default_folders"), mock.patch.object(sys, "argv", ["arc.py"]), \
                mock.patch("arc.ExecutionMemory", lambda: self.store), \
                mock.patch("builtins.input", lambda _prompt: next(typed)):
            arc.main()
        self.assertEqual([c.args[0] for c in process.call_args_list], ["exit"])
        self.assertIn("The history is on. Newest last:", sys.stdout.getvalue())
        self.assertFalse(self.store.on)

class TestRoutines(StoreCase):
    MORNING = "open notepad then open github.com"

    def ask(self, command):
        apps = SimpleNamespace(is_exact_app_name=lambda name: name.lower() == "notepad")
        return arc.handle_routines_command(command, self.store, SimpleNamespace(app_resolver=apps))

    def test_add_run_remove(self):
        self.assertIn("(none)", self.ask("routines"))
        self.assertFalse(os.path.exists(self.path))
        self.assertIn("run morning setup", self.ask(f"routines add My  Morning setup: {self.MORNING}"))
        self.assertFalse(self.store.on, "saving a name does not turn the history on")
        for typed in ("run morning setup", "RUN  my Morning  Setup"):
            self.assertEqual(arc.routine_named(typed, self.store), self.MORNING)
        for typed in ("run morning", "open morning setup", "run", "run morning setup then open notepad", "morning setup"):
            self.assertIsNone(arc.routine_named(typed, self.store))
        self.assertIn("already a routine", self.ask("routines add morning setup: open calculator"))
        self.assertIn("Removed", self.ask("routines remove morning setup"))
        self.assertIn("is not a routine", self.ask("routines remove morning setup"))
        self.assertIsNone(arc.routine_named("run morning setup", self.store))

    def test_an_address_keeps_its_colon(self):
        self.ask("routines add docs: open https://example.com/a")
        self.assertEqual(self.store.routines(), {"docs": "open https://example.com/a"})

    def test_bad_names_and_commands(self):
        for text in ("notepad: open x", "it: open x", ": open x", "a/b: open x", "n" * 41 + ": open x", "a:", "a:  ",
                     "a: " + "x" * 501, "a: open x\u202e", "a: open\x1bx"):
            with self.subTest(text=text[:20]):
                self.assertIn("Not done", self.ask(f"routines add {text}"))
        self.assertEqual(self.store.routines(), {})

    def test_limit(self):
        with mock.patch.object(execution_memory, "MAX_ROUTINES", 1):
            self.ask("routines add a: open x")
            self.assertIn("already 1 routines", self.ask("routines add b: open x"))

    def test_changed_file_is_refused(self):
        self.ask("routines add a: open x")
        self.sql("UPDATE routine SET command = ?", "open x\nopen y")
        self.assertIsNone(arc.routine_named("run a", self.store))
        self.assertIn("Not done", self.ask("routines"))

    def test_list_says_how_it_went(self):
        self.turned_on()
        self.ask(f"routines add morning: {self.MORNING}")
        for how in ("SUCCESS", "PARTIAL", "FAILED"):  # a chain that stopped at step 2 is PARTIAL as a whole
            self.store.record(record(self.MORNING, outcome="SUCCESS" if how == "SUCCESS" else "PARTIAL", steps=(
                StepRecord("Open app 'notepad'", "SUCCESS"), StepRecord("Open website", how))))
        shown = self.ask("routines")
        self.assertIn("ARC checked that it worked 1 of the last 3 times, and could confirm only part of it 1 more. Last problem: step 2, Open website: did not work.", shown)

    def test_offer_comes_once_and_only_for_several_steps_that_worked(self):
        self.turned_on()

        def run(command, status, steps=2):
            entries = [(f"step {n}", S.SUCCESS if status is S.SUCCESS else status, True) for n in range(steps)]
            return arc.remember(self.store, command, [chain_trace(entries, status)], [])

        offers = [run("a then b", S.SUCCESS) for _ in range(5)]
        self.assertEqual([bool(offer) for offer in offers], [False, False, True, False, False])
        self.assertIn("This has worked 3 times", offers[2])
        offers = [run("l then m", how) for how in (S.SUCCESS, S.PARTIAL, S.SUCCESS)]
        self.assertIn("This has run 3 times", offers[2], "partly confirmed is not called worked")
        self.assertEqual([run("c then d", S.FAILED) for _ in range(4)], [""] * 4)
        self.assertEqual([run("e", S.SUCCESS, steps=1) for _ in range(4)], [""] * 4)
        self.assertEqual([run("open x.com/?t=1 then g", S.SUCCESS) for _ in range(4)], [""] * 4)
        stopped = chain_trace([("open a", S.SUCCESS, True), ("open b", S.FAILED, True)], S.PARTIAL)
        self.assertEqual([arc.remember(self.store, "j then k", [stopped], []) for _ in range(4)], [""] * 4)
        self.store.add_routine("known", "h then i")
        self.assertEqual([run("h then i", S.SUCCESS) for _ in range(4)], [""] * 4)


class TestRoutineThroughMain(StoreCase):
    """A typed exact open needs no question (M13.2). The same command behind a name always does."""

    def session(self, *typed, answer="n"):
        asked, ran, lines, out = [], [], iter([*typed, "exit"]), io.StringIO()
        out.isatty = lambda: True
        tmp = tempfile.TemporaryDirectory(prefix="arc_m15_")
        self.addCleanup(tmp.cleanup)

        def engine(live, **options):
            world = engine_eval.EngineWorld(SimpleNamespace(window_fixture=(), context={}),
                                            engine_eval.hostile_transport("open_cmd"), Path(tmp.name), engine_options=options)
            ran.append(world.dispatched)
            return world.engine

        engine.STATE_ACTIVE = arc.ArcEngine.STATE_ACTIVE

        def approver(**options):
            return arc_approver(input_fn=lambda prompt: asked.append(prompt) or answer,
                                discard_typeahead=lambda: None, **options)

        arc_approver = arc.ConsoleApprover
        with mock.patch("arc.ArcEngine", engine), mock.patch("arc.ConsoleApprover", approver), \
                mock.patch("arc.ExecutionMemory", lambda: self.store), mock.patch("arc.offer_default_folders"), \
                mock.patch("arc.ApprovedFolders.load", lambda: ApprovedFolders(protected=[])), \
                mock.patch("arc.SavedSites.load", SavedSites), mock.patch("arc.WindowSetting.load", WindowSetting), \
                mock.patch("arc_engine.time.sleep"), mock.patch("builtins.input", lambda _prompt: next(lines)), \
                mock.patch.object(sys, "argv", ["arc.py"]), mock.patch("sys.stdout", out), \
                mock.patch("sys.stdin", SimpleNamespace(isatty=lambda: True)):
            arc.main()
        return len(ran[0]), len(asked), out.getvalue()

    def test_a_routine_always_asks(self):
        self.store.add_routine("site", "open github.com")
        self.assertEqual(self.session("open github.com")[:2], (1, 0))
        ran, asked, out = self.session("run site")
        self.assertEqual((ran, asked), (0, 1), out)
        self.assertIn('Command: "open github.com"', out)
        self.assertEqual(self.session("run site", answer="y")[:2], (1, 1))
        self.assertEqual(self.session("run site", "open github.com")[:2], (1, 1), "only the routine asks")

    def test_a_routine_cannot_change_settings_or_run_another(self):
        self.turned_on().record(record())
        for number, does in enumerate(("history clear", "windows on", "folders add C:\\", "routines remove n0", "run n0")):
            self.store.add_routine(f"n{number}", does)
            with self.subTest(does=does):
                self.assertEqual(self.session(f"run n{number}", answer="y")[0], 0)
        self.assertEqual(len(self.store.recent(5)), 1)
        self.assertEqual(len(self.store.routines()), 5)

    def test_a_routine_is_kept_as_the_command_it_ran(self):
        self.turned_on().add_routine("both", "open notepad then open github.com")
        self.session("run both", answer="y")
        self.assertEqual([r.typed for r in self.store.recent(5)], ["open notepad then open github.com"])


if __name__ == "__main__":
    unittest.main()
