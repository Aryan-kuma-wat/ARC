"""
Unit and integration tests for ARC Sub-Milestone 2B.4B: Reasoning Input Hardening.
Covers:
1. Raw reasoning response payload size limits (64 KB UTF-8, byte vs char count, json.loads not called).
2. Deterministic entity resolution on model-generated actions (all 9 required cases).
3. Engine-level preflight and execution boundary integration.
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from app_resolver import AppResolver
from models import (
    Context,
    Intent,
    ReasoningProposal,
    ProposalStatus,
    ResolutionStatus,
    ExecutionStatus,
    FailureCategory,
    VerificationResult,
)
from gemini_reasoner import (
    parse_and_validate_proposal,
    MAX_RAW_RESPONSE_BYTES,
)
from context_resolver import ContextResolver
from arc_engine import ArcEngine
from reasoning_transport import ReasoningTransport
from tests.hermetic_support import use_executor_trusting


class DummyTransport(ReasoningTransport):
    """Configurable transport for testing reasoner responses"""

    def __init__(self, response_text: str = ""):
        self.response_text = response_text
        self.send_call_count = 0

    def send(self, payload: dict) -> str:
        self.send_call_count += 1
        return self.response_text


def _make_hermetic_engine(testcase: unittest.TestCase, **engine_kwargs) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_rih_")
    testcase.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
    for name in ("notepad.exe", "calc.exe", "cmd.exe", "chrome.exe", "msedge.exe", "Code.exe", "WINWORD.EXE"):
        with open(os.path.join(tmp_dir, name), "wb") as f:
            f.write(b"MZ")
    resolver = AppResolver(
        trusted_roots=(tmp_dir,),
        app_index={
            "notepad": os.path.join(tmp_dir, "notepad.exe"),
            "calc": os.path.join(tmp_dir, "calc.exe"),
            "calculator": os.path.join(tmp_dir, "calc.exe"),
            "cmd": os.path.join(tmp_dir, "cmd.exe"),
            "command prompt": os.path.join(tmp_dir, "cmd.exe"),
            "chrome": os.path.join(tmp_dir, "chrome.exe"),
            "google chrome": os.path.join(tmp_dir, "chrome.exe"),
            "edge": os.path.join(tmp_dir, "msedge.exe"),
            "visual studio code": os.path.join(tmp_dir, "Code.exe"),
            "word": os.path.join(tmp_dir, "WINWORD.EXE"),
            "microsoft word": os.path.join(tmp_dir, "WINWORD.EXE"),
        },
        start_menu_roots=[],
        install_roots=[],
        path_dirs=[],
        uwp_index={},
        enable_execution_alias=False,
    )
    engine = ArcEngine(**engine_kwargs)
    engine.app_resolver = resolver
    engine.planner.app_resolver = resolver
    use_executor_trusting(engine, resolver)
    return engine


class TestReasoningResponseSizeLimit(unittest.TestCase):
    """Tests for raw reasoning response byte-level size limits (64 KB = 65,536 bytes UTF-8)"""

    def _make_valid_json(self, padding_len: int) -> str:
        """Helper to construct a valid PROPOSED response with exact length padding via whitespace"""
        prefix = '{"status": "PROPOSED",'
        suffix = ' "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]}'
        current_len = len(prefix.encode("utf-8")) + len(suffix.encode("utf-8"))
        spaces_needed = padding_len - current_len
        if spaces_needed < 0:
            raise ValueError(f"Base JSON is already longer ({current_len}) than target ({padding_len})")
        return prefix + (" " * spaces_needed) + suffix

    def test_payload_below_limit_accepted(self):
        """A valid response below 64 KB (65,535 bytes) must be parsed and accepted."""
        raw_json = self._make_valid_json(MAX_RAW_RESPONSE_BYTES - 1)
        self.assertEqual(len(raw_json.encode("utf-8")), 65535)

        proposal = parse_and_validate_proposal(raw_json)
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 1)
        self.assertEqual(proposal.proposed_intents[0].entities["target_app"], "calc")

    def test_payload_exact_limit_accepted(self):
        """A valid response of exactly 65,536 bytes UTF-8 must be parsed and accepted."""
        raw_json = self._make_valid_json(MAX_RAW_RESPONSE_BYTES)
        self.assertEqual(len(raw_json.encode("utf-8")), 65536)

        proposal = parse_and_validate_proposal(raw_json)
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 1)

    def test_payload_one_byte_over_limit_rejected(self):
        """A response of 65,537 bytes UTF-8 must be rejected with ProposalStatus.INVALID."""
        # 65537 ASCII characters = 65537 UTF-8 bytes
        oversized = " " * (MAX_RAW_RESPONSE_BYTES + 1)
        self.assertEqual(len(oversized.encode("utf-8")), 65537)

        proposal = parse_and_validate_proposal(oversized)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn(f"maximum payload size of {MAX_RAW_RESPONSE_BYTES} bytes", proposal.clarification_message)

    def test_multibyte_utf8_measured_by_bytes_not_characters(self):
        """
        Multibyte characters must be measured by UTF-8 byte length, not Python char count.
        Euro sign (€) is 1 char in Python, but 3 bytes in UTF-8.
        22,000 chars * 3 bytes/char = 66,000 bytes > 65,536 bytes.
        """
        # 22,000 euro signs = 22,000 chars, but 66,000 bytes
        char_count = 22000
        multibyte_str = "€" * char_count
        self.assertEqual(len(multibyte_str), 22000)
        self.assertEqual(len(multibyte_str.encode("utf-8")), 66000)

        proposal = parse_and_validate_proposal(multibyte_str)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("maximum payload size of 65536 bytes", proposal.clarification_message)

    @patch("json.loads")
    def test_json_loads_not_called_when_oversized(self, mock_json_loads):
        """Verify json.loads() is never called if raw response byte size exceeds limit."""
        oversized = '{"status": "PROPOSED"}' + (" " * 65536)
        self.assertGreater(len(oversized.encode("utf-8")), MAX_RAW_RESPONSE_BYTES)

        proposal = parse_and_validate_proposal(oversized)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        mock_json_loads.assert_not_called()

    def test_oversized_payload_not_leaked_in_error_message(self):
        """Verify oversized payloads or sensitive contents are never leaked in error message."""
        secret_content = "SECRET_TOKEN_DO_NOT_LEAK_" * 3000
        self.assertGreater(len(secret_content.encode("utf-8")), MAX_RAW_RESPONSE_BYTES)

        proposal = parse_and_validate_proposal(secret_content)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertNotIn("SECRET_TOKEN", proposal.clarification_message)
        self.assertEqual(
            proposal.clarification_message,
            f"Reasoning response exceeds maximum payload size of {MAX_RAW_RESPONSE_BYTES} bytes."
        )


class TestEntityAmbiguityAndResolution(unittest.TestCase):
    """
    Tests covering all 9 required cases of model-generated entity ambiguity & resolution.
    1. Empty target
    2. Missing target
    3. Generic target without context
    4. Pronoun without context
    5. Pronoun with verified context
    6. Ambiguous context (multiple candidates)
    7. Unavailable context (type mismatch)
    8. Valid explicit target
    9. Target conflicting with verified context / system invariants
    """

    def setUp(self):
        self.resolver = ContextResolver()

    # Case 1: Empty target
    def test_case1_empty_target_rejected_by_reasoner(self):
        """Model proposal with empty target entity must be rejected as INVALID."""
        raw = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": ""}}]
        })
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("cannot be empty or whitespace-only", proposal.clarification_message)

    # Case 2: Missing target
    def test_case2_missing_target_rejected_by_reasoner(self):
        """Model proposal with missing required entity must be rejected as INVALID."""
        raw = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {}}]
        })
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("missing required entity", proposal.clarification_message)

    # Case 3: Generic target without context
    def test_case3_generic_target_without_context_returns_unavailable(self):
        """Generic targets ('app', 'file', 'website') with empty context return UNAVAILABLE."""
        empty_ctx = Context()

        for generic_ref, goal, key in [
            ("app", "OPEN_APP", "target_app"),
            ("file", "OPEN_FILE", "path_ref"),
            ("website", "OPEN_WEBSITE", "website"),
            ("browser", "OPEN_IN_BROWSER", "browser"),
        ]:
            intent = Intent(goal=goal, entities={key: generic_ref})
            enriched, res = self.resolver.resolve(intent, empty_ctx)
            self.assertEqual(
                res.status,
                ResolutionStatus.UNAVAILABLE,
                f"Expected UNAVAILABLE for {generic_ref}"
            )
            self.assertIn(f"Could not resolve reference '{generic_ref}'", res.clarification_message)

    # Case 4: Pronoun without context
    def test_case4_pronoun_without_context_returns_unavailable(self):
        """Pronoun references ('it', 'this', 'that') with empty context return UNAVAILABLE."""
        empty_ctx = Context()

        for pronoun in ["it", "this", "that"]:
            intent = Intent(goal="OPEN_APP", entities={"target_app": pronoun})
            enriched, res = self.resolver.resolve(intent, empty_ctx)
            self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
            self.assertIn(f"Could not resolve reference '{pronoun}'", res.clarification_message)

    # Case 5: Pronoun with verified context
    def test_case5_pronoun_with_verified_context_resolved(self):
        """Pronoun reference ('it') with verified active_app resolves and enriches intent."""
        ctx = Context(active_app="notepad")
        intent = Intent(goal="OPEN_APP", entities={"target_app": "it"})

        enriched, res = self.resolver.resolve(intent, ctx)
        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(res.resolved_entity, "notepad")
        self.assertEqual(enriched.entities.get("target_app"), "notepad")

    # Case 6: Ambiguous context (multiple candidates)
    def test_case6_ambiguous_context_multiple_candidates(self):
        """Generic reference with multiple candidate items in context returns AMBIGUOUS."""
        ctx = Context(
            active_app="notepad",
            last_referenced_file="C:\\docs\\notes.txt",
            last_referenced_website="https://python.org"
        )
        intent = Intent(goal="OPEN_TARGET", entities={"target": "it"})

        enriched, res = self.resolver.resolve(intent, ctx)
        self.assertEqual(res.status, ResolutionStatus.AMBIGUOUS)
        self.assertIn("Which item do you mean by 'it'?", res.clarification_message)
        self.assertGreater(len(res.candidates), 1)

    # Case 7: Unavailable context (type mismatch)
    def test_case7_unavailable_context_wrong_category(self):
        """Request for 'the file' when only active_app is set returns UNAVAILABLE."""
        ctx = Context(active_app="calc", last_referenced_file=None)
        intent = Intent(goal="OPEN_FILE", entities={"path_ref": "the file"})

        enriched, res = self.resolver.resolve(intent, ctx)
        self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
        self.assertIn("Could not resolve reference 'the file'", res.clarification_message)

    # Case 8: Valid explicit target
    def test_case8_valid_explicit_target_preserved(self):
        """Explicit named targets ('calc', 'word') must pass resolution untouched."""
        ctx = Context(active_app="notepad")
        intent = Intent(goal="OPEN_APP", entities={"target_app": "calc"})

        enriched, res = self.resolver.resolve(intent, ctx)
        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(enriched.entities.get("target_app"), "calc")

    # Case 9: Non-existent or invalid filesystem target
    def test_case9_nonexistent_or_invalid_target_fails_preflight(self):
        """Verify that an invalid or non-existent file path proposed by reasoner fails preflight validation."""
        engine = _make_hermetic_engine(self)
        engine.process_command("start")

        # Propose opening a non-existent file
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_FILE",
                    "entities": {"path_ref": "C:\\nonexistent_dir_xyz\\missing_file_abc.docx"}
                }
            ]
        })
        transport = DummyTransport(response_text=proposal_json)
        engine.reasoner.transport = transport

        # Abstract command triggers reasoner
        result = engine.process_command_to_result("prepare development workspace")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertTrue("could not find" in result.message.lower() or "check the path" in result.message.lower())

    def test_target_required_action_with_no_target_returns_unavailable(self):
        """A target-required reasoning intent with no target must produce UNAVAILABLE, not RESOLVED."""
        empty_ctx = Context()
        for goal in ["OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER", "CREATE_NEW_FILE"]:
            intent = Intent(goal=goal, entities={})
            enriched, res = self.resolver.resolve(intent, empty_ctx)
            self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE, f"Expected UNAVAILABLE for {goal}")
            self.assertIn("Missing required target", res.clarification_message)


class TestEngineReasoningInputHardeningIntegration(unittest.TestCase):
    """Integration tests verifying ArcEngine boundary protection against reasoning inputs."""

    def setUp(self):
        self.engine = _make_hermetic_engine(self)
        self.engine.process_command("start")

    @patch("executor.Executor.execute_app")
    def test_oversized_response_halts_engine_with_zero_execution(self, mock_launch):
        """An oversized response halts engine with ACTION_VALIDATION_FAILED and zero execution."""
        oversized = " " * (MAX_RAW_RESPONSE_BYTES + 1)
        self.engine.reasoner.transport = DummyTransport(response_text=oversized)

        result = self.engine.process_command_to_result("prepare development workspace")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("maximum payload size of 65536 bytes", result.message)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_ambiguous_model_entity_halts_engine_before_execution(self, mock_launch):
        """A proposal containing an ambiguous pronoun with no context halts before execution."""
        # Context is empty
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "it"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("reopen the previous application")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("Could not resolve", result.message)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_compound_chain_preflight_stops_step1_when_step2_ambiguous(self, mock_launch):
        """
        In a compound chain ('open calc and launch dev tools'):
        If step 2 requires reasoning and proposes an ambiguous target without context,
        preflight must fail on step 2 and step 1 must NEVER execute.
        """
        # Step 2 proposal with ambiguous reference and empty context
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "app"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        response = self.engine.process_command("open calc and launch dev tools")
        # Preflight stopped chain at step 2
        self.assertIn("Chain stopped at step 2 of 2", response)
        self.assertTrue(
            "Could not resolve reference" in response or "conflicts with user-requested target" in response
        )
        # Invariant: Step 1 ('open calc') was NEVER executed
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_pronoun_with_verified_context_succeeds_in_engine(
        self, mock_verify, mock_observe, mock_launch
    ):
        """
        When verified context contains an active app, a model proposal using 'it'
        resolves deterministically and executes successfully.
        """
        mock_launch.return_value = (True, "Notepad launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        # Establish verified context
        self.engine.context_store.get_context().active_app = "notepad"

        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "it"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("restart the working environment")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)
        called_arg = mock_launch.call_args[0][0].lower()
        self.assertIn("notepad", called_arg)


class TestTargetIntegrityReconciliation(unittest.TestCase):
    """
    Target integrity reconciliation tests enforcing that model-generated entities
    cannot silently redefine or substitute the user's intended target.
    """

    def setUp(self):
        self.engine = _make_hermetic_engine(self)
        self.engine.process_command("start")

    @patch("executor.Executor.execute_app")
    def test_scenario_a_explicit_target_conflict_rejected(self, mock_launch):
        """
        Scenario A: User explicitly requests 'Open Notepad', model proposes 'calc'.
        Proposal must be rejected with ACTION_VALIDATION_FAILED and zero execution.
        """
        from observer import Observer

        observed_processes = []

        class _DeterministicObserver(Observer):
            def capture_pre_execution_snapshot(self, expected_state):
                return None

            def observe_state(self, expected_state):
                proc_name = (getattr(expected_state, "process_name", None) or "").lower().strip()
                if proc_name:
                    observed_processes.append(proc_name)
                is_notepad = proc_name == "notepad.exe"
                return {
                    "telemetry_available": True,
                    "process_checked": getattr(expected_state, "process_name", None),
                    "process_running": is_notepad if proc_name else None,
                    "file_checked": None,
                    "file_exists": None,
                    "url_domain": getattr(expected_state, "url_domain", None),
                    "timed_out": bool(proc_name and not is_notepad),
                    "window": None,
                    "uwp_outcome": None,
                    "file_outcome": None,
                    "web_outcome": None,
                    "timestamp": 0.0,
                }

        self.engine.execution_engine.observer = _DeterministicObserver(
            timeout_seconds=0,
            poll_interval=0.01,
        )
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "calc"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        # When evaluated through reasoning, explicit target conflict must fail preflight / validation
        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with user-requested target", result.message)
            mock_launch.assert_not_called()
            self.assertEqual(mock_launch.call_count, 0)
            self.assertEqual(observed_processes, [])

        # In direct command fast path, Notepad is executed and Calculator is NEVER executed
        fast_result = self.engine.process_command_to_result("Open Notepad")
        self.assertIn(fast_result.status, [ExecutionStatus.SUCCESS, ExecutionStatus.NOT_VERIFIED])
        self.assertEqual(mock_launch.call_count, 1)
        self.assertIn("notepad", mock_launch.call_args[0][0].lower())
        self.assertNotIn("calc", mock_launch.call_args[0][0].lower())
        self.assertEqual(observed_processes, ["notepad.exe"])
        self.assertNotIn("calc.exe", observed_processes)

    @patch("app_closer.AppCloser.close_app")
    def test_scenario_b_contextual_target_conflict_rejected(self, mock_close):
        """
        Scenario B: User requests 'Close the application I just opened', verified context is 'notepad'.
        Model proposes CLOSE_APP(calc).
        Proposal must be rejected and Calculator must NOT be closed.
        """
        mock_close.return_value = (True, "closed")
        self.engine.context_store.get_context().active_app = "notepad"

        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "CLOSE_APP",
                    "entities": {"target_app": "calc"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        # In controller/dev mode close actions are safety-frozen; temporarily disable controller_mode for logic test
        engine = _make_hermetic_engine(self, reasoner=self.engine.reasoner, allow_close=True)
        engine.state = ArcEngine.STATE_ACTIVE
        engine.context_store.get_context().active_app = "notepad"
        engine.controller_mode = False
        with patch.dict("os.environ", {}, clear=True):
            # When evaluated through reasoning, contextual conflict must fail validation
            with patch.object(engine, "_is_direct_command", return_value=False):
                result = engine.process_command_to_result("Close the application I just opened")
                self.assertEqual(result.status, ExecutionStatus.FAILED)
                self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                self.assertIn("conflicts with verified contextual target", result.message)
                mock_close.assert_not_called()

            # In direct command resolution, verified context (notepad) is closed, never calculator
            fast_result = engine.process_command_to_result("Close the application I just opened")
            self.assertIn(fast_result.status, [ExecutionStatus.SUCCESS, ExecutionStatus.NOT_VERIFIED])
            self.assertEqual(mock_close.call_count, 1)
            self.assertIn("notepad", mock_close.call_args[0][0].lower())
            self.assertNotIn("calc", mock_close.call_args[0][0].lower())

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_scenario_c_legitimate_interpretation_accepted(self, mock_verify, mock_observe, mock_launch):
        """
        Scenario C: User command is abstract ('Open my text editor').
        Model proposes OPEN_APP(notepad).
        Legitimate interpretation must be accepted and executed.
        """
        mock_launch.return_value = (True, "Notepad launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "notepad"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("Open my text editor")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)
        self.assertIn("notepad", mock_launch.call_args[0][0].lower())

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_scenario_d_explicit_user_target_not_overwritten_by_context(self, mock_verify, mock_observe, mock_launch):
        """
        Scenario D: User explicitly requests 'Open Calculator' while active_app is 'notepad'.
        Model proposes OPEN_APP(calc).
        Calculator remains the requested target and must not be replaced with Notepad.
        """
        mock_launch.return_value = (True, "Calculator launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        # Verified context has notepad active
        self.engine.context_store.get_context().active_app = "notepad"

        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "calc"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("Open Calculator")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)
        # Invariant: Must execute Calculator, never Notepad
        called_target = mock_launch.call_args[0][0].lower()
        self.assertIn("calc", called_target)
        self.assertNotIn("notepad", called_target)

    @patch("executor.Executor.execute_app")
    @patch("app_closer.AppCloser.close_app")
    def test_compound_chain_preflight_stops_step1_when_step2_has_target_conflict(self, mock_close, mock_launch):
        """
        In a compound chain ('open calc and set up notepad'):
        If step 2 has a target conflict (user requested notepad, proposal specifies spotify),
        preflight must fail on step 2 and step 1 ('open calc') must NEVER execute.
        M9: step 2 reaches the reasoner because it is not a direct command. The old phrasing
        ('shut down notepad') only reached it through a transport-shape routing hack, now removed.
        """
        mock_launch.return_value = (True, "launched")
        mock_close.return_value = (True, "closed")
        self.engine.context_store.get_context().active_app = "notepad"
        self.engine.controller_mode = False

        # Step 2 proposal conflicts with user request (substitutes spotify for notepad)
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "spotify"}
                }
            ]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        with patch.dict("os.environ", {}, clear=True):
            response = self.engine.process_command("open calc and set up notepad")
            # Whole chain stopped at step 2 during preflight
            self.assertIn("Chain stopped at step 2 of 2", response)
            self.assertIn("conflicts with user-requested target", response)
            # Invariant: Step 1 ('open calc') was NEVER executed
            mock_launch.assert_not_called()
            # Invariant: Step 2 was NEVER executed
            mock_close.assert_not_called()


class TestExplicitTargetIntegrity(unittest.TestCase):
    """Explicit user targets must remain authoritative regardless of registration or install status."""

    def setUp(self):
        self.engine = _make_hermetic_engine(self)
        self.engine.process_command("start")

    @patch("executor.Executor.execute_app")
    def test_explicit_known_target_conflict_rejected(self, mock_launch):
        """User explicitly requests 'Open Notepad', model proposes 'calc' -> REJECTED."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with user-requested target", result.message)
            mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_explicit_unregistered_target_conflict_rejected(self, mock_launch):
        """User explicitly requests 'Open Blender' (unregistered), model proposes 'calc' -> REJECTED."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("Open Blender")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("conflicts with user-requested target 'blender'", result.message)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_explicit_unregistered_target_preserved_when_model_agrees(self, mock_launch):
        """User requests 'Open Blender', model proposes 'blender'. Target preserved, fails at plan validation."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "blender"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("Open Blender")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        # Invariant: Must fail because blender is not installed/resolvable, NEVER substituting calculator
        self.assertTrue(
            "not find application 'blender'" in result.message.lower()
            or "blender" in result.message.lower()
        )
        self.assertNotIn("calc", result.message.lower())
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_explicit_target_not_overwritten_by_active_context(
        self, mock_verify, mock_observe, mock_launch
    ):
        """User requests 'Open Calculator' with active_app='notepad'. Calculator is executed, not Notepad."""
        mock_launch.return_value = (True, "Calculator launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )
        self.engine.context_store.get_context().active_app = "notepad"

        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("Open Calculator")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)
        called_target = mock_launch.call_args[0][0].lower()
        self.assertIn("calc", called_target)
        self.assertNotIn("notepad", called_target)


