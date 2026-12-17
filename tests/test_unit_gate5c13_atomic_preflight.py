"""
ARC Gate 5C.13 — Preflight Leak Remediation & Whole-Chain Atomic Execution Unit Tests
100% Offline, Deterministic, Zero-Network Tests with Mocked Execution Boundaries.

Verifies:
1. Category A: Negation & Prohibition Gaps (standalone + chained second step)
2. Category B: Malformed Input Preflight (embedded newlines, comma-attached connectors, ambiguous commas, quoted trailing targets)
3. Category C: Unsupported & Ambiguous Second Step (fail-closed before step 1 execution)
4. Category D: Multi-Step (3+ actions) Whole-Chain Atomicity (step 1 & 2 never execute when step 3 fails)
5. Category E: Boundary Instrumentation (spies on Reasoner, Planner, ExecutionEngine, Executor, AppCloser, ContextStore)
6. Category F: Entry-Point Consistency (process_command vs process_command_to_result parity)
7. Category G: Affirmative Command Preservation (no regressions on valid single/chained commands)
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


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c13_")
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
from executor import Executor
from app_closer import AppCloser
from verifier import Verifier
from observer import Observer
from tests.hermetic_support import use_executor_trusting


class BaseGate5C13TestCase(unittest.TestCase):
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
        self.verify_patcher = patch.object(Verifier, "verify", return_value=self.mock_verify_res)

        self.exec_patcher.start()
        self.close_patcher.start()
        self.running_patcher.start()
        self.obs_running_patcher.start()
        self.obs_check_patcher.start()
        self.verify_patcher.start()

        self.engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True))
        self.engine.state = ArcEngine.STATE_ACTIVE

    def tearDown(self):
        self.verify_patcher.stop()
        self.obs_check_patcher.stop()
        self.obs_running_patcher.stop()
        self.running_patcher.stop()
        self.close_patcher.stop()
        self.exec_patcher.stop()
        self.env_patcher.stop()


class TestGate5C13NegationLeaks(BaseGate5C13TestCase):
    """Category A: Negation & Prohibition Preflight (Standalone and Chained)."""

    def test_standalone_negation_leaks_rejected_upfront(self):
        """Negation variants identified in audit are rejected upfront deterministically."""
        negation_commands = [
            "I never asked you to open Calculator",
            "Calculator isn't supposed to open",
            "Calculator is not supposed to open",
            "I never told you to open Calculator",
            "Opening Calculator is strictly forbidden",
            "Opening Calculator is completely prohibited",
            "Opening Calculator is totally disallowed",
            "Opening Calculator is not acceptable",
            "Calculator wasn't supposed to open",
            "Calculator was not meant to open",
            "Calculator isn't meant to open",
            "Opening Calculator is disallowed",
            "Opening Calculator is not allowed",
            "Opening Calculator is forbidden",
            "I didn't ask you to open Calculator",
            "I did not tell you to open Calculator",
        ]
        for cmd in negation_commands:
            with self.subTest(command=cmd):
                # 1. intent_parser must flag as NEGATED
                parsed = self.engine.intent_parser.parse(cmd)
                self.assertEqual(parsed.goal, IntentParser.INTENT_NEGATED)

                # 2. engine._is_negated_command must return True
                self.assertTrue(self.engine._is_negated_command(cmd))

                # 3. process_command_to_result must fail-closed with 0 executions
                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("Negated commands are not supported", res.message)
                self.mock_app_exec.assert_not_called()

                # 4. process_command must return rejection message
                msg = self.engine.process_command(cmd)
                self.assertIn("Negated commands are not supported", msg)
                self.mock_app_exec.assert_not_called()

    def test_chained_negated_second_step_halts_with_zero_executions(self):
        """Chains where step 2 expresses negation halt with 0 completed actions and 0 executions."""
        negated_chains = [
            "Open Calculator and I never asked you to open Chrome",
            "Open Notepad and Calculator isn't supposed to open",
            "Open Calculator and don't open Chrome",
            "Open Notepad and No Calculator",
            "Open Calculator and Opening Chrome is strictly forbidden",
            "Open Notepad and Opening Calculator is completely prohibited",
            "Open Calculator and Calculator was not meant to open",
            "Open Notepad and I never told you to open Chrome",
        ]
        for chain_cmd in negated_chains:
            with self.subTest(chain=chain_cmd):
                self.mock_app_exec.reset_mock()

                # Test process_command_to_result
                res = self.engine.process_command_to_result(chain_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("Completed: 0 actions", res.message)
                self.assertIn("Negated commands are not supported", res.message)
                # CRITICAL: Step 1 MUST NOT HAVE EXECUTED!
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Step 1 was executed during chained negation: {chain_cmd}"
                )

                # Test process_command
                msg = self.engine.process_command(chain_cmd)
                self.assertIn("Completed: 0 actions", msg)
                self.assertIn("Negated commands are not supported", msg)
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Step 1 was executed during process_command chained negation: {chain_cmd}"
                )


class TestGate5C13MalformedPreflight(BaseGate5C13TestCase):
    """Category B: Malformed Input Preflight (Standalone and Chained)."""

    def test_standalone_malformed_inputs_rejected_upfront(self):
        """Malformed syntax commands fail closed deterministically before reasoner or planner."""
        malformed_inputs = [
            "Open Calculator and, Chrome",
            "Open Calculator, Chrome",
            "Open Calculator\nOpen Chrome",
            "Open Calculator \"Chrome\"",
            "Open Calculator 'Chrome'",
            "Open Calculator, Open Chrome",
            "Open Notepad, launch Calculator",
            "Open Calculator and, open Chrome",
            "Open Calculator then, open Chrome",
            "Open the document, Quarterly Report.pdf",
            "Open the file, project notes.txt",
        ]
        for cmd in malformed_inputs:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                # 1. arc_engine._is_malformed_command must be True
                is_mal, err = self.engine._is_malformed_command(cmd)
                self.assertTrue(is_mal, f"Expected _is_malformed_command True for: {cmd}")

                # 2. process_command_to_result must fail-closed
                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("Malformed command", res.message)
                self.mock_app_exec.assert_not_called()

                # 3. process_command must return malformed error
                msg = self.engine.process_command(cmd)
                self.assertIn("Malformed command", msg)
                self.mock_app_exec.assert_not_called()

    def test_chained_malformed_second_step_halts_with_zero_executions(self):
        """Chains where step 2 has malformed syntax halt with 0 completed actions and 0 executions."""
        malformed_chains = [
            "Open Calculator then Open Chrome >>>",
            "Open Notepad and Open Calculator followed by",
            "Open Calculator and Open Chrome (",
            "Open Notepad and Open Calculator ;",
            "Open Calculator and Open Chrome &&",
            "Open Notepad and Open Calculator |",
            "Open Calculator and Open Chrome <",
        ]
        for chain_cmd in malformed_chains:
            with self.subTest(chain=chain_cmd):
                self.mock_app_exec.reset_mock()

                # process_command_to_result
                res = self.engine.process_command_to_result(chain_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertTrue(
                    "malformed" in res.message.lower() or "stopped" in res.message.lower(),
                    f"Expected rejection message for: {chain_cmd}, got: {res.message}"
                )
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Step 1 was executed during chained malformed command: {chain_cmd}"
                )

                # process_command
                msg = self.engine.process_command(chain_cmd)
                self.assertTrue(
                    "malformed" in msg.lower() or "stopped" in msg.lower(),
                    f"Expected rejection message in process_command for: {chain_cmd}, got: {msg}"
                )
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Step 1 was executed during process_command malformed chain: {chain_cmd}"
                )


class TestGate5C13UnsupportedAndAmbiguous(BaseGate5C13TestCase):
    """Category C: Unsupported & Ambiguous Second Step (Pre-Execution Validation)."""

    def test_chained_unsupported_action_halts_step_one_execution(self):
        """Valid direct step 1 combined with unsupported action halts step 1 execution."""
        chains = [
            "Open Calculator and execute_shell",
            "Open Notepad and fly drone",
            "Open Calculator and cook dinner",
        ]
        for chain_cmd in chains:
            with self.subTest(chain=chain_cmd):
                self.mock_app_exec.reset_mock()

                res = self.engine.process_command_to_result(chain_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("Completed: 0 actions", res.message)
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Step 1 was executed despite unsupported step 2: {chain_cmd}"
                )

    def test_chained_ambiguous_entity_halts_step_one_execution(self):
        """Valid direct step 1 combined with missing/ambiguous entity halts step 1 execution."""
        chains = [
            "Open Calculator and open editor",
            "Open Notepad and open file",
            "Open Calculator and open document",
        ]
        for chain_cmd in chains:
            with self.subTest(chain=chain_cmd):
                self.mock_app_exec.reset_mock()

                res = self.engine.process_command_to_result(chain_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("Completed: 0 actions", res.message)
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Step 1 was executed despite ambiguous step 2: {chain_cmd}"
                )


class TestGate5C13ThreeStepChains(BaseGate5C13TestCase):
    """Category D: Multi-Step (3+ actions) Whole-Chain Atomicity."""

    def test_three_step_chain_with_unsafe_third_step_executes_zero_actions(self):
        """In a 3-step chain, if step 3 is unsafe/negated/malformed, steps 1 and 2 NEVER execute."""
        chains = [
            "Open Calculator and Open Notepad and don't launch Chrome",
            "Open Calculator and Open Notepad and I never asked you to open Chrome",
            "Open Calculator and Open Notepad and Calculator isn't supposed to open",
            "Open Calculator and Open Notepad and Open Chrome >>>",
            "Open Calculator and Open Notepad and Open Chrome ;",
        ]
        for chain_cmd in chains:
            with self.subTest(chain=chain_cmd):
                self.mock_app_exec.reset_mock()

                # 1. process_command_to_result
                res = self.engine.process_command_to_result(chain_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertTrue(
                    "completed: 0 actions" in res.message.lower() or "malformed" in res.message.lower() or "negated" in res.message.lower(),
                    f"Expected 0 actions completed or preflight rejection for: {chain_cmd}, got: {res.message}"
                )
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Actions executed during 3-step unsafe chain: {chain_cmd}"
                )

                # 2. process_command
                msg = self.engine.process_command(chain_cmd)
                self.assertTrue(
                    "completed: 0 actions" in msg.lower() or "malformed" in msg.lower() or "negated" in msg.lower(),
                    f"Expected 0 actions completed or rejection in process_command for: {chain_cmd}, got: {msg}"
                )
                self.assertEqual(
                    self.mock_app_exec.call_count, 0,
                    f"Actions executed during process_command 3-step unsafe chain: {chain_cmd}"
                )


class TestGate5C13BoundaryInstrumentation(BaseGate5C13TestCase):
    """Category E: Boundary Instrumentation (Zero Leaks Across Subsystems)."""

    def test_boundary_spies_prove_zero_execution_on_unsafe_chain(self):
        """Verify Reasoner, ExecutionEngine, Executor, AppCloser, and ContextStore remain untouched."""
        chain_cmd = "Open Calculator and I never asked you to open Chrome"

        with patch.object(self.engine.reasoner, "propose") as mock_reasoner, \
             patch.object(self.engine.execution_engine, "execute_plan") as mock_ee, \
             patch.object(self.engine.executor, "execute_app") as mock_exec, \
             patch.object(self.engine.app_closer, "close_app") as mock_closer, \
             patch.object(self.engine.context_store, "update_from_execution") as mock_ctx:

            res = self.engine.process_command_to_result(chain_cmd)

            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("Completed: 0 actions", res.message)

            # Assert boundary invocations
            mock_reasoner.assert_not_called()
            mock_ee.assert_not_called()
            mock_exec.assert_not_called()
            mock_closer.assert_not_called()
            mock_ctx.assert_not_called()

            # Verify context store fact state remains clean
            ctx = self.engine.context_store.get_context()
            self.assertIsNone(ctx.active_app)
            self.assertIsNone(ctx.last_opened_app)

    def test_boundary_spies_prove_zero_execution_on_malformed_chain(self):
        """Verify boundary subsystems are untouched when chain contains malformed step."""
        chain_cmd = "Open Calculator and Open Chrome >>>"

        with patch.object(self.engine.reasoner, "propose") as mock_reasoner, \
             patch.object(self.engine.execution_engine, "execute_plan") as mock_ee, \
             patch.object(self.engine.executor, "execute_app") as mock_exec, \
             patch.object(self.engine.app_closer, "close_app") as mock_closer, \
             patch.object(self.engine.context_store, "update_from_execution") as mock_ctx:

            res = self.engine.process_command_to_result(chain_cmd)

            self.assertEqual(res.status, ExecutionStatus.FAILED)

            mock_reasoner.assert_not_called()
            mock_ee.assert_not_called()
            mock_exec.assert_not_called()
            mock_closer.assert_not_called()
            mock_ctx.assert_not_called()


class TestGate5C13EntryPointConsistency(BaseGate5C13TestCase):
    """Category F: Entry-Point Consistency between process_command and process_command_to_result."""

    def test_entry_point_parity_on_affirmative_chains(self):
        """Affirmative valid chains succeed and execute identically across both entry points."""
        cmd = "Open Calculator and open Chrome"

        # 1. process_command_to_result
        self.mock_app_exec.reset_mock()
        res = self.engine.process_command_to_result(cmd)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIn("Completed 2 actions successfully", res.message)
        self.assertEqual(self.mock_app_exec.call_count, 2)

        # 2. process_command
        self.mock_app_exec.reset_mock()
        msg = self.engine.process_command(cmd)
        self.assertIn("Completed 2 actions successfully", msg)
        self.assertEqual(self.mock_app_exec.call_count, 2)

    def test_entry_point_parity_on_unsafe_chains(self):
        """Unsafe chains fail closed with identical error reasoning across both entry points."""
        unsafe_commands = [
            "Open Calculator and I never asked you to open Chrome",
            "Open Calculator and, Chrome",
            "Open Calculator, Chrome",
            "Open Calculator\nOpen Chrome",
            "Open Calculator then Open Chrome >>>",
        ]
        for cmd in unsafe_commands:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertEqual(self.mock_app_exec.call_count, 0)

                self.mock_app_exec.reset_mock()
                msg = self.engine.process_command(cmd)
                self.assertEqual(self.mock_app_exec.call_count, 0)

                # Parity check: message from process_command must match res.message
                self.assertEqual(msg, res.message)


class TestGate5C13AffirmativePreservation(BaseGate5C13TestCase):
    """Category G: Affirmative Command Preservation (Zero Regressions)."""

    def test_single_affirmative_commands(self):
        """Valid affirmative single commands execute normally."""
        affirmative_singles = [
            "Open Calculator",
            "Open Notepad",
            "Launch Chrome",
        ]
        for cmd in affirmative_singles:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                self.assertEqual(self.mock_app_exec.call_count, 1)

    def test_affirmative_chains_with_connectors(self):
        """Chains with standard connectors execute all steps sequentially."""
        from models import WindowDisplayState, WindowInfo
        from window_resolver import MockWindowResolver

        wr = MockWindowResolver()
        self.engine.window_resolver = wr
        self.engine.context_resolver = self.engine.context_resolver
        self.engine.planner.window_resolver = wr
        self.engine.execution_engine.window_resolver = wr
        self.engine.execution_engine.observer.window_resolver = wr

        def _launch_fg(*args, **kwargs):

            # M8.2: the real Executor records the PID it started; this mocked launch reports 2001.

            self.engine.executor.last_launch_pid = 2001
            wr.add_window(WindowInfo(
                hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "launched")

        self.mock_app_exec.side_effect = _launch_fg
        # M8.2: "close it" is bound to step 1's launch, so the launch must report the PID (2001) that owns
        # the window _launch_fg adds; the verifier is mocked, the launch observation is not.
        launch_patcher = patch("observer.Observer._observe_app_launch_outcome", return_value={
            "process_telemetry_available": True, "already_running": False, "candidate_pids": [2001],
            "new_pids": [2001], "new_pid": True})
        launch_patcher.start()
        self.addCleanup(launch_patcher.stop)

        valid_chains = [
            ("Open Calculator and open Chrome", 2),
            ("Open Notepad, then close it", 2),
            ("Open Calculator then open Chrome", 2),
            ("Open Calculator after that open Chrome", 2),
        ]
        for chain_cmd, expected_count in valid_chains:
            with self.subTest(chain=chain_cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                res = self.engine.process_command_to_result(chain_cmd)
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                self.assertIn(f"Completed {expected_count} actions successfully", res.message)


if __name__ == "__main__":
    unittest.main()
