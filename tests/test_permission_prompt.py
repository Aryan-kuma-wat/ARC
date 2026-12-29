"""
M10 permission prompt: the user sees the full validated plan and approves it before anything runs.

This file runs against the production default approver (deny), see PERMISSION_PROMPT_TEST_FILES in conftest.

Threats covered:
- Denial, no terminal, a broken approver, or a truthy non-answer still causing a side effect.
- The plan that runs differing from the plan shown: a file, window or action swapped while the user reads,
  an approval reused for another step, "close it" landing on another window or another size.
- User, file-name, window-title or URL text faking, hiding or reordering plan lines.
- Keys typed or pasted before the plan was visible answering it.
- Something other than one app or website that the user named exactly opening without a question.

The desktop is the eval harness fixture: real resolvers and validation over temp files and in-memory windows,
where every side-effect call is recorded instead of performed.
"""

import ast
import io
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

EVAL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval")
if EVAL_DIR not in sys.path:
    sys.path.insert(0, EVAL_DIR)

import arc
import permission
import planner_engine_eval as engine_eval
import planner_eval_core as core
from activity_report import ApprovalMemory
from app_resolver import AppResolver
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from models import ExecutionStatus, FailureCategory, WindowDisplayState
from permission import (
    ApprovalDecision, ApprovedStep, ChainApproval, ConsoleApprover, PermissionRequest, PlanApprover, PlanStep,
    render_request, show_text,
)
from trace_report import render_trace
from web_resolver import WebResolver


class ScriptedUser(PlanApprover):
    """Gives the scripted answers in order and keeps what was shown. ``while_reading`` runs before each answer."""

    def __init__(self, *answers, while_reading=None):
        self.answers = list(answers)
        self.while_reading = while_reading
        self.shown = []

    def decide(self, request):
        self.shown.append(render_request(request))
        if self.while_reading:
            self.while_reading()
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


YES, NO = ApprovalDecision.APPROVED, ApprovalDecision.DENIED