class TestCaseCategoryConstrainedReasoning(unittest.TestCase):
    """Category requests (Mode C1) must be deterministically constrained to compatible applications."""

    def setUp(self):
        self.engine = _make_hermetic_engine(self)
        self.engine.process_command("start")

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_category_text_editor_notepad_accepted_and_calc_rejected(
        self, mock_verify, mock_observe, mock_launch
    ):
        """'Open my text editor': notepad is accepted; calc is rejected."""
        mock_launch.return_value = (True, "Notepad launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        # Compatible proposal: notepad
        good_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=good_json)
        res_good = self.engine.process_command_to_result("Open my text editor")
        self.assertEqual(res_good.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)

        # Incompatible proposal: calc
        bad_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=bad_json)
        res_bad = self.engine.process_command_to_result("Open my text editor")
        self.assertEqual(res_bad.status, ExecutionStatus.FAILED)
        self.assertEqual(res_bad.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("incompatible with requested category 'text editor'", res_bad.message)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_category_browser_chrome_accepted_and_excel_rejected(
        self, mock_verify, mock_observe, mock_launch
    ):
        """'Open a browser': chrome is accepted; excel is rejected."""
        mock_launch.return_value = (True, "Chrome launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        # Compatible proposal: chrome
        good_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "chrome"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=good_json)
        res_good = self.engine.process_command_to_result("Open a browser")
        self.assertEqual(res_good.status, ExecutionStatus.SUCCESS)

        # Incompatible proposal: excel
        bad_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "excel"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=bad_json)
        res_bad = self.engine.process_command_to_result("Open a browser")
        self.assertEqual(res_bad.status, ExecutionStatus.FAILED)
        self.assertIn("incompatible with requested category 'web browser'", res_bad.message)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_category_terminal_cmd_accepted_and_photoshop_rejected(
        self, mock_verify, mock_observe, mock_launch
    ):
        """'Open a terminal': cmd is accepted; photoshop is rejected."""
        mock_launch.return_value = (True, "cmd launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        good_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "cmd"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=good_json)
        res_good = self.engine.process_command_to_result("Open a terminal")
        self.assertEqual(res_good.status, ExecutionStatus.SUCCESS)

        bad_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "photoshop"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=bad_json)
        res_bad = self.engine.process_command_to_result("Open a terminal")
        self.assertEqual(res_bad.status, ExecutionStatus.FAILED)
        self.assertIn("incompatible with requested category 'terminal'", res_bad.message)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_category_document_viewer_word_accepted_and_calc_rejected(
        self, mock_verify, mock_observe, mock_launch
    ):
        """'Open a document viewer': word is accepted; calc is rejected."""
        mock_launch.return_value = (True, "word launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        good_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "word"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=good_json)
        res_good = self.engine.process_command_to_result("Open a document viewer")
        self.assertEqual(res_good.status, ExecutionStatus.SUCCESS)

        bad_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=bad_json)
        res_bad = self.engine.process_command_to_result("Open a document viewer")
        self.assertEqual(res_bad.status, ExecutionStatus.FAILED)
        self.assertIn("incompatible with requested category 'document viewer'", res_bad.message)

    def test_category_unsupported_category_fails_safely(self):
        """'Open a quantum simulator': unsupported category fails safely without executing."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        result = self.engine.process_command_to_result("Open a quantum simulator")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("Unsupported application category", result.message)


class TestFileIdentityAndMatching(unittest.TestCase):
    """File target comparisons must enforce directory and drive boundaries."""

    def setUp(self):
        self.engine = _make_hermetic_engine(self)

    def test_file_same_basename_different_directories_rejected(self):
        """C:\\safe\\file.txt vs C:\\conf\\file.txt must NOT match."""
        self.assertFalse(self.engine._targets_match("C:\\safe\\file.txt", "C:\\conf\\file.txt"))

    def test_file_same_basename_different_drives_rejected(self):
        """C:\\safe\\file.txt vs D:\\safe\\file.txt must NOT match."""
        self.assertFalse(self.engine._targets_match("C:\\safe\\file.txt", "D:\\safe\\file.txt"))

    def test_file_normalized_identical_full_path_matched(self):
        """C:\\safe\\file.txt vs c:/safe/file.txt must match (normalized)."""
        self.assertTrue(self.engine._targets_match("C:\\safe\\file.txt", "c:/safe/file.txt"))

    def test_file_bare_filename_resolution_legitimate(self):
        """notes.txt vs C:\\docs\\notes.txt matches legitimate resolution."""
        self.assertTrue(self.engine._targets_match("notes.txt", "C:\\docs\\notes.txt"))

    def test_file_different_filenames_partial_overlap_rejected(self):
        """notes.txt vs C:\\docs\\important_notes.txt must NOT match."""
        self.assertFalse(self.engine._targets_match("notes.txt", "C:\\docs\\important_notes.txt"))


class TestContextualIntentModeA(unittest.TestCase):
    """Contextual references (Mode A) must resolve against verified context deterministically."""

    def setUp(self):
        self.resolver = ContextResolver()
        self.engine = _make_hermetic_engine(self)
        self.engine.process_command("start")

    def test_contextual_phrases_classified_as_mode_a(self):
        """Verify recognition of all specified contextual phrases."""
        phrases = [
            "the browser I use for work",
            "the last website I visited",
            "the application I just opened",
            "reopen the previous application",
            "open it",
            "open that website",
            "the file i just opened",
            "that app",
        ]
        for phrase in phrases:
            self.assertTrue(
                self.resolver._is_contextual_reference(phrase),
                f"Expected '{phrase}' to be recognized as contextual reference"
            )

    def test_contextual_missing_context_returns_clarification_or_stop(self):
        """Contextual command with empty context halts with UNAVAILABLE."""
        empty_ctx = Context()
        intent = Intent(goal="OPEN_APP", entities={"target_app": "the application i just opened"})
        enriched, res = self.resolver.resolve(intent, empty_ctx)
        self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
        self.assertIn("Could not resolve", res.clarification_message)

    def test_contextual_ambiguous_context_returns_clarification(self):
        """Contextual command with multiple context candidates returns AMBIGUOUS."""
        ctx = Context(
            active_app="notepad",
            last_referenced_file="C:\\docs\\report.txt",
            last_referenced_website="https://python.org"
        )
        intent = Intent(goal="OPEN_TARGET", entities={"target": "it"})
        enriched, res = self.resolver.resolve(intent, ctx)
        self.assertEqual(res.status, ResolutionStatus.AMBIGUOUS)
        self.assertIn("Which item do you mean", res.clarification_message)

    @patch("app_closer.AppCloser.close_app")
    def test_contextual_model_substitution_rejected(self, mock_close):
        """Verified context is 'notepad'; model proposes closing 'calc' -> REJECTED."""
        mock_close.return_value = (True, "closed")
        self.engine.context_store.get_context().active_app = "notepad"
        self.engine.controller_mode = False

        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        with patch.dict("os.environ", {}, clear=True):
            with patch.object(self.engine, "_is_direct_command", return_value=False):
                result = self.engine.process_command_to_result("Close the application I just opened")
                self.assertEqual(result.status, ExecutionStatus.FAILED)
                self.assertIn("conflicts with verified contextual target", result.message)
                mock_close.assert_not_called()


class TestWebsiteIdentityAndMatching(unittest.TestCase):
    """Website target comparisons using urllib.parse."""

    def setUp(self):
        self.engine = _make_hermetic_engine(self)

    def test_website_same_domain_with_path_matches(self):
        """google.com vs https://www.google.com/search matches (same domain)."""
        self.assertTrue(self.engine._targets_match("google.com", "https://www.google.com/search"))

    def test_website_scheme_and_www_variation_matches(self):
        """google.com vs https://google.com and www variations match."""
        self.assertTrue(self.engine._targets_match("google.com", "https://google.com"))
        self.assertTrue(self.engine._targets_match("http://www.google.com", "google.com"))

    def test_website_different_domains_conflict(self):
        """google.com vs google.org and apple.com vs apple.co must NOT match."""
        self.assertFalse(self.engine._targets_match("google.com", "google.org"))
        self.assertFalse(self.engine._targets_match("apple.com", "apple.co"))

    def test_website_malformed_url_handled_safely(self):
        """:// malformed URL handled safely without crashing."""
        self.assertFalse(self.engine._targets_match("://", "google.com"))


