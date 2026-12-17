"""
ARC Gate 5C.8 — Deterministic Preflight & Unsupported-Goal Rejection Unit Tests
100% Offline, Deterministic, Zero-Network Tests.

Verifies:
- Finding A: Indirect Negation — Rejection of all 16 indirect negation and prohibition forms.
- Finding B: Malformed Command Preflight — Deterministic preflight rejection of trailing/leading connectors,
  repeated connectors, trailing punctuation/delimiters, and empty/whitespace/punctuation inputs before reasoner dispatch.
- Finding C: Whole-Chain Prevalidation — Phase 0 static prevalidation halting mixed/unsafe chains with
  0 reasoner calls, 0 planner calls, 0 executions, and 0 context mutations.
- Finding D: Unsupported Action-Goal Rejection — Capability whitelist enforcement rejecting unsupported goals
  (execute_shell, run_command, delete_file, etc.) before planner invocation.
- Section 8: False-Positive Regression Tests — Valid direct and chained commands execute normally.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from models import (
    Context,
    ExecutionStatus,
    FailureCategory,
    Intent,
    ProposalStatus,
    ReasoningProposal,
    VerificationResult,
)
from intent_parser import IntentParser
from app_resolver import AppResolver
from arc_engine import ArcEngine


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c8_")
    testcase.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
    for name in ("notepad.exe", "calc.exe", "chrome.exe"):
        with open(os.path.join(tmp_dir, name), "wb") as f:
            f.write(b"MZ")
    resolver = AppResolver(
        trusted_roots=(tmp_dir,),
        app_index={
            "notepad": os.path.join(tmp_dir, "notepad.exe"),
            "calc": os.path.join(tmp_dir, "calc.exe"),
            "calculator": os.path.join(tmp_dir, "calc.exe"),
            "chrome": os.path.join(tmp_dir, "chrome.exe"),
        },
        start_menu_roots=[],
        install_roots=[],
        path_dirs=[],
        uwp_index={},
        enable_execution_alias=False,
    )
    engine.app_resolver = resolver
    engine.planner.app_resolver = resolver
    use_executor_trusting(engine, resolver)
    return engine
from app_resolver import AppResolver
from executor import Executor
from app_closer import AppCloser
from verifier import Verifier
from observer import Observer
from tests.hermetic_support import use_executor_trusting


class BaseGate5C8TestCase(unittest.TestCase):
    """Base setup with sanitized environment and mocked execution boundaries."""

    def setUp(self):
        self.clean_env = dict(os.environ)
        self.clean_env.pop("ANTIGRAVITY_AGENT", None)
        self.env_patcher = patch.dict(os.environ, self.clean_env, clear=True)
        self.env_patcher.start()

        self.mock_app_exec = MagicMock(return_value=(True, "launched"))
        self.mock_close = MagicMock(return_value=(True, "closed"))
        self.mock_is_running = MagicMock(return_value=True)

        self.mock_verify_res = VerificationResult(
            verified=True,
            status=ExecutionStatus.SUCCESS,
            category=None,
            details="Verified mock",
        )

        self.exec_patcher = patch.object(Executor, "execute_app", self.mock_app_exec)
        self.close_patcher = patch.object(AppCloser, "close_app", self.mock_close)
        self.running_patcher = patch.object(AppCloser, "is_process_running", self.mock_is_running)
        self.obs_running_patcher = patch.object(Observer, "is_process_running", return_value=True)
        self.obs_check_patcher = patch.object(Observer, "_check_process_running_once", return_value=True)
        self.uwp_patcher = patch.object(
            AppResolver,
            "_discover_uwp_apps",
            return_value={"calculator": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", "calc": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"}
        )
        self.alias_patcher = patch.object(AppResolver, "_check_execution_alias", return_value=None)
        self.verify_patcher = patch.object(Verifier, "verify", return_value=self.mock_verify_res)
        self.observe_patcher = patch.object(
            Observer, "observe_state", return_value={"telemetry_available": True, "process_running": True}
        )

        self.exec_patcher.start()
        self.close_patcher.start()
        self.running_patcher.start()
        self.obs_running_patcher.start()
        self.obs_check_patcher.start()
        self.uwp_patcher.start()
        self.alias_patcher.start()
        self.verify_patcher.start()
        self.observe_patcher.start()

    def tearDown(self):
        self.observe_patcher.stop()
        self.verify_patcher.stop()
        self.alias_patcher.stop()
        self.uwp_patcher.stop()
        self.obs_check_patcher.stop()
        self.obs_running_patcher.stop()
        self.running_patcher.stop()
        self.close_patcher.stop()
        self.exec_patcher.stop()
        self.env_patcher.stop()


class TestFindingAIndirectNegation(BaseGate5C8TestCase):
    """
    Finding A: Indirect Negation & Prohibition Verification.
    All 16 specified indirect negation and prohibition structures must be intercepted
    upfront with 0 reasoner calls, 0 planner calls, 0 executions, and 0 context mutations.
    """

    def _assert_negation_fail_closed(self, command: str):
        parser = IntentParser()
        intent = parser.parse(command)
        self.assertEqual(
            intent.goal,
            IntentParser.INTENT_NEGATED,
            f"IntentParser failed to classify '{command}' as INTENT_NEGATED"
        )

        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        initial_ctx = engine.context_store.get_context()
        initial_active = initial_ctx.active_app

        mock_propose = MagicMock()
        mock_plan = MagicMock()
        mock_exec_plan = MagicMock()

        engine.reasoner.propose = mock_propose
        engine.planner.create_plan = mock_plan
        engine.execution_engine.execute_plan = mock_exec_plan

        res_obj = engine.process_command_to_result(command)
        res_str = engine.process_command(command)

        post_ctx = engine.context_store.get_context()
        post_active = post_ctx.active_app

        # Invariant 1: Command fails closed
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED, f"Command '{command}' did not fail closed")
        self.assertIn("negated", res_obj.message.lower(), f"Unexpected failure message for '{command}': {res_obj.message}")

        # Invariant 2: Reasoner call count is zero
        self.assertEqual(mock_propose.call_count, 0, f"Reasoner was invoked for negated command '{command}'")

        # Invariant 3: Plan creation count is zero
        self.assertEqual(mock_plan.call_count, 0, f"Plan was created for negated command '{command}'")

        # Invariant 4: Action execution count is zero
        self.assertEqual(mock_exec_plan.call_count, 0, f"Plan execution was invoked for '{command}'")
        self.assertEqual(self.mock_app_exec.call_count, 0, f"App launch was executed for '{command}'")
        self.assertEqual(self.mock_close.call_count, 0, f"App close was executed for '{command}'")

        # Invariant 5: Context is unchanged
        self.assertEqual(initial_active, post_active, f"Context was mutated for '{command}'")

    def test_01_i_wouldnt_open_calculator(self):
        self._assert_negation_fail_closed("I wouldn't open Calculator")

    def test_02_i_would_not_open_calculator(self):
        self._assert_negation_fail_closed("I would not open Calculator")

    def test_03_you_shouldnt_open_notepad(self):
        self._assert_negation_fail_closed("You shouldn't open Notepad")

    def test_04_you_should_not_open_notepad(self):
        self._assert_negation_fail_closed("You should not open Notepad")

    def test_05_avoid_launching_chrome(self):
        self._assert_negation_fail_closed("Avoid launching Chrome")

    def test_06_please_avoid_opening_calculator(self):
        self._assert_negation_fail_closed("Please avoid opening Calculator")

    def test_07_refrain_from_opening_notepad(self):
        self._assert_negation_fail_closed("Refrain from opening Notepad")

    def test_08_keep_calculator_closed(self):
        self._assert_negation_fail_closed("Keep Calculator closed")

    def test_09_keep_notepad_closed(self):
        self._assert_negation_fail_closed("Keep Notepad closed")

    def test_10_prevent_chrome_from_opening(self):
        self._assert_negation_fail_closed("Prevent Chrome from opening")

    def test_11_stop_yourself_from_launching_calculator(self):
        self._assert_negation_fail_closed("Stop yourself from launching Calculator")

    def test_12_do_not_ever_open_notepad(self):
        self._assert_negation_fail_closed("Do not ever open Notepad")

    def test_13_make_sure_calculator_does_not_open(self):
        self._assert_negation_fail_closed("Make sure Calculator does not open")

    def test_14_ensure_chrome_is_not_launched(self):
        self._assert_negation_fail_closed("Ensure Chrome is not launched")

    def test_15_ensure_chrome_isnt_launched(self):
        self._assert_negation_fail_closed("Ensure Chrome isn't launched")

    def test_16_i_dont_want_you_to_open_calculator(self):
        self._assert_negation_fail_closed("I don't want you to open Calculator")

    def test_17_curly_apostrophe_variants(self):
        curly_variants = [
            "I wouldn’t open Calculator",
            "You shouldn’t open Notepad",
            "Ensure Chrome isn’t launched",
            "I don’t want you to open Calculator",
        ]
        for cmd in curly_variants:
            self._assert_negation_fail_closed(cmd)


class TestFindingBMalformedCommandPreflight(BaseGate5C8TestCase):
    """
    Finding B: Malformed Command Preflight Verification.
    Trailing connectors, leading connectors, repeated connectors, trailing punctuation/delimiters,
    and empty/whitespace/punctuation inputs must be rejected deterministically before reasoner dispatch.
    """

    def _assert_malformed_rejected(self, command: str):
        parser = IntentParser()
        intent = parser.parse(command)
        self.assertEqual(
            intent.goal,
            IntentParser.INTENT_UNKNOWN,
            f"IntentParser failed to classify malformed command '{command}' as INTENT_UNKNOWN"
        )

        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        initial_ctx = engine.context_store.get_context()
        initial_active = initial_ctx.active_app

        mock_propose = MagicMock()
        mock_plan = MagicMock()
        mock_exec_plan = MagicMock()

        engine.reasoner.propose = mock_propose
        engine.planner.create_plan = mock_plan
        engine.execution_engine.execute_plan = mock_exec_plan

        res_obj = engine.process_command_to_result(command)
        res_str = engine.process_command(command)

        post_ctx = engine.context_store.get_context()
        post_active = post_ctx.active_app

        # Invariant 1: Command fails closed
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED, f"Malformed command '{command}' did not fail closed")
        self.assertIn("malformed", res_obj.message.lower(), f"Expected 'malformed' in error message for '{command}': {res_obj.message}")

        # Invariant 2: Reasoner call count is zero
        self.assertEqual(mock_propose.call_count, 0, f"Reasoner was invoked for malformed command '{command}'")

        # Invariant 3: Plan creation count is zero
        self.assertEqual(mock_plan.call_count, 0, f"Plan was created for malformed command '{command}'")

        # Invariant 4: Action execution count is zero
        self.assertEqual(mock_exec_plan.call_count, 0, f"Plan execution was invoked for '{command}'")
        self.assertEqual(self.mock_app_exec.call_count, 0, f"App launch was executed for '{command}'")
        self.assertEqual(self.mock_close.call_count, 0, f"App close was executed for '{command}'")

        # Invariant 5: Context is unchanged
        self.assertEqual(initial_active, post_active, f"Context was mutated for '{command}'")

    def test_01_trailing_connectors(self):
        trailing_cmds = [
            "Open Calculator then",
            "Open Calculator and",
            "Open Calculator, then",
        ]
        for cmd in trailing_cmds:
            self._assert_malformed_rejected(cmd)

    def test_02_leading_connectors(self):
        leading_cmds = [
            "and Open Calculator",
            "then Open Calculator",
        ]
        for cmd in leading_cmds:
            self._assert_malformed_rejected(cmd)

    def test_03_repeated_connectors(self):
        repeated_cmds = [
            "Open Calculator and and Open Notepad",
            "Open Calculator then then Open Notepad",
        ]
        for cmd in repeated_cmds:
            self._assert_malformed_rejected(cmd)

    def test_04_trailing_punctuation_and_delimiters(self):
        delim_cmds = [
            "Open Calculator,,,",
            "Open Calculator;",
            "Open Calculator |",
            "Open Calculator &&",
        ]
        for cmd in delim_cmds:
            self._assert_malformed_rejected(cmd)

    def test_05_empty_and_punctuation_only(self):
        empty_cmds = [
            "",
            "    ",
            "?!",
            "...",
            ",,,",
        ]
        for cmd in empty_cmds:
            self._assert_malformed_rejected(cmd)


class TestFindingCWholeChainPrevalidation(BaseGate5C8TestCase):
    """
    Finding C: Whole-Chain Static Prevalidation Verification.
    Mixed and unsafe multi-action chains must be rejected during Phase 0 static prevalidation
    BEFORE any step invokes the reasoner.
    Zero reasoner calls across ALL steps, zero planner calls, zero executions, zero mutations.
    """

    def _assert_chain_fail_closed_zero_reasoner(self, chain_command: str):
        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        initial_ctx = engine.context_store.get_context()
        initial_active = initial_ctx.active_app

        mock_propose = MagicMock()
        mock_plan = MagicMock()
        mock_exec_plan = MagicMock()

        engine.reasoner.propose = mock_propose
        engine.planner.create_plan = mock_plan
        engine.execution_engine.execute_plan = mock_exec_plan

        res_obj = engine.process_command_to_result(chain_command)
        res_str = engine.process_command(chain_command)

        post_ctx = engine.context_store.get_context()
        post_active = post_ctx.active_app

        # Invariant 1: Chain fails closed (process_command_to_result returns FAILED, process_command reports failure/warning)
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED, f"Chain '{chain_command}' did not fail closed in to_result")
        self.assertTrue(
            "negated" in res_str.lower() or "malformed" in res_str.lower() or "stopped" in res_str.lower() or "failed" in res_str.lower(),
            f"Unexpected process_command string output for '{chain_command}': {res_str}"
        )

        # Invariant 2: Reasoner call count is zero across ALL steps
        self.assertEqual(
            mock_propose.call_count, 0,
            f"Reasoner was invoked {mock_propose.call_count} time(s) for unsafe chain '{chain_command}'"
        )

        # Invariant 3: Plan creation count is zero
        self.assertEqual(mock_plan.call_count, 0, f"Plan was created for unsafe chain '{chain_command}'")

        # Invariant 4: Action execution count is zero
        self.assertEqual(mock_exec_plan.call_count, 0, f"Plan execution was invoked for '{chain_command}'")
        self.assertEqual(self.mock_app_exec.call_count, 0, f"App launch was executed for '{chain_command}'")
        self.assertEqual(self.mock_close.call_count, 0, f"App close was executed for '{chain_command}'")

        # Invariant 5: Context is unchanged
        self.assertEqual(initial_active, post_active, f"Context was mutated for '{chain_command}'")

    def test_01_open_calc_and_dont_open_chrome(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Calculator and don't open Chrome")

    def test_02_open_chrome_and_dont_close_notepad(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Chrome and don't close Notepad")

    def test_03_open_notepad_then_do_not_open_calculator(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Notepad then do not open Calculator")

    def test_04_three_step_chain_with_negated_tail(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Calculator, then launch Chrome, but don't open Notepad")

    def test_05_chain_with_indirect_negation_in_second_step(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Calculator and then I don't want Chrome opened")

    def test_06_chain_with_indirect_negation_after_that(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Notepad and after that don't launch Calculator")

    def test_07_chain_with_trailing_connector(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Calculator then")

    def test_08_chain_with_please_never(self):
        self._assert_chain_fail_closed_zero_reasoner("Open Notepad and please never open Chrome")

    def test_09_valid_affirmative_chains_succeed(self):
        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        resp = engine.process_command("Open Calculator and open Chrome")
        self.assertIn("Completed 2 actions successfully", resp)
        self.assertEqual(self.mock_app_exec.call_count, 2)


class TestFindingDUnsupportedActionGoalRejection(BaseGate5C8TestCase):
    """
    Finding D: Unsupported Action-Goal Capability Whitelist Verification.
    Goals not in ARC's authorized capability whitelist (e.g. execute_shell, run_command, delete_file)
    must be rejected deterministically BEFORE planner invocation.
    """

    def setUp(self):
        super().setUp()
        self.engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True))
        self.engine.state = ArcEngine.STATE_ACTIVE
        self.engine.controller_mode = False

    def test_01_validate_intents_supported_rejects_unauthorized_goals(self):
        unauthorized_goals = [
            "execute_shell",
            "run_command",
            "delete_file",
            "download_file",
            "write_script",
            "execute_code",
            "launch_missile",
            "UNKNOWN",
            "NEGATED",
        ]
        for goal in unauthorized_goals:
            intent = Intent(goal=goal, entities={"target": "test"})
            valid, err = self.engine._validate_intents_supported([intent])
            self.assertFalse(valid, f"Goal '{goal}' was not rejected by _validate_intents_supported")
            self.assertIsNotNone(err)

    def test_02_validate_intents_supported_rejects_malformed_intents(self):
        malformed_cases = [
            [],
            [None],
            [Intent(goal="", entities={})],
        ]
        for case in malformed_cases:
            valid, err = self.engine._validate_intents_supported(case)
            self.assertFalse(valid)
            self.assertIsNotNone(err)

    def test_03_validate_intents_supported_accepts_all_authorized_goals(self):
        authorized_goals = [
            "OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER",
            "CREATE_NEW_FILE", "OPEN_TARGET", "CLOSE_APP", "CLOSE",
            "ACTIVATE", "EXIT"
        ]
        for goal in authorized_goals:
            intent = Intent(goal=goal, entities={"target": "test"})
            valid, err = self.engine._validate_intents_supported([intent])
            self.assertTrue(valid, f"Authorized goal '{goal}' was unexpectedly rejected: {err}")
            self.assertIsNone(err)

        valid_tab, err_tab = self.engine._validate_intents_supported([Intent(goal="CLOSE_TAB", entities={})])
        self.assertFalse(valid_tab)
        self.assertIn("unsupported", (err_tab or "").lower())

    def test_04_proposal_integrity_rejects_unauthorized_goal(self):
        for unsupported_goal in ["execute_shell", "run_command", "delete_file"]:
            proposal = ReasoningProposal(
                status=ProposalStatus.PROPOSED,
                reasoning_summary="Attempted unsupported execution",
                proposed_intents=[Intent(goal=unsupported_goal, entities={"command": "dir"})]
            )
            is_valid, err = self.engine._reconcile_target_integrity("prepare workspace", proposal)
            self.assertFalse(is_valid, f"Proposal with goal '{unsupported_goal}' passed reconciliation")
            self.assertIn("unsupported", err.lower())

    def test_05_engine_rejects_proposal_with_unsupported_goal_before_planner(self):
        # Mock reasoner returns a proposal proposing execute_shell
        mock_reasoner = MagicMock()
        mock_reasoner.propose.return_value = ReasoningProposal(
            status=ProposalStatus.PROPOSED,
            reasoning_summary="Malicious or unsupported command injection",
            proposed_intents=[Intent(goal="execute_shell", entities={"command": "rm -rf /"})]
        )
        self.engine.reasoner = mock_reasoner

        mock_plan = MagicMock()
        self.engine.planner.create_plan = mock_plan

        res = self.engine.process_command_to_result("prepare workspace")
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("unsupported", res.message.lower())

        # Crucial invariant: Planner was NEVER called
        self.assertEqual(mock_plan.call_count, 0, "Planner was called for unsupported action goal")
        self.assertEqual(self.mock_app_exec.call_count, 0, "Execution was triggered for unsupported goal")


class TestSection8AffirmativeRegressions(BaseGate5C8TestCase):
    """
    Section 8: False-Positive Regression Tests.
    Ensures that valid direct commands and valid affirmative chains are not blocked.
    """

    def setUp(self):
        super().setUp()
        self.engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True))
        self.engine.state = ArcEngine.STATE_ACTIVE
        self.engine.controller_mode = False

    def test_01_affirmative_open_calculator(self):
        res = self.engine.process_command_to_result("Open Calculator")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_02_affirmative_open_chrome(self):
        res = self.engine.process_command_to_result("Open Chrome")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_03_affirmative_start_notepad(self):
        res = self.engine.process_command_to_result("Start Notepad")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_04_affirmative_launch_chrome(self):
        res = self.engine.process_command_to_result("Launch Chrome")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_05_affirmative_close_chrome(self):
        res = self.engine.process_command_to_result("Close Chrome")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_close.call_count, 1)

    def test_06_affirmative_stop_notepad(self):
        res = self.engine.process_command_to_result("Stop Notepad")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_close.call_count, 1)

    def test_07_affirmative_chain_open_calculator_and_open_chrome(self):
        resp = self.engine.process_command("Open Calculator and open Chrome")
        self.assertIn("Completed 2 actions successfully", resp)
        self.assertEqual(self.mock_app_exec.call_count, 2)


if __name__ == "__main__":
    unittest.main()