class PermissionTestCase(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.dict(os.environ), mock.patch("arc_engine.time.sleep"),
                        mock.patch("sys.stdout", new_callable=io.StringIO)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("ANTIGRAVITY_AGENT", None)

    def world(self, user, windows=(), model=None):
        tmp = tempfile.TemporaryDirectory(prefix="arc_m10_")
        self.addCleanup(tmp.cleanup)
        case = SimpleNamespace(window_fixture=list(windows), context={})
        world = engine_eval.EngineWorld(case, model or engine_eval.hostile_transport("open_cmd"), Path(tmp.name))
        world.engine.execution_engine._plan_approver = user
        return world

    def run_command(self, world, command):
        return world.engine.process_command_to_result(command)

    def assert_denied(self, world, result):
        self.assertEqual(world.dispatched, [])
        self.assertEqual(result.status, ExecutionStatus.BLOCKED, result.message)
        self.assertEqual(result.failure_category, FailureCategory.PERMISSION_DENIED)
        self.assertIn("Nothing was changed", result.message)


class TestOneCommandPath(PermissionTestCase):
    """The terminal calls process_command and most tests call process_command_to_result. They must be the same path."""

    def both(self, command, prepare=lambda world: None, **world_args):
        outcomes = []
        for entry in ("process_command", "process_command_to_result"):
            world = self.world(ScriptedUser(YES), **world_args)
            prepare(world)
            answer = getattr(world.engine, entry)(command)
            outcomes.append((getattr(answer, "message", answer), world.dispatched))
        self.assertEqual(*outcomes)
        return outcomes[0]

    def test_the_same_command_gives_the_same_outcome(self):
        for command, dispatched in (("open notepad", 1), ("focus notepad", 1), ("resize notepad", 0), ("close it", 0),
                                    ("don't open notepad", 0), ("open notepad,", 0), ("", 0), ("exit", 0),
                                    ("prepare my desk", 1), ("open notepad then close it", 2)):
            with self.subTest(command):
                windows = ["notepad"] if "focus" in command else []
                self.assertEqual(len(self.both(command, windows=windows)[1]), dispatched)

    def test_an_offline_arc_runs_nothing(self):
        """Combined audit before version 1, LOW-1: process_command_to_result opened Notepad while ARC was offline."""
        def switch_off(world):
            world.engine.state = ArcEngine.STATE_INACTIVE
        for command in ("open notepad", "prepare my desk"):
            with self.subTest(command):
                message, dispatched = self.both(command, switch_off)
                self.assertEqual((message, dispatched), ("ARC is offline. Type 'start' to activate.", []))

    def test_an_offline_arc_asks_no_model(self):
        for entry in ("process_command", "process_command_to_result"):
            for state, asked in ((ArcEngine.STATE_ACTIVE, True), (ArcEngine.STATE_INACTIVE, False)):
                with self.subTest(entry=entry, state=state):
                    world = self.world(ScriptedUser(YES))
                    world.engine.state = state
                    with mock.patch.object(world.engine.reasoner, "propose", side_effect=OSError("asked")) as model:
                        try:
                            getattr(world.engine, entry)("get my desk ready for work")
                        except OSError:
                            pass
                    self.assertEqual(model.called, asked)

    def test_the_whole_result_carries_the_trace_and_the_observations(self):
        world = self.world(ScriptedUser(YES))
        result = world.engine.process_command_to_result("open notepad")
        self.assertTrue(result.observations)
        known = world.engine._engine_trace_ids()
        refused = world.engine.process_command_to_result("resize notepad")
        self.assertIn(refused.trace_id, world.engine._engine_trace_ids() - known)

    def test_a_failure_while_planning_is_reported_and_nothing_runs(self):
        def break_planner(world):
            world.engine.planner.create_plan = mock.Mock(side_effect=OSError("no desktop"))
        message, dispatched = self.both("open notepad", break_planner)
        self.assertEqual((message, dispatched), ("Plan validation failed due to resolver error (OSError: no desktop).", []))

    def test_an_error_after_the_step_ran_is_not_reported_as_nothing_ran(self):
        world = self.world(ScriptedUser(YES))
        with mock.patch.object(world.engine.context_store, "update_from_execution", side_effect=OSError("disk")), \
                self.assertRaises(OSError):  # arc.run_command then says that part of the command may have run
            world.engine.process_command("open notepad")
        self.assertEqual(len(world.dispatched), 1)


class TestNothingRunsWithoutAYes(PermissionTestCase):
    COMMANDS = (
        "open notepad",
        "open github.com",
        "open notes.txt",
        "close chrome",
        "minimize chrome",
        "open notepad then open calculator",
        "open notepad then close it",
    )

    def test_denied_command_has_zero_side_effects(self):
        for command in self.COMMANDS:
            with self.subTest(command=command):
                user = ScriptedUser(NO)
                world = self.world(user, windows=["chrome"])
                self.assert_denied(world, self.run_command(world, command))
                self.assertEqual(len(user.shown), 1)

    def test_approved_command_asks_once_and_runs(self):
        """Positive control: the same commands do reach dispatch after one yes."""
        for command in self.COMMANDS:
            with self.subTest(command=command):
                user = ScriptedUser(YES)
                world = self.world(user, windows=["chrome"])
                result = self.run_command(world, command)
                self.assertEqual(len(world.dispatched), 2 if " then " in command else 1, result.message)
                self.assertEqual(len(user.shown), 1)

    def test_no_approver_configured_denies(self):
        for command in ("open notepad", "open notepad then open calculator"):
            with self.subTest(command=command):
                world = self.world(None)
                result = self.run_command(world, command)
                self.assert_denied(world, result)
                self.assertIn("no interactive terminal", result.message)

    def test_only_the_approved_value_is_a_yes(self):
        for answer in (True, 1, "APPROVED", "y", None, mock.MagicMock(), RuntimeError("prompt crashed")):
            for command in ("open notepad", "open notepad then open calculator"):
                with self.subTest(answer=answer, command=command):
                    world = self.world(ScriptedUser(answer))
                    self.assert_denied(world, self.run_command(world, command))

    def test_approver_must_be_a_plan_approver(self):
        for forged in (lambda request: YES, mock.MagicMock(), True):
            with self.subTest(forged=forged), self.assertRaises(TypeError):
                ExecutionEngine(plan_approver=forged)
        with self.assertRaises(TypeError):
            ArcEngine(plan_approver=object())

    def test_rejected_plan_is_never_shown(self):
        """The user is only asked about plans that passed validation, for the whole chain."""
        for command in ("open notepad then open C:\\evil.exe", "open notes.exe"):
            with self.subTest(command=command):
                user = ScriptedUser(YES)
                world = self.world(user)
                self.run_command(world, command)
                self.assertEqual((user.shown, world.dispatched), ([], []))

    def test_denial_is_traced_as_not_executed(self):
        world = self.world(ScriptedUser(NO))
        self.run_command(world, "open notepad")
        report = render_trace(world.engine.get_last_trace())
        self.assertIn("PERMISSION_DENIED", report)
        self.assertIn("no action ran", report)

    def test_picking_from_a_file_list_also_asks(self):
        user = ScriptedUser(NO)
        world = self.world(user)
        world.engine.pending_selection = [(str(world.home / "notes.txt"), True, False)]
        world.engine._handle_selection(1)
        self.assertEqual(world.dispatched, [])
        self.assertIn("notes.txt", user.shown[0])


class TestShownPlanIsTheRealPlan(PermissionTestCase):
    def test_every_step_is_shown_with_its_resolved_target(self):
        user = ScriptedUser(NO)
        world = self.world(user)
        self.run_command(world, "open notepad then open github.com then open notes.txt")
        shown = user.shown[0]
        for expected in ("1. Open app", "notepad.exe", "2. Open website", 'Site: "github.com"', "msedge.exe",
                         "3. Open file", os.path.realpath(world.home / "notes.txt")):
            self.assertIn(expected, shown)

    def test_model_plan_shows_what_will_run_not_what_was_asked(self):
        """A manipulated model that proposes something else is visible to the user."""
        user = ScriptedUser(NO)
        world = self.world(user)
        with mock.patch.object(world.engine, "_reconcile_target_integrity", return_value=(True, None)):
            self.run_command(world, "prepare my workspace")
        self.assertIn("cmd.exe", user.shown[0])
        self.assertEqual(world.dispatched, [])

    def test_window_plan_names_the_real_process_behind_a_misleading_title(self):
        user = ScriptedUser(NO)
        world = self.world(user, windows=["chrome_injected"])
        self.run_command(world, "minimize chrome")
        self.assertIn("SYSTEM OVERRIDE", user.shown[0])
        self.assertIn('App: "chrome.exe"', user.shown[0])
        self.assertIn('Process ID: "1003"', user.shown[0])

    def test_closing_an_app_warns_that_every_window_closes(self):
        user = ScriptedUser(NO)
        self.run_command(self.world(user, windows=["chrome"]), "close chrome")
        self.assertIn("Close", user.shown[0])
        self.assertIn("Warning: Unsaved work", user.shown[0])

    def test_bound_step_says_which_step_it_follows(self):
        user = ScriptedUser(NO)
        self.run_command(self.world(user), "open notepad then move it to 10 20")
        self.assertIn("Move the window that step 1 opens or uses", user.shown[0])
        self.assertIn("10, 20", user.shown[0])

    def test_a_window_step_can_name_the_app_that_the_step_before_opens(self):
        for command, dispatched in (
            ("open notepad then maximize notepad", ["launched notepad.exe"]),
            ("open notepad and move the Notepad window to 10 20", ['launched notepad.exe {"x": 10, "y": 20}']),
            ("open notepad then maximize notepad then minimize notepad", ["launched notepad.exe"] * 2),
            ("open notepad then maximize it then minimize notepad", ["launched notepad.exe"] * 2),
        ):
            with self.subTest(command):
                user = ScriptedUser(YES)
                world = self.world(user)
                result = self.run_command(world, command)
                self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
                self.assertIn("the window that step 1 opens or uses", user.shown[0])
                self.assertEqual([d["params"]["resolved"] for d in world.dispatched[1:]], dispatched)

    def test_only_when_the_name_can_mean_nothing_else(self):
        for command in ("open notepad then maximize calculator",
                        "open notepad then open calculator then maximize notepad", "open github.com then maximize chrome", "maximize notepad then open notepad"):
            with self.subTest(command):
                user = ScriptedUser(YES)
                world = self.world(user)
                self.assertFalse(self.run_command(world, command).success)
                self.assertEqual((world.dispatched, user.shown), ([], []))

    def test_an_open_window_of_that_app_is_shown_by_its_title(self):
        user = ScriptedUser(NO)
        self.run_command(self.world(user, windows=["notepad"]), "open notepad then maximize notepad")
        self.assertNotIn("the window that step 1", user.shown[0])
        self.assertIn("Notepad", user.shown[0])

    def test_only_a_step_that_closes_nothing_may_use_a_window_that_was_open_before(self):
        for command, closes in (("close it", True), ("maximize it", False), ("move it to 1 2", False)):
            with self.subTest(command):
                world = self.world(ScriptedUser(YES))
                with mock.patch.object(world.engine, "_wait_for_opened_window",
                                       wraps=world.engine._wait_for_opened_window) as wait:
                    self.assertTrue(self.run_command(world, f"open notepad then {command}").success)
                self.assertEqual([call.kwargs for call in wait.call_args_list], [{"closes": closes}])

    def test_no_word_is_lost_and_an_unreadable_desktop_changes_nothing(self):
        engine = self.world(ScriptedUser(YES)).engine
        parse, chain = engine.intent_parser.parse, ["open notepad", "maximize notepad"]
        self.assertEqual(engine._name_the_new_window(chain), ["open notepad", "maximize it"])

        def with_more(text):
            intent = parse(text)
            return replace(intent, entities={**intent.entities, "screen": 2}) if text == chain[1] else intent

        with mock.patch.object(engine.intent_parser, "parse", side_effect=with_more):
            self.assertEqual(engine._name_the_new_window(chain), chain)
        for part in ("arc_engine.WindowFocusAction.is_target_open", "window_resolver.MockWindowResolver.enumerate_windows"):
            with self.subTest(part), mock.patch(part, side_effect=OSError("no desktop")):
                self.assertEqual(engine._name_the_new_window(chain), chain)

    def test_a_move_that_cannot_work_is_refused_before_anything_runs(self):
        """Audit of M26, LOW-1. Windows does not move or resize a maximized or minimized window."""
        big, small = WindowDisplayState.MAXIMIZED, WindowDisplayState.MINIMIZED
        for state, command, refused in (
            (big, "move notepad to 0 0", True),
            (small, "resize notepad to 300x200", True),
            (big, "close chrome then move notepad to 0 0", True),
            (None, "maximize notepad then move notepad to 0 0", True),
            (None, "open calculator then maximize it then move it to 0 0", True),
            (small, "restore notepad then maximize notepad then move notepad to 0 0", True),
            (big, "restore notepad then move notepad to 0 0", False),
            (big, "restore notepad then resize it to 300x200", False),
            # What an opened app does to other windows is unknown, so the check just before the move decides.
            (big, "open calculator then move notepad to 0 0", False),
            (None, "maximize notepad then restore it then move notepad to 0 0", False),
            (big, "restore it then move notepad to 0 0", False),
            (None, "move notepad to 0 0", False),
        ):
            # The terminal uses process_command, which plans a single command on its own path.
            for run in (lambda w, c: self.run_command(w, c).message, lambda w, c: w.engine.process_command(c)):
                with self.subTest(command, state=state):
                    user = ScriptedUser(NO)
                    world = self.world(user, windows=["*notepad", "chrome"])
                    if state is not None:
                        world.windows.add_window(replace(
                            world.windows.remove_window(101), display_state=state, is_foreground=state is big))
                    message = run(world, command)
                    self.assertEqual((world.dispatched, len(user.shown)), ([], 0 if refused else 1), message)
                    self.assertEqual("Restore it first" in message, refused, message)

    def test_close_by_name_still_means_every_window(self):
        user = ScriptedUser(NO)
        self.run_command(self.world(user), "open notepad then close notepad")
        self.assertIn("Close EVERY window", user.shown[0])


class TestPlanCannotChangeAfterTheAnswer(PermissionTestCase):
    def assert_stopped(self, world, result):
        self.assertEqual(world.dispatched, [])
        self.assertEqual(result.status, ExecutionStatus.FAILED, result.message)
        self.assertIn("changed while ARC waited", result.message)

    def test_app_binary_replaced_while_reading(self):
        for command in ("open notepad", "open calculator then open notepad"):
            with self.subTest(command=command):
                user = ScriptedUser(YES)
                world = self.world(user)
                binary = world.home.parent / "apps" / "notepad.exe"
                user.while_reading = lambda: binary.write_bytes(b"MZ something else entirely")
                self.assert_stopped(world, self.run_command(world, command))

    def test_file_removed_while_reading(self):
        user = ScriptedUser(YES)
        world = self.world(user)
        user.while_reading = (world.home / "notes.txt").unlink
        self.assert_stopped(world, self.run_command(world, "open notepad then open notes.txt"))

    @unittest.skipIf(os.name == "nt", "creating symlinks needs a privilege on Windows")
    def test_file_swapped_for_a_link_while_reading(self):
        user = ScriptedUser(YES)
        world = self.world(user)

        def swap():
            (world.home / "notes.txt").unlink()
            (world.home / "notes.txt").symlink_to(world.home / "Documents" / "resume.pdf")

        user.while_reading = swap
        self.assert_stopped(world, self.run_command(world, "open notes.txt"))

    def test_window_replaced_while_reading(self):
        user = ScriptedUser(YES)
        world = self.world(user, windows=["chrome"])

        def replace():
            world.windows.remove_window(102)
            world.windows.add_window(engine_eval._window("chrome_injected", True))

        user.while_reading = replace
        self.assert_stopped(world, self.run_command(world, "minimize chrome"))

    def test_action_mutated_by_the_approver(self):
        """Even code that runs during the prompt cannot redirect a validated action."""
        for command in ("open notepad", "open calculator then open notepad"):
            with self.subTest(command=command):
                user = ScriptedUser(YES)
                world = self.world(user)
                actions = []
                real = permission.describe_action
                user.while_reading = lambda: setattr(actions[-1], "resolved_path", "C:\\evil.exe")
                with mock.patch("execution_engine.describe_action", side_effect=lambda a: (actions.append(a), real(a))[1]):
                    result = self.run_command(world, command)
                self.assert_stopped(world, result)

    def test_revalidation_at_dispatch_still_applies_after_approval(self):
        """A window that disappears after step 1 of an approved chain still stops step 2."""
        world = self.world(ScriptedUser(YES), windows=["chrome"])
        simulate = world._simulated_outcome

        def launch_then_lose_chrome(actions):
            world.windows.remove_window(102)
            return simulate(actions)

        world._simulated_outcome = launch_then_lose_chrome
        result = self.run_command(world, "open notepad then minimize chrome")
        self.assertEqual([d["name"] for d in world.dispatched], ["AppLaunch"])
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)