class TestWhitespaceEntityHandling(unittest.TestCase):
    """Whitespace-only entities must be treated as missing targets (UNAVAILABLE)."""

    def setUp(self):
        self.resolver = ContextResolver()

    def test_whitespace_empty_entities_returns_unavailable(self):
        """Empty entities dict returns UNAVAILABLE for target-required actions."""
        intent = Intent(goal="OPEN_APP", entities={})
        enriched, res = self.resolver.resolve(intent, Context())
        self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)

    def test_whitespace_only_target_returns_unavailable(self):
        """Whitespace-only target string returns UNAVAILABLE, not RESOLVED."""
        intent = Intent(goal="OPEN_APP", entities={"target_app": "   "})
        enriched, res = self.resolver.resolve(intent, Context())
        self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)


class TestCompoundChainPreflightTargetIntegrity(unittest.TestCase):
    """In multi-step chains, any preflight failure at step 2 must prevent step 1 from executing."""

    def setUp(self):
        self.engine = _make_hermetic_engine(self)
        self.engine.process_command("start")

    @patch("executor.Executor.execute_app")
    def test_compound_chain_step1_valid_step2_explicit_target_conflict_zero_execution(self, mock_launch):
        """Step 1 is valid ('open calc'), Step 2 has explicit target conflict -> Step 1 never executes."""
        mock_launch.return_value = (True, "launched")
        # Step 2 proposal conflicts with user request (proposes spotify when user requested notepad)
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "spotify"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        response = self.engine.process_command("open calc and launch dev tools")
        self.assertIn("Chain stopped at step 2 of 2", response)
        self.assertIn("conflicts with user-requested target", response)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_compound_chain_step1_valid_step2_category_conflict_zero_execution(self, mock_launch):
        """Step 1 is valid ('open calc'), Step 2 has category conflict -> Step 1 never executes."""
        mock_launch.return_value = (True, "launched")
        # Step 2 requested browser, model proposes excel
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "excel"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        response = self.engine.process_command("open calc and open a browser")
        self.assertIn("Chain stopped at step 2 of 2", response)
        self.assertIn("incompatible with requested category 'web browser'", response)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_compound_chain_step1_valid_step2_contextual_ambiguity_zero_execution(self, mock_launch):
        """Step 1 is valid ('open calc'), Step 2 has unresolvable context -> Step 1 never executes."""
        mock_launch.return_value = (True, "launched")
        # Step 2 requested 'launch it' with empty context
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "it"}}]
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)

        response = self.engine.process_command("open calc and prepare development workspace")
        self.assertIn("Chain stopped at step 2 of 2", response)
        self.assertIn("Could not resolve", response)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_compound_chain_step1_valid_step2_missing_target_zero_execution(self, mock_launch):
        """Step 1 is valid ('open calc'), Step 2 is missing target ('open app') -> Step 1 never executes."""
        mock_launch.return_value = (True, "launched")

        response = self.engine.process_command("open calc and open app")
        self.assertIn("Chain stopped at step 2 of 2", response)
        self.assertIn("Which app would you like to open", response)
        mock_launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class TestM9RoutingAndTransportFailureChains(unittest.TestCase):
    """M9: routing never depends on transport object shape; reasoner failures mid-chain run nothing."""

    def setUp(self):
        self.engine = _make_hermetic_engine(self)
        self.engine.process_command("start")
        self.engine.controller_mode = False

    def _routes_to_reasoner(self, transport, command):
        calls = []
        original_send = transport.send

        def counting_send(payload):
            calls.append(payload)
            return original_send(payload)

        transport.send = counting_send
        self.engine.reasoner.transport = transport
        with patch("executor.Executor.execute_app", return_value=(True, "launched")), \
                patch("app_closer.AppCloser.close_app", return_value=(True, "closed")), \
                patch.dict("os.environ", {}, clear=True):
            self.engine.process_command(command)
        return bool(calls)

    def test_routing_independent_of_response_text_attribute(self):
        unsupported = json.dumps({"status": "UNSUPPORTED", "clarification_message": "no"})

        class PlainTransport(ReasoningTransport):
            def send(self, payload):
                return unsupported

        for command in ("shut down notepad", "shutdown notepad", "open notepad", "set up notepad"):
            with_attr = self._routes_to_reasoner(DummyTransport(response_text=unsupported), command)
            without_attr = self._routes_to_reasoner(PlainTransport(), command)
            self.assertEqual(with_attr, without_attr, command)
        self.assertFalse(self._routes_to_reasoner(DummyTransport(response_text=unsupported), "shut down notepad"))

    def test_transport_error_on_later_step_runs_nothing(self):
        from reasoning_transport import TransportConnectionError, TransportTimeoutError

        for exc in (TransportConnectionError("offline"), TransportTimeoutError("slow")):
            class FailingTransport(ReasoningTransport):
                def send(self, payload, _exc=exc):
                    raise _exc

            self.engine.reasoner.transport = FailingTransport()
            with patch("executor.Executor.execute_app", return_value=(True, "launched")) as mock_launch, \
                    patch.dict("os.environ", {}, clear=True):
                response = self.engine.process_command("open calc and set up notepad")
            self.assertIn("Chain stopped at step 2 of 2", response)
            mock_launch.assert_not_called()

    def test_reasoning_summary_response_on_later_step_runs_nothing(self):
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "reasoning_summary": "legacy field",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}],
        })
        self.engine.reasoner.transport = DummyTransport(response_text=proposal_json)
        with patch("executor.Executor.execute_app", return_value=(True, "launched")) as mock_launch, \
                patch.dict("os.environ", {}, clear=True):
            response = self.engine.process_command("open calc and set up notepad")
        self.assertIn("Chain stopped at step 2 of 2", response)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("app_closer.AppCloser.close_app")
    def test_destructive_close_proposal_on_later_step_runs_nothing(self, mock_close, mock_launch):
        """
        Audit M9 LOW-1: a destructive CLOSE_APP proposal reached through the planner on step 2
        (a genuinely non-direct command) rejects the whole chain with zero side effects, even with
        close authorized, for both a substituted and a matching target.
        """
        mock_launch.return_value = (True, "launched")
        mock_close.return_value = (True, "closed")
        engine = _make_hermetic_engine(self, allow_close=True)
        engine.process_command("start")
        engine.controller_mode = False
        engine.context_store.get_context().active_app = "notepad"

        for target in ("spotify", "notepad"):
            engine.reasoner.transport = DummyTransport(response_text=json.dumps({
                "status": "PROPOSED",
                "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": target}}],
            }))
            with patch.dict("os.environ", {}, clear=True):
                response = engine.process_command("open calc and set up notepad")
            self.assertIn("Chain stopped at step 2 of 2", response, target)
            self.assertIn("conflicts with user open/launch command", response, target)
        mock_launch.assert_not_called()
        mock_close.assert_not_called()


