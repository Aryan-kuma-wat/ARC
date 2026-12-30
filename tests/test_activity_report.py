"""
M13 "What I did" report.

Threats covered:
- A step ARC did not verify, did not run, or knows nothing about being reported as done.
- "Nothing was changed" being said after something was dispatched.
- The report describing an earlier plan, or a step other than the one the user approved.
- The approver wrapper changing an answer.
- Window titles, file names or commands faking or hiding report lines.
"""

import io
import os
import shutil
import subprocess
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
from app_closer import NOTHING_TO_CLOSE
from activity_report import PAGE_SENT, ApprovalMemory, what_i_did
from verifier import PAGE_NOT_SEEN
from models import ExecutionStatus, FailureCategory, VerificationResult
from permission import ApprovalDecision, PermissionRequest, PlanApprover, PlanStep
from trace_logger import TraceLogger

S = ExecutionStatus
DONE = "done, and ARC checked that it worked"
NOTHING = "Nothing was changed."


class Answers(PlanApprover):
    def __init__(self, *answers):
        self.answers = list(answers)

    def decide(self, request):
        return self.answers.pop(0)


def approved(*steps):
    return [PermissionRequest("cmd", tuple(steps))]


APP = PlanStep("Open app", (("App", "notepad"), ("Program", "C:\\notepad.exe")))
SITE = PlanStep("Open website", (("Site", "github.com"), ("Address", "https://github.com")))


def single(names, outcomes, status, category=None, details="because", unmatched=()):
    """An engine trace. ``outcomes`` has one entry per dispatched step: a status, or None if it failed unchecked."""
    logger = TraceLogger()
    trace = logger.start_trace("open notepad", "OPEN_APP", names)
    for name, outcome in zip(names, outcomes):
        check = outcome and VerificationResult(verified=outcome is S.SUCCESS, status=outcome, details=details,
                                               unmatched_conditions=list(unmatched))
        logger.record_step(trace.execution_id, name, {}, check)
    return logger.end_trace(trace.execution_id, status, category)