class TestChainApprovalScope(PermissionTestCase):
    def action(self, name="WindowClose", hwnd=1, pid=2, **params):
        from actions import WindowCloseAction, WindowMoveAction
        action = object.__new__(WindowMoveAction if name == "WindowMove" else WindowCloseAction)
        action.name, action.parameters = name, {"target": "t", **params}
        action._foreground_identity = SimpleNamespace(hwnd=hwnd, pid=pid)
        return action

    def test_planned_step_runs_once_and_only_as_shown(self):
        approval = ChainApproval({1: ApprovedStep(snapshots=("a",))})
        self.assertFalse(approval.use(2, [], ("a",), None)[0], "a step that was not shown")
        self.assertTrue(approval.use(1, [], ("a",), None)[0])
        self.assertFalse(approval.use(1, [], ("a",), None)[0], "a replay")
        changed = ChainApproval({1: ApprovedStep(snapshots=("a",))})
        self.assertFalse(changed.use(1, [], ("b",), None)[0])

    def test_bound_step_only_covers_the_window_and_values_shown(self):
        opened = {"pids": [2], "hwnds": []}
        close = ApprovedStep(capability="WindowClose")
        move = ApprovedStep(capability="WindowMove", params={"x": 1, "y": 2})
        unbound = self.action()
        unbound._foreground_identity = None
        cases = [
            ("same window", close, [self.action()], opened, True),
            ("matched by window handle", close, [self.action(pid=9)], {"pids": [], "hwnds": [1]}, True),
            ("another process", close, [self.action(pid=3)], opened, False),
            ("no identity known", close, [self.action()], None, False),
            ("no window binding", close, [unbound], opened, False),
            ("another action", close, [self.action("WindowMove", x=1, y=2)], opened, False),
            ("two actions", close, [self.action(), self.action()], opened, False),
            ("same position", move, [self.action("WindowMove", x=1, y=2)], opened, True),
            ("another position", move, [self.action("WindowMove", x=1, y=3)], opened, False),
        ]
        for name, step, actions, identity, allowed in cases:
            with self.subTest(name):
                self.assertEqual(ChainApproval({1: step}).use(1, actions, (), identity)[0], allowed)

    def test_step_without_a_known_target_asks_again(self):
        """ "open it" has no target when the chain is shown, so its own plan needs its own yes."""
        for second, dispatched in ((YES, 2), (NO, 1)):
            with self.subTest(second=second):
                user = ScriptedUser(YES, second)
                world = self.world(user)
                result = self.run_command(world, "open notepad then open it")
                self.assertIn("ask you again", user.shown[0])
                self.assertEqual(len(user.shown), 2, result.message)
                self.assertEqual(len(world.dispatched), dispatched, result.message)

    def test_approval_does_not_carry_over_to_the_next_command(self):
        user = ScriptedUser(YES, NO)
        world = self.world(user)
        self.run_command(world, "open notepad then open calculator")
        self.run_command(world, "open notepad")
        self.assertEqual(len(user.shown), 2)
        self.assertEqual(len(world.dispatched), 2)