class TestM91RuleR6ModeC2NonDestructive(unittest.TestCase):
    """
    M9.1 rule R6: a proposal that reaches either Mode C2 return of _reconcile_target_integrity
    (the abstract early return or the final fallback) was not bound to any user-named target,
    so it may contain only non-destructive goals.
    """

    R6_MSG = "not allowed for a goal that names no target"

    def setUp(self):
        self.engine = _make_hermetic_engine(self, allow_close=True)
        self.engine.process_command("start")
        self.engine.controller_mode = False

    @staticmethod
    def _proposal(*intents):
        return ReasoningProposal(
            status=ProposalStatus.PROPOSED,
            proposed_intents=[Intent(goal=g, entities=e) for g, e in intents],
        )

    def test_fallback_path_rejects_close_goals_allows_open(self):
        # 'undo' / 'save file' parse to unsupported_recognized goals: goal integrity sets no verb
        # family, no target is extracted, and reconciliation ends at the Mode C2 fallback.
        for cmd in ("undo", "save file", "copy"):
            for goal, ent in (("CLOSE_WINDOW", {"target": "notepad"}), ("CLOSE_APP", {"target_app": "chrome"})):
                ok, msg = self.engine._reconcile_target_integrity(cmd, self._proposal((goal, ent)))
                self.assertFalse(ok, (cmd, goal))
                self.assertIn(self.R6_MSG, msg, (cmd, goal))
            ok, msg = self.engine._reconcile_target_integrity(
                cmd, self._proposal(("OPEN_APP", {"target_app": "notepad"}))
            )
            self.assertTrue(ok, (cmd, msg))

    def test_fallback_close_allowed_only_for_target_named_in_command(self):
        # "shut" is not a recognized close verb, so these reach the Mode C2 fallback.
        named = [
            ("shut Notepad gracefully", "CLOSE_WINDOW", {"target": "Notepad"}),
            ("shut notepad gracefully", "CLOSE_APP", {"target_app": "notepad"}),
            ("shut the settings window now", "CLOSE_WINDOW", {"target": "settings"}),
            ("shut  Google Chrome", "CLOSE_WINDOW", {"target": "google chrome"}),
            ("shut the notepad you opened", "CLOSE_WINDOW", {"target": "notepad"}),
        ]
        for cmd, goal, ent in named:
            ok, msg = self.engine._reconcile_target_integrity(cmd, self._proposal((goal, ent)))
            self.assertTrue(ok, (cmd, msg))
        unnamed = [
            ("shut everything gracefully", "CLOSE_WINDOW", {"target": "Notepad"}),
            ("shut it all gracefully", "CLOSE_WINDOW", {"target": "it"}),
            ("shut notepadx gracefully", "CLOSE_APP", {"target_app": "notepad"}),   # no partial word
            ("shut notepad gracefully", "CLOSE_APP", {"target_app": "pad"}),       # no substring
            ("shut notepad gracefully", "CLOSE_APP", {"target_app": "chrome"}),
            ("shut Notepad gracefully", "CLOSE_WINDOW", {"target": "Chrome"}),      # audit swap regression
            ("shut notepad gracefully", "CLOSE_WINDOW", {"target": ".*"}),          # no regex injection
            # A word of the command that is not an app (audit M9.1 LOW-2).
            ("shut everything gracefully", "CLOSE_WINDOW", {"target": "everything"}),
            ("shut all the windows gracefully", "CLOSE_WINDOW", {"target": "all"}),
            ("shut all the windows gracefully", "CLOSE_APP", {"target_app": "the"}),
            ("shut notepad gracefully", "CLOSE_WINDOW", {"target": "gracefully"}),
            # An app's name used as an ordinary word, or an app that is not what the command wants closed (M20 LOW-1).
            ("shut the settings page in notepad gracefully", "CLOSE_WINDOW", {"target": "settings"}),
            ("shut every word document gracefully", "CLOSE_WINDOW", {"target": "word"}),
            ("shut word documents", "CLOSE_WINDOW", {"target": "word"}),
            ("shut everything except notepad", "CLOSE_WINDOW", {"target": "notepad"}),
            ("shut google chrome gracefully", "CLOSE_WINDOW", {"target": "chrome"}),
            # Only one of two targets is the named one, or the target is under another goal's name (LOW-3).
            ("shut notepad gracefully", "CLOSE_WINDOW", {"target_app": "notepad", "target": "chrome"}),
            ("shut notepad gracefully", "CLOSE_APP", {"target_app": "notepad", "target": "chrome"}),
            ("shut notepad gracefully", "CLOSE_APP", {"target_app": "notepad", "app": "chrome"}),
            ("shut notepad gracefully", "CLOSE_WINDOW", {"target_app": "notepad"}),
            ("shut notepad gracefully", "CLOSE", {"target_app": "notepad"}),        # not a goal the model may use
            ("shut notepad gracefully", "CLOSE_APP", {"target_app": ["notepad"]}),
            ("shut notepad gracefully", "CLOSE_APP", {}),
        ]
        for cmd, goal, ent in unnamed:
            ok, msg = self.engine._reconcile_target_integrity(cmd, self._proposal((goal, ent)))
            self.assertFalse(ok, (cmd, ent))
            self.assertIn(self.R6_MSG, msg, (cmd, ent))

    def test_mixed_proposal_with_one_close_rejected_on_fallback(self):
        ok, msg = self.engine._mode_c2_non_destructive_only(self._proposal(
            ("OPEN_APP", {"target_app": "notepad"}), ("CLOSE_WINDOW", {"target": "notepad"}),
        ))
        self.assertFalse(ok)
        self.assertIn(self.R6_MSG, msg)

    def test_abstract_early_path_rejects_close_even_if_goal_integrity_relaxed(self):
        # Today goal integrity already rejects close for abstract open-style commands. R6 must hold
        # on its own, so simulate a future relaxation of that check.
        with patch.object(self.engine, "_check_action_goal_integrity", return_value=(True, None)):
            for cmd in ("prepare my workspace", "organize everything", "reset environment"):
                ok, msg = self.engine._reconcile_target_integrity(
                    cmd, self._proposal(("CLOSE_APP", {"target_app": "chrome"}))
                )
                self.assertFalse(ok, cmd)
                self.assertIn(self.R6_MSG, msg, cmd)
                ok, _ = self.engine._reconcile_target_integrity(
                    cmd, self._proposal(("OPEN_APP", {"target_app": "notepad"}))
                )
                self.assertTrue(ok, cmd)

    def test_unmapped_or_unsupported_goal_fails_closed(self):
        for goal in ("OPEN_TARGET", "SAVE_FILE", "UNKNOWN", "DELETE_FILE", ""):
            ok, msg = self.engine._mode_c2_non_destructive_only(self._proposal((goal, {"target": "x"})))
            self.assertFalse(ok, goal)
            self.assertIn(self.R6_MSG, msg)

    def test_every_registered_close_or_destructive_goal_is_rejected(self):
        registry = self.engine.action_registry
        for entry in registry.PLANNER_GOAL_SPECS:
            spec = registry.get_spec(entry["action"])
            destructive = spec.is_destructive or spec.required_permission == "close"
            entities = {name: (1 if t is int else "notepad") for name, t in entry["entities"]}
            ok, _ = self.engine._mode_c2_non_destructive_only(self._proposal((entry["goal"], entities)))
            self.assertEqual(ok, not destructive, entry["goal"])

    @patch("executor.Executor.execute_app")
    @patch("app_closer.AppCloser.close_app")
    def test_chain_with_c2_close_proposal_runs_nothing(self, mock_close, mock_launch):
        mock_launch.return_value = (True, "launched")
        mock_close.return_value = (True, "closed")
        self.engine.reasoner.transport = DummyTransport(response_text=json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "CLOSE_APP", "entities": {"target_app": "chrome"}},
            ],
        }))
        with patch.object(self.engine, "_check_action_goal_integrity", return_value=(True, None)), \
                patch.dict("os.environ", {}, clear=True):
            response = self.engine.process_command("open calc and prepare my workspace")
        self.assertIn("Chain stopped at step 2 of 2", response)
        self.assertIn(self.R6_MSG, response)
        mock_launch.assert_not_called()
        mock_close.assert_not_called()


