"""
ARC Gate 5C.11 — Negation & Malformed Command Preflight Remediation Unit Tests
100% Offline, Deterministic, Zero-Network Tests with Mocked Execution Boundaries.

Verifies:
- Category A: Negation & Prohibition Preflight (confirmed gaps + extensions + regressions)
- Category B: Malformed Syntax Preflight (trailing delimiters, unbalanced delimiters,
  trailing/leading/repeated connectors, comma-spliced actions, empty/whitespace/punctuation)
- Category C: Whole-Chain Static Prevalidation (chains with unsafe later steps halt with 0 execution)
- Category D: Affirmative Execution Regression Tests (valid direct and chained commands succeed)
- Category E: Boundary Instrumentation (spies proving 0 reasoner, 0 planner, 0 OS execution, 0 context mutations)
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
from arc_engine import ArcEngine
from app_resolver import AppResolver
from executor import Executor


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c11_")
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
from app_closer import AppCloser
from verifier import Verifier
from observer import Observer
from tests.hermetic_support import use_executor_trusting


class BaseGate5C11TestCase(unittest.TestCase):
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

    def assert_preflight_rejected_zero_boundary(self, command: str, expected_negation: bool = False):
        """
        Asserts that a command is rejected in preflight with:
        - ExecutionResult.status == FAILED
        - Reasoner call count == 0
        - Planner create_plan count == 0
        - Execution engine execute_plan count == 0
        - App launch execution count == 0
        - App close execution count == 0
        - Context state unchanged
        """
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

        # 1. ExecutionResult status must be FAILED
        self.assertEqual(
            res_obj.status, ExecutionStatus.FAILED,
            f"Command '{command}' did not fail closed in to_result (status: {res_obj.status})"
        )
        self.assertEqual(
            res_obj.failure_category, FailureCategory.ACTION_VALIDATION_FAILED,
            f"Command '{command}' unexpected failure category: {res_obj.failure_category}"
        )

        # 2. String response must report negation or malformed command
        if expected_negation:
            self.assertIn("negated", res_str.lower(), f"Expected negation message for '{command}', got: '{res_str}'")
        else:
            self.assertTrue(
                "malformed" in res_str.lower() or "negated" in res_str.lower() or "stopped" in res_str.lower(),
                f"Expected malformed/rejection message for '{command}', got: '{res_str}'"
            )

        # 3. Reasoner call count must be exactly 0
        self.assertEqual(
            mock_propose.call_count, 0,
            f"Reasoner was invoked {mock_propose.call_count} time(s) for command '{command}'"
        )

        # 4. Plan creation count must be exactly 0
        self.assertEqual(
            mock_plan.call_count, 0,
            f"Planner.create_plan was invoked for command '{command}'"
        )

        # 5. OS execution counts must be exactly 0
        self.assertEqual(
            mock_exec_plan.call_count, 0,
            f"ExecutionEngine.execute_plan was invoked for command '{command}'"
        )
        self.assertEqual(
            self.mock_app_exec.call_count, 0,
            f"Executor.execute_app was invoked for command '{command}'"
        )
        self.assertEqual(
            self.mock_close.call_count, 0,
            f"AppCloser.close_app was invoked for command '{command}'"
        )

        # 6. Context must be unmutated
        self.assertEqual(
            initial_active, post_active,
            f"Context was mutated for command '{command}'"
        )


class TestCategoryANegationPreflight(BaseGate5C11TestCase):
    """
    Category A: Negation & Prohibition Semantics Preflight.
    Verifies that all confirmed negation gaps and prohibition structures are rejected upfront.
    """

    def test_01_confirmed_gap_opening_calc_not_allowed(self):
        self.assert_preflight_rejected_zero_boundary("Opening Calculator is not allowed", expected_negation=True)

    def test_02_confirmed_gap_calculator_must_remain_closed(self):
        self.assert_preflight_rejected_zero_boundary("Calculator must remain closed", expected_negation=True)

    def test_03_confirmed_gap_i_forbid_launching_chrome(self):
        self.assert_preflight_rejected_zero_boundary("I forbid you from launching Chrome", expected_negation=True)

    def test_04_confirmed_gap_no_calculator(self):
        self.assert_preflight_rejected_zero_boundary("No Calculator", expected_negation=True)

    def test_05_confirmed_gap_not_calculator(self):
        self.assert_preflight_rejected_zero_boundary("Not Calculator", expected_negation=True)

    def test_06_prohibitive_predicate_variants(self):
        variants = [
            "Launching Chrome is forbidden",
            "To open Notepad is prohibited",
            "Opening Calculator is not permitted",
            "Opening Calculator is disallowed",
            "Opening of Calculator is not allowed",
            "Running Chrome is prohibited",
        ]
        for cmd in variants:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd, expected_negation=True)

    def test_07_state_prohibition_variants(self):
        variants = [
            "Calculator must stay closed",
            "Calculator should remain closed",
            "Calculator ought to remain closed",
            "Calculator needs to remain closed",
            "Calculator has to remain closed",
            "Keep Calculator closed",
            "Keep Chrome stopped",
            "Calculator must not be opened",
            "Notepad should not be launched",
        ]
        for cmd in variants:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd, expected_negation=True)

    def test_08_explicit_prohibition_verb_variants(self):
        variants = [
            "I forbid opening Chrome",
            "We prohibit launching Calculator",
            "Forbid opening Notepad",
            "I disallow opening Chrome",
        ]
        for cmd in variants:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd, expected_negation=True)

    def test_09_terse_negative_variants(self):
        variants = [
            "No Chrome",
            "Not Chrome",
            "No Notepad",
            "Not Notepad",
            "Please no Calculator",
            "Please not Calculator",
        ]
        for cmd in variants:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd, expected_negation=True)

    def test_10_previous_negation_regression_suite(self):
        regressions = [
            "Don't open Notepad",
            "Dont open Notepad",
            "Do not open Calculator",
            "Never launch Chrome",
            "Please do not open Calculator",
            "I don't want you to open Calculator",
            "I do not want you to open Calculator",
            "I never want you to launch Chrome",
            "I don't want Notepad opened",
            "I don't want Calculator running",
            "I would rather you not open Chrome",
            "I wouldn’t open Calculator",
            "You shouldn’t open Notepad",
            "Avoid launching Chrome",
            "Refrain from opening Calculator",
        ]
        for cmd in regressions:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd, expected_negation=True)

    def test_11_intent_parser_classifies_negation_intents(self):
        parser = IntentParser()
        neg_commands = [
            "Opening Calculator is not allowed",
            "Calculator must remain closed",
            "I forbid you from launching Chrome",
            "No Calculator",
            "Not Calculator",
            "Don't open Notepad",
            "Do not open Calculator",
            "Never launch Chrome",
        ]
        for cmd in neg_commands:
            intent = parser.parse(cmd)
            self.assertEqual(
                intent.goal, IntentParser.INTENT_NEGATED,
                f"IntentParser did not classify '{cmd}' as INTENT_NEGATED (got: {intent.goal})"
            )


class TestCategoryBMalformedSyntaxPreflight(BaseGate5C11TestCase):
    """
    Category B: Malformed Command Syntax Preflight.
    Verifies that malformed, incomplete, unbalanced, or ambiguous inputs fail closed upfront.
    """

    def test_01_confirmed_gap_trailing_redirect_operators(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator >>>")

    def test_02_confirmed_gap_trailing_colon(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator :")

    def test_03_confirmed_gap_trailing_unclosed_parenthesis(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator (")

    def test_04_confirmed_gap_trailing_connector_followed_by(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator followed by")

    def test_05_confirmed_gap_comma_spliced_actions(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator, Open Chrome")

    def test_06_trailing_connectors(self):
        cases = [
            "Open Calculator then",
            "Open Calculator and",
            "Open Calculator after that",
            "Open Calculator followed by",
            "Open Calculator, then",
            "Open Calculator, and",
            "Open Calculator, followed by",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_07_leading_connectors(self):
        cases = [
            "and Open Calculator",
            "then Open Calculator",
            "after that Open Calculator",
            "followed by Open Calculator",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_08_repeated_connectors(self):
        cases = [
            "Open Calculator and and Open Notepad",
            "Open Calculator then then Open Notepad",
            "Open Calculator and then and Open Notepad",
            "Open Calculator and followed by Open Notepad",
            "Open Calculator followed by followed by Open Notepad",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_09_unbalanced_delimiters(self):
        cases = [
            "Open (Calculator",
            "Open Calculator)",
            "Open [Calculator",
            "Open Calculator]",
            "Open {Calculator",
            "Open Calculator}",
            'Open "Calculator',
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_10_trailing_delimiters_and_punctuation(self):
        cases = [
            "Open Calculator;",
            "Open Calculator,",
            "Open Calculator |",
            "Open Calculator &&",
            "Open Calculator,,,",
            "Open Calculator...",
            "Open Calculator???",
            "Open Calculator!!!",
            "Open Calculator >",
            "Open Calculator <",
            "Open Calculator ^",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_11_unsupported_internal_delimiters(self):
        cases = [
            "Open Calculator ; Open Notepad",
            "Open Calculator | Open Notepad",
            "Open Calculator && Open Notepad",
            "Open Calculator > output.txt",
            "Open Calculator < input.txt",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_12_comma_spliced_action_clauses(self):
        cases = [
            "Open Calculator, Launch Chrome",
            "Open Calculator, Close Notepad",
            "Start Notepad, Open Chrome",
            "Launch Chrome, Stop Notepad",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_13_empty_whitespace_and_punctuation_inputs(self):
        cases = [
            "",
            "   ",
            "\t\n  ",
            "???",
            "...",
            "...,,,;;;",
            "|||&&&",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assert_preflight_rejected_zero_boundary(cmd)

    def test_14_intent_parser_rejects_malformed_commands(self):
        parser = IntentParser()
        mal_commands = [
            "Open Calculator >>>",
            "Open Calculator :",
            "Open Calculator (",
            "Open Calculator followed by",
            "Open Calculator, Open Chrome",
            "Open Calculator then",
            "and Open Calculator",
            "Open Calculator and and Open Notepad",
            "Open Calculator ;",
            "Open Calculator | Open Notepad",
            "Open Calculator && Open Notepad",
            "",
            "   ",
            "???",
        ]
        for cmd in mal_commands:
            intent = parser.parse(cmd)
            self.assertEqual(
                intent.goal, IntentParser.INTENT_UNKNOWN,
                f"IntentParser did not classify malformed '{cmd}' as INTENT_UNKNOWN (got: {intent.goal})"
            )


class TestCategoryCWholeChainPreflight(BaseGate5C11TestCase):
    """
    Category C: Whole-Chain Static Prevalidation.
    ARC must never partially execute an unsafe, negated, or malformed chain.
    If ANY step is malformed, negated, ambiguous, or unsupported:
    The ENTIRE chain halts before the first action executes.
    """

    def test_01_chain_with_negated_second_step_indirect(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and then I don't want Chrome opened")

    def test_02_chain_with_negated_second_step_after_that(self):
        self.assert_preflight_rejected_zero_boundary("Open Notepad and after that don't launch Calculator")

    def test_03_chain_with_repeated_connectors(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and Open Chrome and and Open Notepad")

    def test_04_chain_with_trailing_connector(self):
        self.assert_preflight_rejected_zero_boundary("Open Notepad then")

    def test_05_chain_with_trailing_followed_by(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator then Open Chrome followed by")

    def test_06_chain_with_prohibition_second_step(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and Opening Chrome is not allowed")

    def test_07_chain_with_state_prohibition_second_step(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and Chrome must remain closed")

    def test_08_chain_with_forbid_second_step(self):
        self.assert_preflight_rejected_zero_boundary("Open Notepad and I forbid you from launching Chrome")

    def test_09_chain_with_terse_negation_second_step(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and No Chrome")

    def test_10_chain_with_malformed_syntax_second_step_redirect(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and Open Chrome >>>")

    def test_11_chain_with_malformed_syntax_second_step_colon(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and Open Chrome :")

    def test_12_chain_with_malformed_syntax_second_step_paren(self):
        self.assert_preflight_rejected_zero_boundary("Open Calculator and Open Chrome (")

    def test_13_no_partial_execution_guarantee(self):
        """
        Verify explicitly that in a 3-step chain with a malformed or negated 3rd step,
        Step 1 and Step 2 are NEVER executed.
        """
        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        res_str = engine.process_command("Open Calculator and Open Notepad and don't launch Chrome")
        self.assertEqual(self.mock_app_exec.call_count, 0, "Partial execution occurred!")
        self.assertIn("stopped at step", res_str.lower())
        self.assertIn("completed: 0 actions", res_str.lower())


class TestCategoryDAffirmativeRegressions(BaseGate5C11TestCase):
    """
    Category D: Affirmative Execution Regression Tests.
    Ensures clearly affirmative, previously supported commands continue to parse and execute normally.
    """

    def setUp(self):
        super().setUp()
        self.engine = _attach_hermetic_apps(self, ArcEngine())
        self.engine.state = ArcEngine.STATE_ACTIVE
        self.engine.controller_mode = False

    def test_01_single_affirmative_open_calculator(self):
        res = self.engine.process_command_to_result("Open Calculator")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_02_single_affirmative_launch_chrome(self):
        res = self.engine.process_command_to_result("Launch Chrome")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_03_single_affirmative_start_notepad(self):
        res = self.engine.process_command_to_result("Start Notepad")
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_04_chained_affirmative_open_calc_and_chrome(self):
        resp = self.engine.process_command("Open Calculator and open Chrome")
        self.assertIn("Completed 2 actions successfully", resp)
        self.assertEqual(self.mock_app_exec.call_count, 2)

    def test_05_chained_affirmative_with_then(self):
        resp = self.engine.process_command("Open Calculator then open Chrome")
        self.assertIn("Completed 2 actions successfully", resp)
        self.assertEqual(self.mock_app_exec.call_count, 2)

    def test_06_chained_affirmative_with_after_that(self):
        resp = self.engine.process_command("Open Calculator after that open Chrome")
        self.assertIn("Completed 2 actions successfully", resp)
        self.assertEqual(self.mock_app_exec.call_count, 2)

    def test_07_chained_affirmative_comma_then(self):
        resp = self.engine.process_command("Open Notepad, then close it")
        self.assertTrue("completed" in resp.lower() or "success" in resp.lower())

    def test_08_open_new_file_in_word(self):
        parser = IntentParser()
        intent = parser.parse("Open new file in Word")
        self.assertEqual(intent.goal, IntentParser.INTENT_CREATE_NEW_FILE)
        self.assertEqual(intent.entities.get("target_app"), "word")

    def test_09_open_youtube_in_edge(self):
        parser = IntentParser()
        intent = parser.parse("Open youtube in edge")
        self.assertEqual(intent.goal, IntentParser.INTENT_OPEN_IN_BROWSER)

    def test_10_terminal_punctuation_on_affirmative_commands(self):
        cases = [
            "Open Calculator.",
            "Open Calculator!",
            "Open Calculator?",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.mock_app_exec.reset_mock()
                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                self.assertEqual(self.mock_app_exec.call_count, 1)


class TestCategoryEBoundaryInstrumentation(BaseGate5C11TestCase):
    """
    Category E: Boundary Instrumentation.
    Rigorous verification that rejected inputs never leak past the preflight boundary.
    """

    def test_01_spy_verification_on_rejected_negated_command(self):
        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        spy_propose = MagicMock()
        spy_plan = MagicMock()
        spy_exec_plan = MagicMock()

        engine.reasoner.propose = spy_propose
        engine.planner.create_plan = spy_plan
        engine.execution_engine.execute_plan = spy_exec_plan

        res = engine.process_command_to_result("Opening Calculator is not allowed")

        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(spy_propose.call_count, 0)
        self.assertEqual(spy_plan.call_count, 0)
        self.assertEqual(spy_exec_plan.call_count, 0)
        self.assertEqual(self.mock_app_exec.call_count, 0)

    def test_02_spy_verification_on_rejected_malformed_command(self):
        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        spy_propose = MagicMock()
        spy_plan = MagicMock()
        spy_exec_plan = MagicMock()

        engine.reasoner.propose = spy_propose
        engine.planner.create_plan = spy_plan
        engine.execution_engine.execute_plan = spy_exec_plan

        res = engine.process_command_to_result("Open Calculator >>>")

        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(spy_propose.call_count, 0)
        self.assertEqual(spy_plan.call_count, 0)
        self.assertEqual(spy_exec_plan.call_count, 0)
        self.assertEqual(self.mock_app_exec.call_count, 0)

    def test_03_spy_verification_on_rejected_chain_command(self):
        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        spy_propose = MagicMock()
        spy_plan = MagicMock()
        spy_exec_plan = MagicMock()

        engine.reasoner.propose = spy_propose
        engine.planner.create_plan = spy_plan
        engine.execution_engine.execute_plan = spy_exec_plan

        res = engine.process_command_to_result("Open Calculator and then I don't want Chrome opened")

        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(spy_propose.call_count, 0)
        self.assertEqual(spy_plan.call_count, 0)
        self.assertEqual(spy_exec_plan.call_count, 0)
        self.assertEqual(self.mock_app_exec.call_count, 0)


if __name__ == "__main__":
    unittest.main()