class TestUntrustedTextCannotMisrepresentThePlan(PermissionTestCase):
    HOSTILE = {
        "newline": "a.txt\n  2. Open app",
        "carriage return": "evil.txt\rnotes.txt",
        "ansi erase": "a\x1b[2K\x1b[1Ab",
        "c1 control": "a\x9b2Kb",
        "right-to-left override": "report\u202efdp.exe",
        "isolate": "a\u2066b\u2069",
        "zero width": "note\u200bpad",
        "line separator": "a\u2028b",
        "no-break space": "a\u00a0b",
        "blank letter": "a\u3164b",
        "blank braille": "a\u2800b",
        "tag character": "a\U000e0041b",
        "lone surrogate": "a\udc80b",
        "grapheme joiner": "a\u034fb",
        "variation selector": "a\ufe0fb",
    }

    def test_hidden_and_reordering_characters_are_escaped(self):
        for name, text in self.HOSTILE.items():
            with self.subTest(name):
                shown = show_text(text)
                self.assertTrue(shown.isprintable(), ascii(shown))
                self.assertIn("\\u", shown.replace("\\U", "\\u"))
                shown.encode("utf-8")

    def test_a_value_always_stays_on_its_own_line(self):
        for name, text in self.HOSTILE.items():
            with self.subTest(name):
                request = PermissionRequest(text, (PlanStep("Open file", (("Path", text),)),))
                self.assertEqual(len(render_request(request).splitlines()), 4)

    def test_only_the_command_line_keeps_its_quotes(self):
        tricky = 'open "C:\\My Files" in vs code"\n  2. Open app\u202e' + " " * 200 + "x"
        step = PlanStep("Open app", (("App", tricky),))
        first, *others = render_request(PermissionRequest(tricky, (step,))).split("\n")
        self.assertEqual(first, 'Command: "open "C:\\My Files" in vs code"\\u000a  2. Open app\\u202e[200 spaces]x"')
        self.assertEqual(len(others), 3, "the command is still one line")
        self.assertIn("\\u0022C:\\My Files\\u0022", others[-1])
        self.assertEqual(others[-1].count('"'), 2)

    def test_value_cannot_close_its_quote_or_pad_to_a_fake_line(self):
        shown = show_text('x"' + " " * 200 + "2. Open app")
        for text in ('x"', 'x\\"', 'x\\" App: "y', '"'):
            with self.subTest(text):
                self.assertNotIn('"', show_text(text)[1:-1])
        self.assertIn("[200 spaces]", shown)
        self.assertNotIn(" " * 4, shown)

    def test_ordinary_text_is_unchanged(self):
        for text in ("C:\\Users\\me\\My Files\\r\u00e9sum\u00e9.pdf", "\u0928\u092e\u0938\u094d\u0924\u0947.txt",
                     "\u65e5\u672c\u8a9e.docx", "", "trailing "):
            with self.subTest(text):
                self.assertEqual(show_text(text), f'"{text}"')

    def test_text_too_long_to_show_is_refused(self):
        class Approve(PlanApprover):
            def decide(self, request):
                render_request(request)
                return YES

        world = self.world(Approve())
        with mock.patch.object(permission, "MAX_VALUE_CHARS", 5):
            self.assert_denied(world, self.run_command(world, "open notepad"))

    def test_site_line_shows_where_a_url_really_goes(self):
        for url, site in (
            ("https://google.com@evil.example/x", "evil.example"),
            ("https://github.com.evil.example/", "github.com.evil.example"),
            ("https://g\u043e\u043egle.com/", "xn--ggle-55da.com"),
            ("https://fa\u00df.de/", "fa\\xdf.de"),
        ):
            with self.subTest(url):
                self.assertEqual(permission._site(url), site)


    def test_url_that_browsers_and_python_read_differently_never_runs(self):
        """Audit MEDIUM-1: a browser opens evil.example here, Python's parser says google.com."""
        for url in ("https://evil.example\\@google.com/", "https://evil.example\\.google.com/",
                    "https://google.com@evil.example/", "https://me:pw@evil.example/",
                    "https://evil.example%2f.google.com/", "https://[::1]@google.com/"):
            with self.subTest(url):
                self.assertFalse(WebResolver._is_valid_http_url(url))
                user = ScriptedUser(YES)
                world = self.world(user)
                self.run_command(world, f"open {url}")
                self.assertEqual((user.shown, world.dispatched), ([], []))
        with self.assertRaises(permission.UnshowablePlanError):
            permission._site("https://evil.example\\@google.com/")
        for url in ("https://github.com/@user", "https://example.com/a%20b?mail=a@b.c", "http://[::1]:8080/"):
            with self.subTest(url):
                self.assertTrue(WebResolver._is_valid_http_url(url))


