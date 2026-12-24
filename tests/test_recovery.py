"""
M16 recovery ("continue" after a command stopped partway).

Threats covered:
- A step that may have done something being done twice.
- An offer after the user said no, after a safety stop, or when ARC cannot tell what happened.
- "it" or a close meaning something else once earlier steps are gone.
- Continuing without a question, or continuing an older command than the last one.
- A step's text turning into other steps when the command is put together again.
"""

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

EVAL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval")
if EVAL_DIR not in sys.path:
    sys.path.insert(0, EVAL_DIR)

import arc
import planner_engine_eval as engine_eval
from context_resolver import ContextResolver
from file_access import ApprovedFolders
from intent_parser import IntentParser
from models import ExecutionResult, ExecutionStatus, FailureCategory
from recovery import steps_left
from saved_sites import SavedSites
from trace_logger import TraceLogger
from window_setting import WindowSetting

S, C = ExecutionStatus, FailureCategory


def chain(*entries, status=S.PARTIAL):
    """Each entry: (command, status, dispatched[, category]). Status None: the step never ran."""
    log = [{"index": i, "status": e[1], "dispatched": e[2], "category": (e[3:] or (None,))[0], "trace_ids": []}
           for i, e in enumerate(entries, 1) if e[1] is not None]
    return TraceLogger().record_chain("typed", [e[0] for e in entries], log, status)


DONE = ("open notepad", S.SUCCESS, True)
NEXT = ("open github.com", None, False)


class TestStepsLeft(unittest.TestCase):
    def left(self, *entries):
        return steps_left([chain(*entries)], IntentParser())

    def test_a_step_that_did_nothing_is_offered_again(self):
        found = self.left(DONE, ("open calculator", S.FAILED, False, C.ACTION_VALIDATION_FAILED), NEXT)
        self.assertEqual((found.command, found.count, found.stopped_at, found.left_out),
                         ("open calculator then open github.com", 2, 2, False))

    def test_a_step_that_may_have_done_something_is_left_out(self):
        for status, dispatched in ((S.FAILED, True), (S.NOT_VERIFIED, True), (S.NOT_VERIFIED, False)):
            with self.subTest(status=status, dispatched=dispatched):
                found = self.left(DONE, ("move a.txt from Downloads to Documents", status, dispatched), NEXT)
                self.assertEqual((found.command, found.left_out), ("open github.com", True))
        self.assertIsNone(self.left(DONE, ("open calculator", S.FAILED, True)), "nothing is left")

    def test_partly_confirmed_steps_are_not_repeated(self):
        found = self.left(("open github.com", S.PARTIAL, True), ("open calculator", S.FAILED, False), DONE[:1] + (None, False))
        self.assertEqual(found.command, "open calculator then open notepad")

    def test_no_offer(self):
        failed = ("open calculator", S.FAILED, False)
        for name, entries in {
            "finished": (DONE, ("open github.com", S.PARTIAL, True)),
            "told to exit": (DONE, ("exit", S.SUCCESS, False), NEXT),
            "held": (("open github.com", S.PARTIAL, True), NEXT, NEXT),
            "the user said no": (DONE, ("open calculator", S.FAILED, False, C.PERMISSION_DENIED), NEXT),
            "safety stop": (DONE, ("open calculator", S.FAILED, False, C.SAFETY_BLOCKED), NEXT),
            "blocked": (DONE, ("open calculator", S.BLOCKED, False), NEXT),
            "a later step ran": (failed, DONE),
        }.items():
            with self.subTest(name):
                self.assertIsNone(self.left(*entries))

    def test_no_offer_for_steps_that_point_back_close_or_mean_nothing_alone(self):
        for step in ("close it", "minimize it", "open it in chrome", "open that file", "open the last file",
                     "close notepad", "close window", "close everything", "create new file", "exit", "start",
                     "don't open notepad", "copy", ""):
            with self.subTest(step=step):
                self.assertIsNone(self.left(DONE, ("open calculator", S.FAILED, False), (step, None, False)))

    def test_everything_the_context_resolver_reads_as_a_reference_is_refused(self):
        """Audit M16 MEDIUM-1: "open the website" was offered after the website it meant had been left out."""
        failed = ("open wikipedia.org", S.FAILED, True)
        references = [*ContextResolver.PRONOUNS, *ContextResolver.CONTEXTUAL_PHRASES, "the folder", "folder", "The  Site",
                      "the spreadsheet", "my report", "the browser I use for work", "the page"]
        for reference in references:
            for step in (f"open {reference}", f"rename {reference} to final.docx", f"copy {reference} to Desktop",
                         f"copy a.txt to {reference}", f"move {reference} from Downloads to Documents",
                         f"focus {reference}", f"open {reference} in chrome", f"create a folder called A in {reference}"):
                with self.subTest(step=step):
                    self.assertIsNone(self.left(NEXT[:1] + (S.PARTIAL, True), failed, (step, None, False)))

    def test_steps_that_name_their_target_are_offered(self):
        for step in ("open notepad", "open report.pdf", "open C:\\Users\\me\\a.txt", "search the web for rust ownership",
                     "create a folder called Reports in Documents", "move a.txt from Downloads to Documents",
                     "copy a.txt to Desktop", "rename a.txt to b.txt", "focus notepad", "resize notepad to 800x600",
                     "open github.com in chrome"):
            with self.subTest(step=step):
                self.assertEqual(self.left(DONE, ("open x", S.FAILED, True), (step, None, False)).command, step)

    def test_step_text_cannot_become_other_steps(self):
        quoted = 'search the web for "cats and dogs then open calculator"'
        self.assertEqual(self.left(DONE, (quoted, S.FAILED, False), NEXT).command, quoted + " then open github.com")
        self.assertIsNone(self.left(DONE, ("open notepad then open calculator", S.FAILED, False), NEXT))

    def test_unclear_traces(self):
        single = TraceLogger().start_trace("open notepad", "OPEN_APP", ["AppLaunch"])
        stopped = chain(DONE, ("open calculator", S.FAILED, False), NEXT)
        for traces in ([], [single], [stopped, stopped]):
            self.assertIsNone(steps_left(traces, IntentParser()))