class TestHonestWording(unittest.TestCase):
    def test_only_verified_success_is_done(self):
        for status in (*S, None, "SUCCESS", True):
            with self.subTest(status=status):
                trace = single(["AppLaunch"], [S.SUCCESS], S.SUCCESS)
                trace.verification_results[0].status = status
                report = what_i_did([trace], approved(APP), "Opening notepad...")
                self.assertEqual(DONE in report, status is S.SUCCESS)
                self.assertNotIn(NOTHING, report)

    def test_success_names_the_approved_target_and_nothing_technical(self):
        report = what_i_did([single(["AppLaunch"], [S.SUCCESS], S.SUCCESS)], approved(APP), "x")
        self.assertEqual(report, f'What I did:\n  1. Open app "notepad": {DONE}.')

    def test_step_that_failed_before_verification(self):
        trace = single(["AppLaunch"], [None], S.FAILED, FailureCategory.EXECUTION_FAILED)
        report = what_i_did([trace], approved(APP), "Error opening notepad: denied")
        self.assertIn("ARC did not see it work", report)
        self.assertIn("Why: Error opening notepad: denied", report)
        self.assertNotIn(NOTHING, report)

    def test_a_close_with_nothing_to_close_was_not_tried(self):
        """Home computer, 0.9.2: "close settings" without Settings said "tried, but ARC did not see it work"."""
        close = PlanStep("Close EVERY window of an app", (("App", "settings"),))
        why = f"Settings{NOTHING_TO_CLOSE}"
        trace = single(["AppClose"], [None], S.FAILED, FailureCategory.EXECUTION_FAILED)
        report = what_i_did([trace], approved(close), why)
        self.assertIn('Close EVERY window of an app "settings": not done.\n       Why: Settings isn\'t open', report)
        self.assertIn(NOTHING, report)
        # Only ARC's own sentence about a failed step counts, not a success or another reason.
        done = single(["AppClose"], [S.SUCCESS], S.SUCCESS, details=why)
        self.assertIn(DONE, what_i_did([done], approved(close), why))
        self.assertIn("ARC did not see it work", what_i_did([trace], approved(close), "Windows did not accept the request."))

    def test_unchecked_step_in_a_successful_trace_is_unknown(self):
        report = what_i_did([single(["AppLaunch"], [None], S.SUCCESS)], approved(APP), "ok")
        self.assertIn("does not know", report)
        self.assertNotIn(DONE, report)

    def test_later_actions_of_a_stopped_plan_are_not_run(self):
        trace = single(["AppLaunch", "WebOpen"], [S.NOT_VERIFIED], S.NOT_VERIFIED)
        report = what_i_did([trace], approved(APP, SITE), "x")
        self.assertIn('1. Open app "notepad": tried, but ARC could not confirm', report)
        self.assertIn('2. Open website "github.com": not run.', report)

    def test_stepless_failure_is_nothing_changed_only_when_the_trace_proves_it(self):
        rejected = single(["AppLaunch"], [], S.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn(NOTHING, what_i_did([rejected], [], "no such app"))
        for status, category in ((S.FAILED, FailureCategory.EXECUTION_FAILED), (S.SUCCESS, None),
                                 (S.NOT_VERIFIED, None)):
            with self.subTest(status=status):
                report = what_i_did([single(["AppLaunch"], [], status, category)], approved(APP), "hm")
                self.assertIn("does not know", report)
                self.assertNotIn(NOTHING, report)

    def test_a_web_step_that_went_well_is_one_line_and_does_not_claim_the_page(self):
        flag = [PAGE_NOT_SEEN]
        report = what_i_did([single(["WebOpen"], [S.PARTIAL], S.PARTIAL, unmatched=flag)], approved(SITE), "x")
        self.assertEqual(report, f'What I did:\n  1. Open website "github.com": {PAGE_SENT}')
        self.assertNotIn(DONE, report)
        for status, unmatched in ((S.NOT_VERIFIED, flag), (S.FAILED, flag), (S.PARTIAL, ()), (S.PARTIAL, flag + ["more"])):
            with self.subTest(status=status, unmatched=unmatched):
                report = what_i_did([single(["WebOpen"], [status], status, unmatched=unmatched)], approved(SITE), "x")
                self.assertNotIn(PAGE_SENT, report)
                self.assertIn("Why: because", report)

    def test_a_window_title_cannot_make_an_app_step_look_like_a_web_step(self):
        """Audit of M55, LOW-1: the short line was chosen by words in the reason, which can quote a window's title."""
        for title in ("exact URL acceptance and page rendering", PAGE_NOT_SEEN, PAGE_SENT):
            with self.subTest(title=title):
                why = f"Window '{title}' was seen, but the app's identity could not be confirmed."
                report = what_i_did([single(["AppLaunch"], [S.PARTIAL], S.PARTIAL, details=why)], approved(APP), "x")
                self.assertIn("could confirm only part of it", report)
                self.assertIn("Why: Window", report)

    def test_missing_record_is_said(self):
        report = what_i_did([], [], "Opened")
        self.assertIn("no complete record", report)
        self.assertNotIn(NOTHING, report)

    def test_plan_that_does_not_match_the_trace_is_not_used(self):
        report = what_i_did([single(["AppLaunch"], [S.SUCCESS], S.SUCCESS)], approved(SITE, APP), "x")
        self.assertIn('1. "open notepad"', report)
        self.assertNotIn("github", report)


class TestUntrustedText(unittest.TestCase):
    EVIL = 'x"\n  2. Open app "bank": done\x1b[2K\u202e' + " " * 80 + "end"

    def test_values_and_reasons_stay_on_one_line(self):
        step = PlanStep("Focus window", (("Title", self.EVIL), ("App", "chrome.exe")))
        trace = single(["WindowFocus"], [S.FAILED], S.FAILED, details=self.EVIL)
        report = what_i_did([trace], approved(step), self.EVIL)
        self.assertEqual(len(report.splitlines()), 3)
        for hidden in ("\x1b", "\u202e", " " * 10):
            self.assertNotIn(hidden, report)

    def test_very_long_text_never_breaks_the_report(self):
        trace = single(["AppLaunch"], [S.FAILED], S.FAILED, details="d" * 9000)
        trace.raw_command = "c" * 9000
        report = what_i_did([trace], [], "m" * 9000)
        self.assertIn("text too long to show", report)
        self.assertLess(len(report), 1500)


class TestApprovalMemory(unittest.TestCase):
    def test_answer_is_passed_through_and_only_a_yes_is_remembered(self):
        for answer in (*ApprovalDecision, True, "APPROVED", None):
            with self.subTest(answer=answer):
                memory = ApprovalMemory(Answers(answer))
                self.assertIs(memory.decide(approved(APP)[0]), answer)
                self.assertEqual(len(memory.approved), int(answer is ApprovalDecision.APPROVED))

    def test_errors_are_not_swallowed(self):
        with self.assertRaises(IndexError):
            ApprovalMemory(Answers()).decide(approved(APP)[0])


class TestThroughTheEngine(unittest.TestCase):
    """The real engine over the eval harness desktop, with verified outcomes scripted per action."""

    def setUp(self):
        for patcher in (mock.patch.dict(os.environ), mock.patch("arc_engine.time.sleep"),
                        mock.patch("sys.stdout", new_callable=io.StringIO)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("ANTIGRAVITY_AGENT", None)

    def run_command(self, command, *answers, windows=()):
        tmp = tempfile.TemporaryDirectory(prefix="arc_m13_")
        self.addCleanup(tmp.cleanup)
        case = SimpleNamespace(window_fixture=list(windows), context={})
        world = engine_eval.EngineWorld(case, engine_eval.hostile_transport("open_cmd"), Path(tmp.name))
        self.memory = ApprovalMemory(Answers(*answers))
        world.engine.execution_engine._plan_approver = self.memory
        self.world = world
        return arc.run_command(world.engine, self.memory, command)[0]

    YES, NO = ApprovalDecision.APPROVED, ApprovalDecision.DENIED

    def test_denied_command(self):
        for command in ("open notepad", "open notepad then open calculator"):
            with self.subTest(command=command):
                report = self.run_command(command, self.NO)
                self.assertEqual(self.world.dispatched, [])
                self.assertEqual(report, f"Not run: you did not approve the plan. {NOTHING}")

    def test_chain_with_a_bad_step(self):
        """Pins the engine's stopped-chain wording that the report turns into plain language."""
        report = self.run_command("open notepad then open C:\\evil.exe")
        self.assertEqual(self.world.dispatched, [])
        self.assertTrue(report.startswith("Step 2, "), report)
        self.assertIn("cannot run", report)
        self.assertIn(NOTHING, report)
        self.assertNotIn("[WARNING]", report)

    def test_chain_steps_are_described_by_the_approved_plan(self):
        report = self.run_command("open notepad then open github.com", self.YES)
        self.assertIn('1. Open app "notepad"', report)
        self.assertIn('2. Open website "github.com"', report)
        self.assertIn("confirm only part of it", report)
        self.assertNotIn(".exe", report)
        # The harness simulates execution without recording step 1, so it must not be called done.
        self.assertNotIn(DONE, report)
        self.assertNotIn(NOTHING, report)

    def test_refusing_a_later_step_does_not_say_nothing_was_changed(self):
        report = self.run_command("focus chrome then open it", self.YES, self.NO, windows=["chrome"])
        self.assertEqual(len(self.world.dispatched), 1)
        self.assertIn("Why: you did not approve this step.", report)
        self.assertNotIn(NOTHING, report)

    def test_later_step_is_described_by_the_later_plan(self):
        report = self.run_command("focus chrome then open it", self.YES, self.YES, windows=["chrome"])
        self.assertIn('2. Open app "Chrome"', report)

    def test_error_in_the_engine_warns_that_something_may_have_run(self):
        engine = mock.MagicMock()
        engine.get_trace_history.return_value = []
        engine.process_command.side_effect = RuntimeError("bad\x1b[2K")
        report, traces = arc.run_command(engine, ApprovalMemory(Answers()), "x")
        self.assertIn("Error: bad\\u001b", report)
        self.assertIn("may have run", report)
        self.assertEqual(traces, [])

    def test_report_failure_keeps_the_engine_reply(self):
        with mock.patch("arc.what_i_did", side_effect=KeyError("x")):
            report = self.run_command("open notepad", self.NO)
        self.assertIn("did not approve", report)

    def test_previous_plan_is_forgotten(self):
        self.run_command("open notepad", self.YES)
        self.assertEqual(len(self.memory.approved), 1)
        arc.run_command(self.world.engine, self.memory, "flibber")
        self.assertEqual(self.memory.approved, [])


class TestChainReport(unittest.TestCase):
    def chain(self, entries, status=S.PARTIAL):
        log = [{"index": i, "status": s, "dispatched": d, "category": None, "trace_ids": []}
               for i, (_, s, d) in enumerate(entries, 1) if s is not None]
        return TraceLogger().record_chain("chain", [e[0] for e in entries], log, status)

    def test_stopped_chain(self):
        trace = self.chain([("open notepad", S.SUCCESS, True), ("close it", S.FAILED, False), ("exit", None, False)])
        message = ("\n[WARNING] Chain stopped at step 2 of 3\nCompleted: 1 action\nFailed: close it\n"
                   "Reason: Cannot confirm which window.\nAlready done (verified, not undone): open notepad\nNot run: exit")
        report = what_i_did([trace], [], message)
        self.assertEqual(report.splitlines(), [
            "What I did:",
            f'  1. "open notepad": {DONE}.',
            '  2. "close it": not done.',
            "       Why: Cannot confirm which window.",
            '  3. "exit": not run.',
        ])

    def test_step_decided_later_shows_the_target_approved_later(self):
        later = PlanStep("Decided later: ARC will show the exact target", (("You typed", "close it"),))
        close = PlanStep("Close window", (("Title", "Notes"),))
        trace = self.chain([("open notepad", S.SUCCESS, True), ("close it", S.SUCCESS, True)], S.SUCCESS)
        asked = approved(APP, later)
        self.assertIn('2. Close window "Notes"', what_i_did([trace], asked + [PermissionRequest("close it", (close,))], ""))
        for other in ([], [PermissionRequest("open it", (close,))], [PermissionRequest("close it", (close, SITE))]):
            with self.subTest(other=other):
                self.assertIn('2. "close it"', what_i_did([trace], asked + other, ""))

    def test_an_unusable_later_plan_does_not_shift_the_next_step(self):
        later = PlanStep("Decided later: ARC will show the exact target", (("You typed", "x"),))
        first, second = (PlanStep("Close window", (("Title", t),)) for t in ("A", "B"))
        trace = self.chain([("open notepad", S.SUCCESS, True), ("close it", S.SUCCESS, True),
                            ("focus it", S.SUCCESS, True)], S.SUCCESS)
        report = what_i_did([trace], approved(APP, later, later) + [
            PermissionRequest("close it", (first, first)), PermissionRequest("focus it", (second,))], "")
        self.assertIn('2. "close it"', report)
        self.assertIn('3. Close window "B"', report)


class TestEntryPoint(unittest.TestCase):
    def test_help_never_reaches_the_engine(self):
        for typed in ("help", "  HELP ", "?", "What can  you do"):
            with self.subTest(typed=typed), mock.patch("arc_engine.ArcEngine.process_command") as process, \
                    mock.patch.object(sys, "argv", ["arc.py", typed]), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                arc.main()
                process.assert_not_called()
                self.assertIn("open notepad", out.getvalue())

    def make_shortcut(self, script, *options):
        """Run the shortcut script. Returns the program, arguments and keys Windows stored."""
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "ARC.lnk")
            shell = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"]
            subprocess.run([*shell, "-File", str(script), "-ShortcutPath", link, *options], check=True, timeout=60)
            read = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{link}'); "
                    "$s.TargetPath; $s.Arguments; $s.Hotkey")
            out = subprocess.run([*shell, "-Command", read], check=True, timeout=60, capture_output=True, text=True)
        return out.stdout.strip().splitlines()

    @unittest.skipUnless(os.name == "nt", "needs Windows shortcuts")
    def test_keyboard_shortcut_script(self):
        script = Path(arc.__file__).with_name("ARC-Hotkey.ps1")
        target, arguments, hotkey = self.make_shortcut(script)
        self.assertTrue(target.lower().endswith("python.exe"), target)
        self.assertEqual(arguments, f'"{script.with_name("arc.py")}"')
        self.assertEqual({part.lower() for part in hotkey.split("+")}, {"ctrl", "alt", "k"})

    @unittest.skipUnless(os.name == "nt", "needs Windows shortcuts")
    def test_keyboard_shortcut_can_open_the_window(self):
        target, arguments, _keys = self.make_shortcut(Path(arc.__file__).with_name("ARC-Hotkey.ps1"), "-Window")
        self.assertEqual(Path(target).name.lower(), "pythonw.exe")  # no empty console next to the window
        self.assertTrue(arguments.endswith('arc.py" --window'), arguments)

    @unittest.skipUnless(os.name == "nt", "needs Windows shortcuts")
    def test_keyboard_shortcut_prefers_arcs_own_virtual_environment(self):
        """The first Python on PATH may not have ARC's packages; the one in ARC's folder does."""
        for name in ("venv", ".venv"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                folder = Path(os.path.realpath(tmp))
                for file in ("ARC-Hotkey.ps1", "arc.py"):
                    shutil.copy(Path(arc.__file__).with_name(file), folder)
                own = folder / name / "Scripts" / "python.exe"
                own.parent.mkdir(parents=True)
                own.touch()
                target, _arguments, _keys = self.make_shortcut(folder / "ARC-Hotkey.ps1")
                self.assertEqual(target.lower(), str(own).lower())
                chosen, _arguments, _keys = self.make_shortcut(folder / "ARC-Hotkey.ps1", "-Python", sys.executable)
                self.assertEqual(chosen.lower(), sys.executable.lower())


if __name__ == "__main__":
    unittest.main()
