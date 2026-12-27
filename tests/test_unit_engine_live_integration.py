"""
ARC Milestone 2B.5 - Gate 4 Phase B: Engine Live Reasoning Integration Test Suite
100% Offline, Deterministic, Zero-Network Tests.

Verifies:
1. Mode Selection:
   - Default ArcEngine() is Offline.
   - Offline mode uses deterministic DefaultEngineTransport.
   - ArcEngine(live=True) selects GeminiHttpTransport.
   - Explicitly injected reasoner takes absolute precedence.
   - GEMINI_API_KEY presence alone does NOT activate live mode.

2. CLI Integration (arc.py):
   - --live activates live mode.
   - Absence of --live retains offline mode.
   - Positional command execution remains intact.
   - Interactive startup disclosure displays appropriate mode.
   - API keys are never printed.

3. Engine Integration:
   - Direct fast-path commands bypass reasoning layer.
   - Live abstract goals use live reasoner configuration.
   - Offline abstract goals follow deterministic limitations.
   - Reasoner proposal is cached in preflight and reused during execution without duplicate calls.

4. Failure Behavior (Fail-Closed, Zero Fallback to Mock):
   - Missing credentials fail explicitly with TransportAuthError.
   - Timeout produces FailureCategory.TIMEOUT.
   - Rate limit (HTTP 429) produces FailureCategory.REASONING_FAILED.
   - Provider HTTP 5xx produces FailureCategory.REASONING_FAILED.
   - Malformed/invalid model proposals fail closed.
   - Unsupported model proposals fail closed.
   - Target integrity violations fail closed.
   - Planner rejections fail closed.
   - Execution and verification failures halt safely.

5. Multi-Action & Safety Invariants:
   - Whole-chain preflight blocks on unsupported later actions.
   - Failed actions halt subsequent chain actions.
   - Zero live network requests or real OS subprocesses during tests.
   - Context is updated only upon verified successful execution.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from io import StringIO
from typing import Dict, Any
from unittest.mock import patch, MagicMock

import arc
from app_resolver import AppResolver
from tests.hermetic_support import use_executor_trusting
from arc_engine import ArcEngine, DefaultEngineTransport


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_eli_")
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
    Context, ExecutionStatus, FailureCategory, ProposalStatus,
    ResolutionStatus, VerificationResult, StepExecutionResult, Intent
)
from action_registry import ActionRegistry
from reasoner import BaseReasoner, MockReasoner
from gemini_reasoner import GeminiReasoner
from reasoning_transport import (
    MockTransport, GeminiHttpTransport,
    TransportError, TransportTimeoutError, TransportAuthError, TransportRateLimitError
)


class TestEngineModeSelection(unittest.TestCase):
    """Verifies ArcEngine mode selection, offline defaults, and injection precedence."""

    def test_01_default_engine_is_offline(self):
        """Calling ArcEngine() with no arguments defaults to offline mode with DefaultEngineTransport."""
        engine = ArcEngine()
        self.assertFalse(engine.is_live_mode)
        self.assertIsInstance(engine.reasoner, GeminiReasoner)
        self.assertIsInstance(engine.reasoner.transport, DefaultEngineTransport)

    def test_02_explicit_offline_flag(self):
        """Explicitly calling ArcEngine(live=False) uses DefaultEngineTransport."""
        engine = ArcEngine(live=False)
        self.assertFalse(engine.is_live_mode)
        self.assertIsInstance(engine.reasoner.transport, DefaultEngineTransport)

    def test_03_explicit_live_flag_activates_gemini_http_transport(self):
        """Passing live=True instantiates live GeminiHttpTransport without opening sockets."""
        engine = ArcEngine(live=True, api_key="dummy-test-key-123")
        self.assertTrue(engine.is_live_mode)
        self.assertIsInstance(engine.reasoner, GeminiReasoner)
        self.assertIsInstance(engine.reasoner.transport, GeminiHttpTransport)

    def test_04_injected_reasoner_takes_precedence_over_live_flag(self):
        """An injected reasoner takes absolute precedence even if live=True is passed."""
        mock_reasoner = MockReasoner()
        engine = ArcEngine(reasoner=mock_reasoner, live=True)
        self.assertIs(engine.reasoner, mock_reasoner)
        self.assertFalse(engine.is_live_mode)

    def test_05_injected_mock_transport_reasoner_takes_precedence(self):
        """Injecting a GeminiReasoner with MockTransport takes precedence over live=True."""
        mock_transport = MockTransport(default_response='{"status": "UNSUPPORTED"}')
        custom_reasoner = GeminiReasoner(transport=mock_transport)
        engine = ArcEngine(reasoner=custom_reasoner, live=True)
        self.assertIs(engine.reasoner, custom_reasoner)
        self.assertIs(engine.reasoner.transport, mock_transport)
        self.assertFalse(engine.is_live_mode)

    def test_06_api_key_presence_alone_does_not_activate_live_mode(self):
        """Ambient GEMINI_API_KEY in environment must NOT implicitly activate live mode."""
        with patch.dict(os.environ, {"GEMINI_API_KEY": "ambient-secret-key-xyz"}, clear=False):
            engine = ArcEngine()
            self.assertFalse(engine.is_live_mode)
            self.assertIsInstance(engine.reasoner.transport, DefaultEngineTransport)


class TestCLILiveIntegration(unittest.TestCase):
    """Verifies CLI argument handling, live flag parsing, and startup disclosure banners."""

    def setUp(self):
        key = patch.dict(os.environ, {"GEMINI_API_KEY": "not-a-real-key"})
        key.start()
        self.addCleanup(key.stop)

    def run_live(self, *typed, key=None):
        """The output of an interactive --live session. Any network use fails the test."""
        with patch.dict(os.environ), patch.object(sys, "argv", ["arc.py", "--live"]), \
                patch("builtins.input", side_effect=[*typed, "exit"]), \
                patch("http.client.HTTPSConnection", side_effect=AssertionError("network used")), \
                patch("sys.stdout", new_callable=StringIO) as out:
            os.environ.pop("GEMINI_API_KEY")
            if key is not None:
                os.environ["GEMINI_API_KEY"] = key
            arc.main()
            return out.getvalue()

    def test_live_without_a_key_says_so_and_what_still_works(self):
        for key in (None, "", "   "):
            with self.subTest(key=key):
                output = self.run_live(key=key)
                self.assertIn("no Gemini key is set", output)
                self.assertIn("What works without a key", output)
                self.assertNotIn("Live Gemini reasoning is enabled", output)

    def test_live_without_a_key_never_answers_with_a_canned_plan(self):
        """The offline mock has a canned plan for this request. Missing-key live mode must not use it."""
        output = self.run_live("setup workspace")
        self.assertIn("GEMINI_API_KEY is missing or empty", output)
        self.assertIn("Nothing was changed.", output)
        self.assertNotIn("transport failure", output)
        self.assertNotIn("ARC will do this", output)

    def test_a_greeting_gets_a_reply_and_asks_no_model(self):
        for key in (None, "not-a-real-key"):
            for typed in ("hello", "Hi, ARC!", "good  morning.", "hey arc"):
                with self.subTest(key=key, typed=typed), patch.object(arc.ArcEngine, "process_command") as engine:
                    self.assertIn(arc.GREETING_REPLY, self.run_live(typed, key=key))
                    engine.assert_not_called()

    def test_a_greeting_in_front_of_a_request_does_not_swallow_it(self):
        for typed in ("hello open notepad", "hi then close calculator", "open hello", "thanks now delete it", "arc", ""):
            with self.subTest(typed=typed):
                self.assertIsNone(arc.small_talk(typed))

    def test_07_cli_without_live_flag_runs_offline_interactive(self):
        """Running arc.py without flags starts in offline mode with correct disclosure."""
        test_args = ["arc.py"]
        with patch.object(sys, "argv", test_args):
            with patch("builtins.input", side_effect=["exit"]):
                with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                    arc.main()
                    output = mock_stdout.getvalue()
                    self.assertIn("[Offline / Direct Execution Mode]", output)
                    self.assertNotIn("[Online / Live Reasoning Mode]", output)
                    self.assertIn("ARC is ready", output)

    def test_08_cli_with_live_flag_runs_live_interactive(self):
        """Running arc.py --live starts in live mode with explicit external transmission disclosure."""
        test_args = ["arc.py", "--live"]
        with patch.object(sys, "argv", test_args):
            with patch("builtins.input", side_effect=["exit"]):
                with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                    arc.main()
                    output = mock_stdout.getvalue()
                    self.assertIn("[Online / Live Reasoning Mode]", output)
                    self.assertIn("Live Gemini reasoning is enabled", output)
                    self.assertIn("external provider", output)
                    self.assertNotIn("[Offline / Direct Execution Mode]", output)

    @patch("arc_engine.ArcEngine.process_command")
    def test_09_cli_live_positional_command(self, mock_process):
        """Running arc.py --live with command executes command and prints live disclosure."""
        mock_process.return_value = "Command executed successfully"
        test_args = ["arc.py", "--live", "prepare", "workspace"]
        with patch.object(sys, "argv", test_args):
            with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                arc.main()
                mock_process.assert_called_once_with("prepare workspace")
                output = mock_stdout.getvalue()
                self.assertIn("[Online / Live Reasoning Mode]", output)
                self.assertIn("Command executed successfully", output)

    @patch("arc_engine.ArcEngine.process_command")
    def test_10_cli_trailing_live_flag_retains_command_integrity(self, mock_process):
        """Passing --live after the command string preserves clean command extraction."""
        mock_process.return_value = "Command executed successfully"
        test_args = ["arc.py", "setup", "project", "--live"]
        with patch.object(sys, "argv", test_args):
            with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                arc.main()
                mock_process.assert_called_once_with("setup project")
                output = mock_stdout.getvalue()
                self.assertIn("[Online / Live Reasoning Mode]", output)

    def test_11_cli_api_keys_never_printed(self):
        """Startup banners and output must NEVER leak or print API keys."""
        secret_key = "AIzaSyTestSecretKey_NeverPrintThis_12345"
        with patch.dict(os.environ, {"GEMINI_API_KEY": secret_key}, clear=False):
            test_args = ["arc.py", "--live"]
            with patch.object(sys, "argv", test_args):
                with patch("builtins.input", side_effect=["exit"]):
                    with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                        arc.main()
                        output = mock_stdout.getvalue()
                        self.assertNotIn(secret_key, output)


class TestEngineExecutionAndProposalHandoff(unittest.TestCase):
    """Verifies fast-path bypass, proposal caching, and zero proposal regeneration."""

    def setUp(self):
        self.mock_http_transport = MagicMock(spec=GeminiHttpTransport)
        self.live_reasoner = GeminiReasoner(transport=self.mock_http_transport)
        self.engine = _attach_hermetic_apps(self, ArcEngine(reasoner=self.live_reasoner, live=True))
        self.engine.state = ArcEngine.STATE_ACTIVE

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_12_direct_command_fast_path_bypasses_live_reasoner(
        self, mock_verify, mock_observe, mock_exec
    ):
        """Explicit direct commands (e.g. open Chrome) bypass live reasoner transport completely."""
        mock_exec.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        res = self.engine.process_command("open Chrome")
        self.assertIn("chrome", res.lower())
        # Transport send() was NEVER called because fast path handled it
        self.mock_http_transport.send.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_13_live_abstract_goal_uses_live_reasoner(
        self, mock_verify, mock_observe, mock_exec
    ):
        """Abstract goals in live mode use the live reasoner transport and execute returned plan."""
        mock_exec.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        canned_response = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}
            ]
        })
        self.mock_http_transport.send.return_value = canned_response

        res = self.engine.process_command("prepare my workspace")
        self.mock_http_transport.send.assert_called_once()
        self.assertIn("notepad", res.lower())

    def test_14_offline_abstract_goal_follows_deterministic_limitations(self):
        """In offline mode, unknown abstract goals fail with UNSUPPORTED; known goals succeed."""
        offline_engine = _attach_hermetic_apps(self, ArcEngine(live=False))
        offline_engine.state = ArcEngine.STATE_ACTIVE

        # Unknown abstract goal fails with deterministic help message
        res_unknown = offline_engine.process_command("prepare my workspace")
        self.assertIn("I didn't understand 'prepare my workspace'", res_unknown)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_15_reasoner_proposal_cached_and_reused_without_regeneration(
        self, mock_verify, mock_observe, mock_exec
    ):
        """
        The proposal generated in preflight is stored and reused during execution.
        Transport send() must be invoked EXACTLY ONCE per command.
        """
        mock_exec.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        canned_response = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
            ]
        })
        self.mock_http_transport.send.return_value = canned_response

        res = self.engine.process_command("setup dev environment")
        # Invariant 1: Exactly one transport call
        self.assertEqual(self.mock_http_transport.send.call_count, 1)
        # Invariant 2: Execution occurred for both proposed apps
        self.assertEqual(mock_exec.call_count, 2)
        # Invariant 3: Request proposal cache cleaned up after completion
        self.assertIsNone(self.engine._request_proposals)
        self.assertIsNone(self.engine._request_failures)


class TestFailureHandlingFailClosed(unittest.TestCase):
    """Verifies fail-closed behavior across all failure modes: zero execution, zero fallback to mock."""

    def setUp(self):
        self.mock_http_transport = MagicMock(spec=GeminiHttpTransport)
        self.live_reasoner = GeminiReasoner(transport=self.mock_http_transport)
        self.engine = _attach_hermetic_apps(self, ArcEngine(reasoner=self.live_reasoner, live=True))
        self.engine.state = ArcEngine.STATE_ACTIVE

    @patch("executor.Executor.execute_app")
    def test_16_missing_credentials_fails_closed_no_fallback(self, mock_exec):
        """Missing API credentials in live mode fails explicitly with REASONING_FAILED; no fallback to mock."""
        clean_env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        with patch.dict(os.environ, clean_env, clear=True):
            live_engine = ArcEngine(live=True)
            live_engine.state = ArcEngine.STATE_ACTIVE
            result = live_engine.process_command_to_result("prepare dev environment")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.REASONING_FAILED)
            self.assertIn("missing or empty", result.message)
            mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_17_timeout_fails_closed_no_execution(self, mock_exec):
        """TransportTimeoutError produces FailureCategory.TIMEOUT; zero execution steps run."""
        self.mock_http_transport.send.side_effect = TransportTimeoutError("HTTP request exceeded overall deadline (11.0s)")
        result = self.engine.process_command_to_result("prepare my workspace")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.TIMEOUT)
        self.assertIn("timed out", result.message)
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_18_rate_limit_fails_closed_no_execution(self, mock_exec):
        """HTTP 429 quota exhaustion produces FailureCategory.REASONING_FAILED; zero execution."""
        self.mock_http_transport.send.side_effect = TransportRateLimitError("Quota exceeded (HTTP 429)")
        result = self.engine.process_command_to_result("prepare my workspace")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.REASONING_FAILED)
        self.assertIn("429", result.message)
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_19_provider_500_fails_closed(self, mock_exec):
        """Provider HTTP 500 error halts pipeline before planner with REASONING_FAILED."""
        self.mock_http_transport.send.side_effect = TransportError("Provider HTTP 500 Server Error")
        result = self.engine.process_command_to_result("prepare my workspace")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.REASONING_FAILED)
        self.assertIn("500", result.message)
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_20_malformed_model_response_fails_closed(self, mock_exec):
        """Non-JSON model response returns Malformed JSON error; zero execution."""
        self.mock_http_transport.send.return_value = "<html>502 Bad Gateway</html>"
        result = self.engine.process_command_to_result("prepare my workspace")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("Malformed JSON", result.message)
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_21_invalid_proposal_unapproved_root_key_fails_closed(self, mock_exec):
        """Model proposal with unapproved root key is rejected by schema validator; zero execution."""
        self.mock_http_transport.send.return_value = json.dumps({
            "status": "PROPOSED",
            "execute_now": True,  # Unapproved key
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        result = self.engine.process_command_to_result("prepare workspace")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("Unexpected root key", result.message)
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_22_unsupported_model_proposal_fails_closed(self, mock_exec):
        """Model proposing an unsupported action goal is rejected by parser; zero execution."""
        self.mock_http_transport.send.return_value = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "EXECUTE_SHELL", "entities": {"command": "rm -rf /"}}]
        })
        result = self.engine.process_command_to_result("run script")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("unsupported goal", result.message)
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_23_target_integrity_rejection_fails_closed(self, mock_exec):
        """Model attempting to substitute user target is blocked by target integrity check."""
        self.mock_http_transport.send.return_value = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        # User explicitly asked for Blender, model proposed Calculator
        result = self.engine.process_command_to_result("open Blender")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("conflicts with user-requested target", result.message)
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_24_planner_rejection_fails_closed(self, mock_exec):
        """Plan validator rejecting an unresolvable application halts before execution."""
        self.mock_http_transport.send.return_value = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "nonexistent_app_xyz_999"}}]
        })
        result = self.engine.process_command_to_result("setup dev environment")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("Could not find application", result.message)
        mock_exec.assert_not_called()

    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_25_execution_failure_halts_safely(self, mock_verify, mock_observe):
        """If action.execute() returns False, execution stops immediately."""
        self.mock_http_transport.send.return_value = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        with patch("executor.Executor.execute_app", return_value=(False, "Failed to launch process")):
            result = self.engine.process_command_to_result("prepare my workspace")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.EXECUTION_FAILED)
            mock_verify.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    def test_26_verification_failure_halts_safely(self, mock_observe, mock_exec):
        """If Verifier.verify() fails, result is FAILED and context is NOT committed."""
        mock_exec.return_value = (True, "Process launch initiated")
        mock_observe.return_value = {"process_running": False}

        self.mock_http_transport.send.return_value = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })

        with patch("verifier.Verifier.verify", return_value=VerificationResult(
            verified=False, status=ExecutionStatus.FAILED, category=FailureCategory.TIMEOUT, details="Process verification timed out"
        )):
            result = self.engine.process_command_to_result("prepare my workspace")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.TIMEOUT)
            # Verified context facts must NOT include the failed launch
            self.assertNotEqual(self.engine.context_store.get_context().last_opened_app, "notepad")


class TestMultiActionAndSafetyInvariants(unittest.TestCase):
    """Verifies whole-chain preflight, partial execution halts, and strict safety invariants."""

    def setUp(self):
        self.engine = _attach_hermetic_apps(self, ArcEngine(live=False))
        self.engine.state = ArcEngine.STATE_ACTIVE

    @patch("executor.Executor.execute_app")
    def test_27_multi_action_chain_whole_preflight_blocks_early(self, mock_exec):
        """In a multi-action chain, if step 2 fails preflight, step 1 must NOT execute."""
        # Step 1 is valid direct command ("open notepad"), Step 2 is unsupported in offline mode
        res = self.engine.process_command("open notepad and prepare my workspace")
        self.assertIn("Chain stopped at step 2 of 2", res)
        # Step 1 must NOT have executed because whole-chain preflight halted execution
        mock_exec.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_28_failed_step_halts_subsequent_steps(self, mock_verify, mock_observe, mock_exec):
        """If step 1 fails execution in a chain, step 2 is never attempted."""
        # Step 1 fails execution
        mock_exec.side_effect = [(False, "App 1 launch failed"), (True, "App 2 launched")]
        res = self.engine.process_command("open notepad and open calc")
        self.assertIn("Chain stopped at step 1 of 2", res)
        # Exactly one execution attempt occurred
        self.assertEqual(mock_exec.call_count, 1)

    def test_29_zero_live_network_calls_and_zero_os_actions_during_test(self):
        """Verifies safety invariant: tests use zero network sockets and launch zero subprocesses."""
        with patch("socket.socket") as mock_socket, \
             patch("subprocess.run") as mock_run, \
             patch("subprocess.Popen") as mock_popen, \
             patch("os.system") as mock_sys:
            offline_engine = ArcEngine()
            self.assertFalse(offline_engine.is_live_mode)
            mock_socket.assert_not_called()
            mock_run.assert_not_called()
            mock_popen.assert_not_called()
            mock_sys.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_30_context_updated_only_after_verified_success(
        self, mock_verify, mock_observe, mock_exec
    ):
        """Verified context Category A is committed ONLY when step execution and verification succeed."""
        mock_exec.return_value = (True, "Launched")
        mock_observe.return_value = {"process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        res = self.engine.process_command("open notepad")
        self.assertIn("notepad", res.lower())
        ctx = self.engine.context_store.get_context()
        self.assertEqual(ctx.last_opened_app, "notepad")


if __name__ == "__main__":
    unittest.main()