class TestThroughMain(unittest.TestCase):
    """arc.main() over the eval harness desktop. Chosen steps fail there, before or after they are dispatched."""

    def session(self, *typed, answers="", fail=None, dispatched=False):
        asked, ran, lines, replies, out = [], [], iter([*typed, "exit"]), iter(answers), io.StringIO()
        out.isatty = lambda: True
        tmp = tempfile.TemporaryDirectory(prefix="arc_m16_")
        self.addCleanup(tmp.cleanup)
        failing = [fail] if fail else []

        def engine(live, **options):
            world = engine_eval.EngineWorld(SimpleNamespace(window_fixture=(), context={}),
                                            engine_eval.hostile_transport("open_cmd"), Path(tmp.name), engine_options=options)
            run_plan, logger = world.engine.execution_engine.execute_plan, world.engine.execution_engine.trace_logger

            def execute(plan):
                command = plan.intent.raw_command
                if command not in failing:
                    result = run_plan(plan)
                    if result.failure_category is not C.PERMISSION_DENIED:
                        ran.append(command)
                    return result
                failing.remove(command)
                trace = logger.start_trace(command, plan.intent.goal, [a.name for a in plan.actions])
                if dispatched:
                    logger.record_step(trace.execution_id, plan.actions[0].name, {}, None)
                category = C.EXECUTION_FAILED if dispatched else C.ACTION_VALIDATION_FAILED
                logger.end_trace(trace.execution_id, S.FAILED, category)
                return ExecutionResult(S.FAILED, "it broke", category, trace_id=trace.execution_id)

            world.engine.execution_engine.execute_plan = execute
            return world.engine

        engine.STATE_ACTIVE = arc.ArcEngine.STATE_ACTIVE
        real = arc.ConsoleApprover

        def approver(**options):
            return real(input_fn=lambda prompt: asked.append(prompt) or next(replies),
                        discard_typeahead=lambda: None, **options)

        with mock.patch("arc.ArcEngine", engine), mock.patch("arc.ConsoleApprover", approver), \
                mock.patch("arc.offer_default_folders"), mock.patch("arc.SavedSites.load", SavedSites), \
                mock.patch("arc.ApprovedFolders.load", lambda: ApprovedFolders(protected=[])), \
                mock.patch("arc.WindowSetting.load", WindowSetting), mock.patch("arc_engine.time.sleep"), \
                mock.patch("builtins.input", lambda _prompt: next(lines)), mock.patch.object(sys, "argv", ["arc.py"]), \
                mock.patch("sys.stdout", out), mock.patch("sys.stdin", SimpleNamespace(isatty=lambda: True)):
            arc.main()
        return ran, len(asked), out.getvalue()

    THREE = "open notepad then open calculator then open github.com"

    def test_continue_asks_and_runs_what_is_left(self):
        ran, asked, out = self.session(self.THREE, "Continue", answers="yy", fail="open calculator")
        self.assertEqual((ran, asked), (["open notepad", "open calculator", "open github.com"], 2), out)
        self.assertIn("2 steps are left: open calculator then open github.com.", out)

    def test_a_dispatched_step_is_not_repeated_and_one_site_still_asks(self):
        ran, asked, out = self.session(self.THREE, "continue", answers="yn", fail="open calculator", dispatched=True)
        self.assertEqual((ran, asked), (["open notepad"], 2), out)
        self.assertIn("1 step is left: open github.com. Step 2 may have done something", out)
        ran, _asked, _out = self.session(self.THREE, "continue", answers="yy", fail="open calculator", dispatched=True)
        self.assertEqual(ran, ["open notepad", "open github.com"])

    def test_continue_is_only_about_the_command_before_it(self):
        for between in ("open notepad", "flibber", "continue"):
            with self.subTest(between=between):
                _ran, _asked, out = self.session(self.THREE, between, "continue", answers="yn", fail="open calculator")
                self.assertIn("There is nothing to continue.", out)
        ran, asked, out = self.session(self.THREE, "help", "continue", answers="yy", fail="open calculator")
        self.assertEqual((len(ran), asked), (3, 2), "a settings command in between changes nothing")

    def test_a_reference_to_the_step_that_was_left_out_is_not_offered(self):
        """The audit's own example."""
        _ran, _asked, out = self.session("open github.com then open wikipedia.org then open the website", "continue",
                                         answers="yyy", fail="open wikipedia.org", dispatched=True)
        self.assertIn("What I did:", out)
        self.assertNotIn("Type 'continue'", out)
        self.assertIn("There is nothing to continue.", out)

    def test_a_problem_here_never_hides_the_report(self):
        with mock.patch("arc.steps_left", side_effect=KeyError("x")):
            _ran, _asked, out = self.session(self.THREE, "continue", answers="y", fail="open calculator")
        self.assertIn("What I did:", out)
        self.assertIn("There is nothing to continue.", out)

    def test_nothing_to_continue(self):
        for typed, answers in ((["continue"], ""), ([self.THREE, "continue"], "y"), ([self.THREE, "continue"], "n")):
            with self.subTest(typed=typed, answers=answers):
                _ran, _asked, out = self.session(*typed, answers=answers)
                self.assertIn("There is nothing to continue.", out)
                self.assertNotIn("Type 'continue'", out)


if __name__ == "__main__":
    unittest.main()