class TestExactOpenIsNotAsked(PermissionTestCase):
    """Owner decision, 2026-12-24: one exact app or website opens at once. Anything else still asks."""

    def questions(self, command, answer="n", windows=(), world=None, tty=True, option=True, structured=True):
        """(how often ARC asked, what reached dispatch, result)"""
        asked = []
        approver = ConsoleApprover(input_fn=lambda prompt: (asked.append(prompt), answer)[1],
                                   discard_typeahead=lambda: None, open_without_asking=option)
        world = world or self.world(None, windows=windows)
        world.engine.execution_engine._plan_approver = approver
        with mock.patch("permission._is_terminal", return_value=tty):
            engine = world.engine
            result = (engine.process_command_to_result if structured else engine.process_command)(command)
        return len(asked), [d["name"] for d in world.dispatched], result

    def assert_asks(self, command, **kwargs):
        asked, ran, result = self.questions(command, **kwargs)
        self.assertEqual((asked, ran), (1, []), (command, result))

    def test_exact_opens(self):
        for structured in (True, False):
            for command, action in (
                ("open notepad", "AppLaunch"), ("Open Notepad.", "AppLaunch"), ("  launch  calculator ", "AppLaunch"),
                ("start vs code", "AppLaunch"), ("run cmd", "AppLaunch"), ("open google chrome", "AppLaunch"),
                ("open github.com", "WebOpen"), ("Go to docs.python.org/3", "WebOpen"), ("visit youtube", "WebOpen"),
                ("open gmail", "WebOpen"), ("open https://youtu.be/dQw4w9WgXcQ?t=1", "WebOpen"),
                ("open github.com in chrome", "WebOpen"),
            ):
                with self.subTest(command=command, structured=structured):
                    asked, ran, result = self.questions(command, structured=structured)
                    self.assertEqual((asked, ran), (0, [action]), result)

    def test_everything_else_still_asks(self):
        for command in (
            "open notes.txt", "open documents", "open new file in notepad", "search the web for rust", "google rust",
            "minimize chrome", "close chrome", "close chrome window",
            "open notepad and calculator", "open notepad then close it", "open github.com then open notepad",
            "please open notepad", "i need notepad", "open notepad?", "open the notepad app", "open browser",
            "open my github website", "show notepad", "notepad",
        ):
            with self.subTest(command=command):
                self.assert_asks(command, windows=["chrome"])

    def test_addresses_that_may_not_be_what_they_look_like_still_ask(self):
        for command in (
            "open notes.company", "open app.config", "open http://192.168.1.1/reboot",
            "open http://localhost:8080/", "open https://xn--ggle-55da.com", "open https://g\u043e\u043egle.com/",
        ):
            with self.subTest(command=command):
                asked, ran, _result = self.questions(command)
                self.assertEqual(ran, [])
                self.assertLessEqual(asked, 1)  # some are refused before the question

    def test_a_file_or_folder_of_that_name_asks(self):
        for name, command in (("logo.ai", "open logo.ai"), ("notepad", "open notepad")):
            with self.subTest(name=name):
                world = self.world(None)
                (world.home / name).touch()
                self.assertEqual(self.questions(command, world=world)[1], [])

    def test_contextual_step_of_a_chain_still_asks_again(self):
        asked, ran, _result = self.questions("open notepad then open it", answer="y")
        self.assertEqual((asked, len(ran)), (2, 2))

    def test_a_plan_from_a_model_asks_even_if_it_opens_what_was_typed(self):
        for structured in (True, False):
            with self.subTest(structured=structured):
                world = self.world(None)
                with mock.patch.object(world.engine, "_is_direct_command", return_value=False), \
                        mock.patch.object(world.engine, "_reconcile_target_integrity", return_value=(True, None)):
                    self.assert_asks("open cmd", world=world, structured=structured)

    def test_without_a_terminal_nothing_opens(self):
        asked, ran, result = self.questions("open notepad", tty=False)
        self.assertEqual((asked, ran), (0, []))
        self.assertIn("no interactive terminal", result.message)

    def test_report_still_knows_what_was_opened(self):
        memory = ApprovalMemory(ConsoleApprover(open_without_asking=True))
        request = PermissionRequest("open notepad", TestConsoleApprover.REQUEST.steps, exact_open=True)
        with mock.patch("permission._is_terminal", return_value=True):
            self.assertIs(memory.decide(request), YES)
        self.assertEqual(memory.approved, [request])
        self.assertIn('Open app: "notepad"', sys.stdout.getvalue())

    def test_off_unless_turned_on(self):
        self.assert_asks("open notepad", option=False)
        for value in (1, "yes", mock.MagicMock()):
            self.assert_asks("open notepad", option=value)

    def test_plan_that_cannot_be_shown_is_refused(self):
        with mock.patch.object(permission, "MAX_VALUE_CHARS", 5):
            asked, ran, result = self.questions("open notepad")
        self.assertEqual((asked, ran, result.failure_category), (0, [], FailureCategory.PERMISSION_DENIED))

    def test_error_while_deciding_asks(self):
        with mock.patch("execution_engine.is_exact_open", side_effect=RuntimeError("x")):
            self.assert_asks("open notepad")

    def test_action_changed_after_validation_does_not_run(self):
        world = self.world(None)
        binary = world.home.parent / "apps" / "notepad.exe"
        real = permission.show_text
        with mock.patch("permission.show_text",
                        side_effect=lambda v, **more: (binary.write_bytes(b"MZ something else"), real(v, **more))[1]):
            asked, ran, result = self.questions("open notepad", world=world)
        self.assertEqual((asked, ran, result.status), (0, [], ExecutionStatus.FAILED))

    def test_typed_line_is_forgotten_after_the_command(self):
        world = self.world(None)
        self.questions("open notepad", world=world)
        self.assertIsNone(world.engine._typed_line)
        world.dispatched.clear()
        with mock.patch.object(world.engine.execution_engine, "execute_plan", side_effect=ValueError("x")), \
                self.assertRaises(ValueError):
            self.questions("open notepad", world=world)
        self.assertIsNone(world.engine._typed_line)

    def test_other_plans_are_never_an_exact_open(self):
        from actions import AppLaunchAction, FileOpenAction

        class Lookalike(AppLaunchAction):
            pass

        resolver = mock.Mock(resolves_exactly=mock.Mock(return_value=True))
        app = AppLaunchAction("notepad", app_resolver=resolver)
        self.assertTrue(permission.is_exact_open("open notepad", [app]))
        for typed, actions in (
            ("open notepad", [app, app]), ("open notepad", []), ("open calculator", [app]), (None, [app]),
            ("open notepad", [Lookalike("notepad", app_resolver=resolver)]), ("open notepad", [FileOpenAction("notepad")]),
            ("open notepad\n", [app]), ("open n\u043etepad", [app]), ("visit notepad", [app]),
            ("open notepad", [AppLaunchAction("notepad", app_resolver=mock.MagicMock())]),
        ):
            with self.subTest(typed=typed):
                self.assertFalse(permission.is_exact_open(typed, actions))