class TestM922RuleR9AppWideClose(unittest.TestCase):
    """
    A live Gemini run (2026-12-24) answered "close it" with CLOSE_APP, which closes EVERY window of the app.
    ARC parses the usual close wordings itself, but "shut ..." reaches the model.
    """

    def setUp(self):
        self.engine = ArcEngine()

    def reconcile(self, command, *intents):
        return self.engine._reconcile_target_integrity(command, ReasoningProposal(
            status=ProposalStatus.PROPOSED, proposed_intents=[Intent(goal=g, entities=e) for g, e in intents],
        ))

    def test_wording_that_could_mean_one_window_is_not_widened_to_all(self):
        for command in (
            "shut the notepad you opened", "shut the notepad window", "shut this notepad window",
            "shut only that notepad", "shut the second notepad", "shut one notepad", "shut my notepad",
            "shut notepad again", "shut notepad after opening it", "shut Notepad but keep the other",
        ):
            with self.subTest(command=command):
                ok, message = self.reconcile(command, ("CLOSE_APP", {"target_app": "notepad"}))
                self.assertFalse(ok)
                self.assertIn("every window", message)

    def test_naming_just_the_app_is_still_allowed(self):
        for command in ("shut notepad", "Shut Notepad.", "shut notepad gracefully", "shut notepad app"):
            with self.subTest(command=command):
                ok, message = self.reconcile(command, ("CLOSE_APP", {"target_app": "Notepad"}))
                self.assertTrue(ok, message)

    def test_a_category_never_lets_the_model_choose_what_to_close(self):
        for command, app in (("shut my browser", "chrome"), ("shut the browser window you opened", "chrome"),
                             ("shut my text editor", "notepad"), ("shut the web browser", "msedge")):
            for goal, key in (("CLOSE_APP", "target_app"), ("CLOSE_WINDOW", "target")):
                with self.subTest(command=command, goal=goal):
                    self.assertFalse(self.reconcile(command, (goal, {key: app}))[0])
        self.assertTrue(self.reconcile("open my browser", ("OPEN_APP", {"target_app": "chrome"}))[0])

    def test_the_close_is_found_among_other_intents(self):
        self.assertFalse(self.reconcile(
            "shut the notepad you opened",
            ("CLOSE_WINDOW", {"target": "notepad"}), ("CLOSE_APP", {"target_app": "notepad"}),
        )[0])
