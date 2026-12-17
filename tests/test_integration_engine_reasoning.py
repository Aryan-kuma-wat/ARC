"""
Integration tests for ARC Sub-Milestone 2B.3: Engine Integration & Structural Routing.
Tests:
- Request-scoped proposal handoff (preflight generation and execution reuse)
- No proposal regeneration during execution
- No proposal reuse across separate commands
- Safe failure on missing proposal during execution
- Structural routing (Fast Path bypass, pronoun resolution, missing entity interception, reasoning path)
- Typed exception handling (TransportTimeoutError -> TIMEOUT, TransportError -> REASONING_FAILED)
- Proposal status mapping and result semantics
- Whole-chain preflight blocking on reasoning failures
- Strict state continuity (verified context updates only on execution)
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from app_resolver import AppResolver
from arc_engine import ArcEngine, DefaultEngineTransport


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_ier_")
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
from models import (
    ExecutionStatus, FailureCategory, ProposalStatus, ResolutionStatus,
    VerificationResult, StepExecutionResult, Intent
)
from reasoning_transport import MockTransport, TransportError, TransportTimeoutError
from gemini_reasoner import GeminiReasoner
from tests.hermetic_support import use_executor_trusting


class TestIntegrationEngineReasoning(unittest.TestCase):
    """Integration test suite for Engine Integration & Structural Routing (Milestone 2B.3)"""

    def setUp(self):
        # Create standard offline mock transport
        self.transport = MockTransport()
        self.reasoner = GeminiReasoner(transport=self.transport)
        self.engine = _attach_hermetic_apps(self, ArcEngine(reasoner=self.reasoner))
        self.engine.process_command("start")

    # -------------------------------------------------------------------------
    # 1. Proposal Lifecycle & Handoff Invariant Tests
    # -------------------------------------------------------------------------

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_proposal_generated_once_in_preflight_and_reused_in_execution(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        Verify the core 2B.3 invariant:
        A proposal generated during preflight is reused during execution.
        Transport send() must be called EXACTLY ONCE throughout the command processing.
        """
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        canned_response = json.dumps({
            "status": "PROPOSED",
            "reasoning_summary": "Decomposed setup goal into app launch intents.",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
            ]
        })
        self.transport.default_response = canned_response

        # Execute abstract command
        res = self.engine.process_command("prepare dev environment")

        # Invariant 1: Transport send() was called exactly ONCE
        self.assertEqual(len(self.transport.recorded_payloads), 1)

        # Invariant 2: Execution occurred as specified by the proposal
        self.assertEqual(mock_launch.call_count, 2)
        self.assertIn("calc", res.lower())

        # Invariant 3: Request proposals were cleaned up after completion
        self.assertIsNone(self.engine._request_proposals)
        self.assertIsNone(self.engine._request_failures)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_no_stale_proposal_reuse_across_separate_commands(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        Verify proposals are strictly request-scoped and never leaked or reused across
        separate top-level command invocations.
        """
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        canned_response = json.dumps({
            "status": "PROPOSED",
            "reasoning_summary": "App launch proposal.",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}
            ]
        })
        self.transport.default_response = canned_response

        # Command 1
        res1 = self.engine.process_command("prepare dev environment")
        self.assertEqual(len(self.transport.recorded_payloads), 1)
        self.assertIsNone(self.engine._request_proposals)

        # Command 2 (identical raw command, must generate a fresh proposal)
        res2 = self.engine.process_command("prepare dev environment")
        self.assertEqual(len(self.transport.recorded_payloads), 2)
        self.assertIsNone(self.engine._request_proposals)

    def test_missing_proposal_during_execution_fails_safely_without_reasoning(self):
        """
        Verify that if _execute_single_action_structured is invoked directly without a
        preflighted proposal available, it fails safely with REASONING_FAILED and does NOT
        invoke the reasoner.
        """
        # Ensure handoff storage is empty/None
        self.engine._request_proposals = None

        step_res = self.engine._execute_single_action_structured("prepare dev environment", step_index=1)

        # Invariant: Fails safely rather than regenerating
        self.assertFalse(step_res.success)
        self.assertEqual(step_res.execution_status, ExecutionStatus.FAILED)
        self.assertEqual(step_res.failure_category, FailureCategory.REASONING_FAILED)
        self.assertIsNone(step_res.proposal_status)
        self.assertIn("No preflighted reasoning proposal available", step_res.message)

        # Reasoner was NOT called
        self.assertEqual(len(self.transport.recorded_payloads), 0)

    # -------------------------------------------------------------------------
    # 2. Structural Routing Tests
    # -------------------------------------------------------------------------

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_fast_path_direct_commands_bypass_reasoner(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        Verify direct verifiable commands bypass the reasoner completely (call count = 0).
        - open notepad (direct app)
        - open https://example.com (direct web)
        - close chrome (direct close)
        """
        mock_launch.return_value = (True, "Launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        with patch("executor.Executor.execute_website", return_value=(True, "Web opened")):
            with patch("app_closer.AppCloser.close_app", return_value=(True, "Closed")):
                with patch.dict(os.environ, {}, clear=True):
                    self.engine.controller_mode = False

                    # 1. Direct app
                    self.engine.process_command("open notepad")
                    self.assertEqual(len(self.transport.recorded_payloads), 0)

                    # 2. Direct web
                    self.engine.process_command("open https://example.com")
                    self.assertEqual(len(self.transport.recorded_payloads), 0)

                    # 3. Direct close
                    self.engine.process_command("close chrome")
                    self.assertEqual(len(self.transport.recorded_payloads), 0)

    def test_missing_file_target_clarification_without_reasoning(self):
        """
        Verify commands missing required targets (e.g. 'open file', 'open document')
        are intercepted deterministically before the reasoner with zero transport calls.
        """
        for cmd in ["open file", "open document", "open a file", "open some file"]:
            # Test process_command
            res = self.engine.process_command(cmd)
            self.assertIn("Which file would you like to open?", res)
            self.assertEqual(len(self.transport.recorded_payloads), 0)

            # Test process_command_to_result
            res_obj = self.engine.process_command_to_result(cmd)
            self.assertEqual(res_obj.status, ExecutionStatus.FAILED)
            self.assertEqual(res_obj.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("Which file would you like to open?", res_obj.message)
            self.assertEqual(len(self.transport.recorded_payloads), 0)

    def test_contextual_pronoun_without_context_clarification_without_reasoning(self):
        """
        Verify contextual pronoun references without context ('close it') are resolved
        deterministically by ContextResolver without calling the reasoner.
        """
        # Isolate normal mode locally so host ANTIGRAVITY_AGENT does not trigger dev freeze
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict(os.environ, clean_env, clear=True):
            orig_cm = self.engine.controller_mode
            self.engine.controller_mode = False
            try:
                # Engine context and window_resolver unavailable
                res = self.engine.process_command("close it")
                self.assertIn("unavailable", res.lower())
                # Reasoner was not called
                self.assertEqual(len(self.transport.recorded_payloads), 0)
            finally:
                self.engine.controller_mode = orig_cm

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_abstract_eligible_goal_invokes_reasoner_and_executes(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        Verify abstract goals routed to the reasoning path execute correctly end-to-end.
        """
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        # Default engine uses DefaultEngineTransport which maps 'prepare dev environment'
        default_engine = _attach_hermetic_apps(self, ArcEngine())
        default_engine.process_command("start")

        res = default_engine.process_command("prepare dev environment")
        self.assertIn("calc", res.lower())
        self.assertEqual(default_engine.context_store.get_context().active_app, "notepad")

    # -------------------------------------------------------------------------
    # 3. Status Mapping & Result Semantics Tests
    # -------------------------------------------------------------------------

    def test_unsupported_proposal_halts_engine_with_action_validation_failed(self):
        """
        Verify unsupported capability proposal halts execution with ACTION_VALIDATION_FAILED.
        """
        self.transport.default_response = json.dumps({
            "status": "UNSUPPORTED",
            "clarification_message": "ARC does not support the requested capability."
        })

        # 1. process_command halts cleanly
        res = self.engine.process_command("fly drone")
        self.assertIn("ARC does not support the requested capability", res)

        # 2. process_command_to_result produces structured failure
        res_obj = self.engine.process_command_to_result("fly drone")
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED)
        self.assertEqual(res_obj.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("ARC does not support the requested capability", res_obj.message)

    def test_invalid_proposal_halts_engine_with_invalid_proposal_status(self):
        """
        Verify malformed / invalid proposal halts engine with ACTION_VALIDATION_FAILED
        and proposal_status = ProposalStatus.INVALID in StepExecutionResult.
        """
        self.transport.default_response = json.dumps({
            "status": "INVALID",
            "clarification_message": "Invalid request schema received."
        })

        # Structured step execution within an active request lifecycle reflects ProposalStatus.INVALID
        self.engine._request_proposals = {}
        self.engine._request_failures = {}
        try:
            is_valid, err = self.engine._preflight_check_action("corrupt request", step_index=1)
            self.assertFalse(is_valid)
            self.assertIn("Invalid", err)

            step_res = self.engine._execute_single_action_structured("corrupt request", step_index=1)
            self.assertFalse(step_res.success)
            self.assertEqual(step_res.execution_status, ExecutionStatus.FAILED)
            self.assertEqual(step_res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertEqual(step_res.proposal_status, ProposalStatus.INVALID)
        finally:
            self.engine._request_proposals = None
            self.engine._request_failures = None

    def test_transport_timeout_error_mapping(self):
        """
        Verify TransportTimeoutError maps to FailureCategory.TIMEOUT and proposal_status = None.
        """
        self.transport.error_to_raise = TransportTimeoutError("Gemini reasoning request timed out after 10000ms")

        # 1. process_command_to_result
        res_obj = self.engine.process_command_to_result("prepare dev environment")
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED)
        self.assertEqual(res_obj.failure_category, FailureCategory.TIMEOUT)
        self.assertIn("timed out", res_obj.message.lower())

        # 2. Within an active request lifecycle, preflight records timeout and structured step execution consumes it
        self.engine._request_proposals = {}
        self.engine._request_failures = {}
        try:
            is_valid, err = self.engine._preflight_check_action("prepare dev environment", step_index=1)
            self.assertFalse(is_valid)
            self.assertIn("timed out", err.lower())

            step_res = self.engine._execute_single_action_structured("prepare dev environment", step_index=1)
            self.assertFalse(step_res.success)
            self.assertEqual(step_res.execution_status, ExecutionStatus.FAILED)
            self.assertEqual(step_res.failure_category, FailureCategory.TIMEOUT)
            self.assertIsNone(step_res.proposal_status)
        finally:
            self.engine._request_proposals = None
            self.engine._request_failures = None

    def test_transport_error_mapping(self):
        """
        Verify TransportError maps to FailureCategory.REASONING_FAILED and proposal_status = None.
        """
        self.transport.error_to_raise = TransportError("Network connection reset by peer")

        # 1. process_command_to_result
        res_obj = self.engine.process_command_to_result("prepare dev environment")
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED)
        self.assertEqual(res_obj.failure_category, FailureCategory.REASONING_FAILED)
        self.assertIn("transport failure", res_obj.message.lower())

        # 2. Within an active request lifecycle, preflight records REASONING_FAILED and structured step execution consumes it
        self.engine._request_proposals = {}
        self.engine._request_failures = {}
        try:
            is_valid, err = self.engine._preflight_check_action("prepare dev environment", step_index=1)
            self.assertFalse(is_valid)
            self.assertIn("transport failure", err.lower())

            step_res = self.engine._execute_single_action_structured("prepare dev environment", step_index=1)
            self.assertFalse(step_res.success)
            self.assertEqual(step_res.execution_status, ExecutionStatus.FAILED)
            self.assertEqual(step_res.failure_category, FailureCategory.REASONING_FAILED)
            self.assertIsNone(step_res.proposal_status)
        finally:
            self.engine._request_proposals = None
            self.engine._request_failures = None

    # -------------------------------------------------------------------------
    # 4. Fallback Prohibition & Chain Safety Tests
    # -------------------------------------------------------------------------

    @patch("executor.Executor.execute_app")
    @patch("executor.Executor.execute_file")
    @patch("executor.Executor.execute_website")
    def test_no_deterministic_fallback_after_reasoning_failure(
        self, mock_web, mock_file, mock_app
    ):
        """
        Verify ARC does NOT fall back to deterministic guessing or random app execution
        after a reasoning failure.
        """
        self.transport.error_to_raise = TransportError("Provider unavailable")

        res = self.engine.process_command("prepare dev environment")
        self.assertIn("transport failure", res.lower())

        # No executors should have been called
        mock_app.assert_not_called()
        mock_file.assert_not_called()
        mock_web.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_whole_chain_preflight_blocks_early_actions_when_later_step_fails_reasoning(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        Verify that in a compound chain, if a later step fails preflight reasoning (e.g. UNSUPPORTED),
        earlier valid steps are NOT executed.
        """
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        # Configure transport to reject "fly drone"
        self.transport.default_response = json.dumps({
            "status": "UNSUPPORTED",
            "clarification_message": "ARC does not support the requested capability."
        })

        # Step 1: open notepad (valid fast-path)
        # Step 2: fly drone (unsupported reasoning goal)
        res = self.engine.process_command("open notepad then fly drone")

        # Step 1 must NOT have executed
        mock_launch.assert_not_called()

        # Chain reported stopped at step 2 with 0 completed actions
        self.assertIn("Chain stopped at step 2 of 2", res)
        self.assertIn("Completed: 0 actions", res)
        self.assertIn("ARC does not support the requested capability", res)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_compound_chain_multiple_reasoning_steps_independent_proposals(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        Verify a compound command with multiple reasoning steps associates each step with its
        own independent proposal and reuses each during execution without regeneration.
        """
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        response_step1 = json.dumps({
            "status": "PROPOSED",
            "reasoning_summary": "Step 1 setup.",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        response_step2 = json.dumps({
            "status": "PROPOSED",
            "reasoning_summary": "Step 2 setup.",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.transport.responses = [response_step1, response_step2]

        res = self.engine.process_command("prepare dev environment then prepare project for demonstration")

        # Preflight called transport exactly twice (once per reasoning step)
        self.assertEqual(len(self.transport.recorded_payloads), 2)
        # Execution executed both without calling transport again
        self.assertEqual(mock_launch.call_count, 2)
        self.assertIn("Completed 2 actions successfully", res)
        # Handoff cache cleared
        self.assertIsNone(self.engine._request_proposals)

    # -------------------------------------------------------------------------
    # 5. State Continuity Tests
    # -------------------------------------------------------------------------

    def test_verified_context_not_updated_on_reasoning_or_preflight_failure(self):
        """
        Verify context store is not updated when reasoning or preflight fails.
        """
        self.transport.error_to_raise = TransportTimeoutError("Timeout")

        # Execute failing reasoning command
        self.engine.process_command("prepare dev environment")

        ctx = self.engine.context_store.get_context()
        self.assertIsNone(ctx.active_app)
        self.assertIsNone(ctx.last_opened_app)
        self.assertIsNone(ctx.last_execution_status)

    # -------------------------------------------------------------------------
    # 6. Lifecycle Ownership & State Isolation Regression Tests
    # -------------------------------------------------------------------------

    def test_preflight_check_action_directly_does_not_initialize_request_proposals(self):
        """
        Verify calling _preflight_check_action directly does not initialize
        _request_proposals or leave behind orphaned proposal state.
        """
        self.assertIsNone(self.engine._request_proposals)
        is_valid, _ = self.engine._preflight_check_action("prepare dev environment", step_index=1)
        # Reasoner may have proposed, but internal helper must not own lifecycle initialization
        self.assertIsNone(self.engine._request_proposals)

    def test_preflight_check_action_directly_does_not_initialize_request_failures(self):
        """
        Verify calling _preflight_check_action directly with transport error does not
        initialize _request_failures or leave behind orphaned failure state.
        """
        self.transport.error_to_raise = TransportTimeoutError("Timeout")
        self.assertIsNone(self.engine._request_failures)
        is_valid, err = self.engine._preflight_check_action("prepare dev environment", step_index=1)
        self.assertFalse(is_valid)
        self.assertIsNone(self.engine._request_failures)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_request_state_cleared_after_successful_and_failed_commands(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        Verify _request_proposals and _request_failures are cleaned up (None)
        after both successful and failing commands across entry points.
        """
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )
        self.transport.default_response = json.dumps({
            "status": "PROPOSED",
            "reasoning_summary": "App launch.",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })

        # 1. Successful command (process_command)
        self.engine.process_command("prepare dev environment")
        self.assertIsNone(self.engine._request_proposals)
        self.assertIsNone(self.engine._request_failures)

        # 2. Failed command - Transport Timeout (process_command)
        self.transport.error_to_raise = TransportTimeoutError("Timeout")
        self.engine.process_command("prepare dev environment")
        self.assertIsNone(self.engine._request_proposals)
        self.assertIsNone(self.engine._request_failures)

        # 3. Failed command - Transport Error (process_command_to_result)
        self.transport.error_to_raise = TransportError("Connection reset")
        self.engine.process_command_to_result("prepare dev environment")
        self.assertIsNone(self.engine._request_proposals)
        self.assertIsNone(self.engine._request_failures)

        # 4. Failed command - Unsupported proposal (process_command)
        self.transport.error_to_raise = None
        self.transport.default_response = json.dumps({
            "status": "UNSUPPORTED",
            "clarification_message": "Unsupported capability"
        })
        self.engine.process_command("fly drone")
        self.assertIsNone(self.engine._request_proposals)
        self.assertIsNone(self.engine._request_failures)


if __name__ == "__main__":
    unittest.main()