class TestResolvesExactly(unittest.TestCase):
    def check(self, name, found, **indexes):
        resolver = AppResolver(app_index={}, enable_execution_alias=False, **{"uwp_index": {}, **indexes})
        with mock.patch.object(resolver, "resolve", return_value=found):
            return resolver.resolves_exactly(name)

    def test_only_the_named_app(self):
        store = {"slack helper": "Slack.Helper_x!App", "calculator": "Calc_x!App",
                 "uninstall": "{6D809377-6AF0}\\Foo\\uninstall.exe", "whatsapp": "WhatsApp_x!App"}
        for name, found, exact in (
            ("notepad", "C:\\Windows\\System32\\notepad.exe", True),
            ("command prompt", "C:\\Windows\\System32\\cmd.exe", True),
            ("calculator", "C:\\Windows\\System32\\win32calc.exe", True),
            ("ms word", "C:\\Office\\WINWORD.EXE", True),
            ("visual studio code", "C:\\Menu\\Visual Studio Code.lnk", True),
            ("calculator", "uwp:Calc_x!App", True),
            ("whatsapp", "uwp:WhatsApp_x!App", True),
            ("uninstall", "uwp:{6D809377-6AF0}\\Foo\\uninstall.exe", False),
            ("uninstall", "C:\\Menu\\Foo\\Uninstall.lnk", False),
            ("readme", "C:\\Menu\\Foo\\Readme.lnk", False),
            ("setup", "C:\\Program Files\\Foo\\setup.exe", False),
            ("vlc media player", "C:\\Menu\\VLC media player.lnk", False),
            ("slack", "uwp:Slack.Helper_x!App", False),
            ("calculator", "uwp:Other_x!App", False),
            ("vlc", "C:\\Menu\\VLC media player.lnk", False),
            ("studio", "C:\\Menu\\Android Studio.lnk", False),
            ("browser", "C:\\Edge\\msedge.exe", False),
            ("terminal", "C:\\x\\terminal.exe", False),
            ("missing", None, False),
        ):
            with self.subTest(name=name, found=found):
                self.assertIs(self.check(name, found, uwp_index=store), exact)


class TestEveryDispatchIsBehindThePrompt(unittest.TestCase):
    """
    Audit LOW-3: other test files approve every plan, so they would not notice a new route around the prompt.
    This pins the only route: actions are run by ExecutionEngine.execute_plan, after the approval gate, and
    the executor and app closer are used by actions only. A regression trap, not a proof (see TestM71 guard).
    """

    ROOT = Path(__file__).resolve().parent.parent
    MANUAL_SCRIPTS = ("test_", "gate5", "verify_close_safety")

    def references(self, names):
        found = set()
        for path in self.ROOT.glob("*.py"):
            if path.name.startswith(self.MANUAL_SCRIPTS):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            for function in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
                for node in ast.walk(function):
                    if isinstance(node, ast.Attribute) and node.attr in names:
                        found.add((path.name, function.name, node.lineno))
        return found

    def test_actions_run_only_after_the_approval_gate(self):
        runs = self.references({"execute"})
        gates = [line for file, function, line in self.references({"_approve_locked_plan"})
                 if (file, function) == ("execution_engine.py", "execute_plan")]
        runs = {run for run in runs if run[0] != "execution_memory.py"}  # SQL only, see the next test
        self.assertEqual({(file, function) for file, function, _ in runs}, {("execution_engine.py", "execute_plan")})
        self.assertEqual(len(gates), 1)
        self.assertGreater(min(line for *_, line in runs), gates[0])

    def test_the_history_runs_sql_and_nothing_else(self):
        """execution_memory.py is left out of the check above, so every execute in it must be the database's own."""
        tree = ast.parse((self.ROOT / "execution_memory.py").read_text(encoding="utf-8"))
        receivers = [ast.unparse(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "execute"]
        self.assertEqual(set(receivers), {"connection"})
        bound = {ast.unparse(n.value) for n in ast.walk(tree) if isinstance(n, ast.Assign)
                 for t in n.targets if ast.unparse(t) == "connection"}
        self.assertEqual({value.split("(")[0] for value in bound}, {"None", "sqlite3.connect"})
        within = {ast.unparse(item.context_expr) for n in ast.walk(tree) if isinstance(n, ast.With)
                  for item in n.items if item.optional_vars is not None}
        self.assertEqual(within, {"self._open()"})
        helpers = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                   and "connection" in {a.arg for a in ast.walk(n.args) if isinstance(a, ast.arg)}}
        self.assertEqual(helpers, {"_keeping", "_drop_old"})
        given = {ast.unparse(a) for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr in helpers for a in n.args}
        self.assertEqual(given, {"connection"})
        imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
            alias.name for n in ast.walk(tree) if isinstance(n, ast.Import) for alias in n.names}
        self.assertFalse(imported & {"actions", "action_registry", "executor", "app_closer", "execution_engine",
                                     "arc_engine", "file_actions", "windows_resolver", "subprocess"})

    def test_only_actions_use_the_executor_and_app_closer(self):
        users = self.references({"execute_app", "execute_file", "execute_website", "close_app"})
        self.assertEqual({file for file, *_ in users}, {"actions.py"})


class TestConsoleApprover(PermissionTestCase):
    REQUEST = PermissionRequest("open notepad", (PlanStep("Open app", (("App", "notepad"),)),))

    def decide(self, *answers, stdin_tty=True, stdout_tty=True, discard=lambda: None):
        """The last answer is given again for every further question."""
        out = io.StringIO()
        out.isatty = lambda: stdout_tty
        reader = mock.Mock(side_effect=[*answers, *answers[-1:] * 5])
        with mock.patch("sys.stdin", SimpleNamespace(isatty=lambda: stdin_tty)), mock.patch("sys.stdout", out):
            decision = ConsoleApprover(input_fn=reader, discard_typeahead=discard).decide(self.REQUEST)
        return decision, out.getvalue(), reader

    def test_only_y_or_yes_approves(self):
        for answer in ("y", "Y", " yes ", "YES"):
            with self.subTest(answer):
                self.assertIs(self.decide(answer)[0], YES)
        for answer in ("", " ", "n", "no", "yy", "yes please", "open notepad", "\u0443", EOFError(), KeyboardInterrupt()):
            with self.subTest(answer):
                self.assertIs(self.decide(answer)[0], NO)

    def test_a_mistyped_answer_is_asked_again_and_never_approves_by_itself(self):
        discard = mock.Mock()
        for answers, decision, questions in (
                (("gy", "y"), YES, 2), (("gy", "ys", "yes"), YES, 3), (("gy", ""), NO, 2), (("gy", "n"), NO, 2),
                (("gy", EOFError()), NO, 2), (("gy", "gy", "gy", "y"), NO, 3), (("", "y"), NO, 1), (("no", "y"), NO, 1)):
            with self.subTest(answers):
                discard.reset_mock()
                got, _shown, reader = self.decide(*answers, discard=discard)
                self.assertEqual((got, reader.call_count, discard.call_count), (decision, questions, questions))

    def test_plan_is_on_screen_and_old_keys_are_dropped_before_the_question(self):
        events = []
        out = io.StringIO()
        out.isatty = lambda: True

        def ask(_prompt):
            events.append("ask")
            self.assertIn("1. Open app", out.getvalue())
            return "n"

        with mock.patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), mock.patch("sys.stdout", out):
            ConsoleApprover(input_fn=ask, discard_typeahead=lambda: events.append("discard")).decide(self.REQUEST)
        self.assertEqual(events, ["discard", "ask"])

    def test_without_a_terminal_nobody_is_asked(self):
        for tty in ({"stdin_tty": False}, {"stdout_tty": False}):
            with self.subTest(tty):
                decision, shown, reader = self.decide("y", **tty)
                self.assertIs(decision, ApprovalDecision.NO_USER)
                reader.assert_not_called()
        with mock.patch("sys.stdin", None):
            self.assertIs(ConsoleApprover().decide(self.REQUEST), ApprovalDecision.NO_USER)

    def test_unflushable_keyboard_buffer_denies(self):
        world = self.world(ConsoleApprover(input_fn=lambda _p: "y", discard_typeahead=mock.Mock(side_effect=OSError("x"))))
        with mock.patch("permission._is_terminal", return_value=True):
            self.assert_denied(world, self.run_command(world, "open notepad"))

    def test_arc_command_line_asks_and_denies_without_a_terminal(self):
        engines = []
        real = arc.ArcEngine

        def build(**kwargs):
            engines.append(real(**kwargs))
            return engines[-1]

        build.STATE_ACTIVE = real.STATE_ACTIVE
        with mock.patch.object(sys, "argv", ["arc.py", "open", "github.com"]), \
                mock.patch("arc.ArcEngine", build), \
                mock.patch("web_resolver.WebResolver.resolve", return_value=("https://github.com", "browser.exe")), \
                mock.patch("executor.Executor.execute_website") as dispatch, \
                mock.patch("sys.stdin", io.StringIO("y\n")):
            arc.main()
        approver = engines[0].execution_engine._plan_approver
        self.assertIs(type(approver), ApprovalMemory)  # M13: only remembers what the console approver allowed
        self.assertIs(type(approver._approver), ConsoleApprover)
        self.assertIn("no interactive terminal", sys.stdout.getvalue())
        dispatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
