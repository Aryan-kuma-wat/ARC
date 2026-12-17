"""
ARC Gate 5C.4 — Negation & Action-Semantics Hardening Unit Test Suite
100% Offline, Deterministic, Zero-Network Tests.

Verifies:
1. Fix A: Negation Fail-Closed (Don't open, Do not open, Never launch, Don't close, etc.)
   - Case and punctuation variations
   - Zero reasoner calls
   - Zero planner calls
   - Zero executor calls
   - Zero context mutations
2. Fix B: Action Verb Semantics (Open vs Close family mapping, Stop/Kill/Terminate, Unsupported verbs)
3. Fix C: Target Matching Hardening (Exact matches, Canonical aliases, Rejection of sentence token containment)
4. Regression: Legitimate workflows remain operational (Open, Close, Chains, Abstract workflows)
"""
import os
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from app_resolver import AppResolver
from models import (
    Context,
    ExecutionStatus,
    FailureCategory,
    ProposalStatus,
    ReasoningProposal,
    Intent,
    VerificationResult,
)
from arc_engine import ArcEngine
from intent_parser import IntentParser
from reasoning_transport import MockTransport
from tests.hermetic_support import use_executor_trusting


class BaseGate5C4TestCase(unittest.TestCase):
    """Base test case providing deterministic offline mocks."""

    def setUp(self):
        # Prevent ANTIGRAVITY_AGENT environment variable from blocking close actions during tests
        self._env_patch = patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        if "ANTIGRAVITY_AGENT" in os.environ:
            del os.environ["ANTIGRAVITY_AGENT"]

        # Mock Verifier and Observer
        self._verify_patch = patch(
            "verifier.Verifier.verify",
            return_value=VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details="Verified mock",
            ),
        )
        self._verify_patch.start()

        self._observe_patch = patch(
            "observer.Observer.observe_state",
            return_value={"telemetry_available": True, "process_running": True},
        )
        self._observe_patch.start()

        self._hermetic_app_resolver = self._make_hermetic_app_resolver()
        self.engine = ArcEngine(allow_close=True)
        self.engine.app_resolver = self._hermetic_app_resolver
        self.engine.planner.app_resolver = self._hermetic_app_resolver
        use_executor_trusting(self.engine, self._hermetic_app_resolver)
        self.engine.state = ArcEngine.STATE_ACTIVE
        self.engine.controller_mode = False

    def _make_hermetic_app_resolver(self) -> AppResolver:
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c4_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("notepad.exe", "calc.exe", "cmd.exe", "chrome.exe", "msedge.exe", "Code.exe", "WINWORD.EXE"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        return AppResolver(
            trusted_roots=(tmp_dir,),
            app_index={
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
                "calc": os.path.join(tmp_dir, "calc.exe"),
                "calculator": os.path.join(tmp_dir, "calc.exe"),
                "cmd": os.path.join(tmp_dir, "cmd.exe"),
                "chrome": os.path.join(tmp_dir, "chrome.exe"),
                "google chrome": os.path.join(tmp_dir, "chrome.exe"),
                "edge": os.path.join(tmp_dir, "msedge.exe"),
                "visual studio code": os.path.join(tmp_dir, "Code.exe"),
                "word": os.path.join(tmp_dir, "WINWORD.EXE"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )

    def tearDown(self):
        self._observe_patch.stop()
        self._verify_patch.stop()
        self._env_patch.stop()


class TestGate5C4NegationFailClosed(BaseGate5C4TestCase):
    """FIX A: Unsupported negation commands must fail closed before reasoning, planning, or execution."""

    def test_negated_commands_rejected_with_clean_failure(self):
        """Standard negated patterns must be rejected at preflight boundary."""
        negated_cases = [
            "Don't open Notepad",
            "Dont open Notepad",
            "Do not open Calculator",
            "Never launch Chrome",
            "Don't close Word",
            "Do not stop Chrome",
            "Please don't open notepad",
            "Please do not close calc",
        ]
        for cmd in negated_cases:
            with self.subTest(command=cmd):
                result = self.engine.process_command_to_result(cmd)
                self.assertEqual(result.status, ExecutionStatus.FAILED)
                self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                self.assertIn("Negated commands are not supported", result.message)

    def test_negated_case_and_punctuation_variations(self):
        """Case insensitivity and punctuation variants must fail closed."""
        variations = [
            "dOn'T oPeN nOtEpAd",
            "NEVER LAUNCH CHROME",
            "Don't open Notepad.",
            "Do not open Calculator!",
            "Never launch Chrome...?",
            "Please, don't close Word;",
        ]
        for cmd in variations:
            with self.subTest(command=cmd):
                result = self.engine.process_command_to_result(cmd)
                self.assertEqual(result.status, ExecutionStatus.FAILED)
                self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                self.assertIn("Negated commands are not supported", result.message)

    @patch("executor.Executor.execute_app")
    @patch("planner.Planner.create_plan")
    def test_negation_guarantees_zero_reasoner_planner_executor_context_calls(self, mock_create_plan, mock_launch):
        """Negated commands must NEVER invoke Reasoner, Planner, Executor, or mutate Context."""
        initial_context = self.engine.context_store.get_context()
        initial_active_app = initial_context.active_app

        with patch.object(self.engine.reasoner, "propose", wraps=self.engine.reasoner.propose) as mock_propose:
            result = self.engine.process_command_to_result("Don't open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

            # Invariants: Zero invocations
            mock_propose.assert_not_called()
            mock_create_plan.assert_not_called()
            mock_launch.assert_not_called()

            # Invariant: Zero context mutation
            final_context = self.engine.context_store.get_context()
            self.assertEqual(final_context.active_app, initial_active_app)

    def test_chain_with_negated_step_halts_before_execution(self):
        """In a multi-action chain, any negated step halts the entire chain in static preflight."""
        with patch("executor.Executor.execute_app") as mock_launch:
            response = self.engine.process_command("Open Notepad and don't close Chrome")
            self.assertIn("Chain stopped at step 2 of 2", response)
            self.assertIn("Completed: 0 actions", response)
            self.assertIn("Negated commands are not supported", response)
            mock_launch.assert_not_called()


class TestGate5C4ActionVerbSemantics(BaseGate5C4TestCase):
    """FIX B: Deterministic action verb classification and inversion prevention."""

    def test_intent_parser_maps_verbs_to_correct_families(self):
        """Verify IntentParser properly maps all open and close verbs."""
        parser = IntentParser()

        # Open family
        self.assertEqual(parser.parse("Open Notepad").goal, IntentParser.INTENT_OPEN_TARGET)
        self.assertEqual(parser.parse("Launch Chrome").goal, IntentParser.INTENT_OPEN_TARGET)
        self.assertEqual(parser.parse("Start Calculator").goal, IntentParser.INTENT_OPEN_TARGET)

        # Close family
        self.assertEqual(parser.parse("Close Chrome").goal, IntentParser.INTENT_CLOSE_APP)
        self.assertEqual(parser.parse("Stop Notepad").goal, IntentParser.INTENT_CLOSE_APP)
        self.assertEqual(parser.parse("Terminate Calculator").goal, IntentParser.INTENT_CLOSE_APP)
        self.assertEqual(parser.parse("Kill Chrome").goal, IntentParser.INTENT_CLOSE_APP)
        self.assertEqual(parser.parse("Quit Notepad").goal, IntentParser.INTENT_CLOSE_APP)

    @patch("app_closer.AppCloser.close_app")
    def test_stop_notepad_executes_close_not_open(self, mock_close):
        """'Stop Notepad' must route to close action, not open."""
        mock_close.return_value = (True, "Notepad closed")
        result = self.engine.process_command_to_result("Stop Notepad")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        mock_close.assert_called_once()
        self.assertIn("notepad", mock_close.call_args[0][0].lower())

    @patch("executor.Executor.execute_app")
    def test_stop_notepad_rejects_open_proposal(self, mock_launch):
        """If model proposes OPEN_APP for 'Stop Notepad', it must be REJECTED."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Stop Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with user close command", result.message)
            mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_unsupported_ambiguous_verb_fails_closed(self, mock_launch):
        """Unsupported action verbs must fail closed with validation failure."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "chrome"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("destroy chrome")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("Unsupported or ambiguous action verb 'destroy'", result.message)
        mock_launch.assert_not_called()


class TestGate5C4TargetMatchingHardening(BaseGate5C4TestCase):
    """FIX C: Target matching hardening without unsafe arbitrary token inclusion."""

    def test_exact_and_alias_matches_succeed(self):
        """Canonical aliases and exact matches continue to succeed."""
        self.assertTrue(self.engine._targets_match("notepad", "notepad"))
        self.assertTrue(self.engine._targets_match("code", "vs code"))
        self.assertTrue(self.engine._targets_match("chrome", "google chrome"))
        self.assertTrue(self.engine._targets_match("calc", "calculator"))

    def test_arbitrary_token_containment_rejected(self):
        """Unsafe token inclusion in natural-language phrases must be REJECTED."""
        self.assertFalse(self.engine._targets_match("notepad", "dont open notepad"))
        self.assertFalse(self.engine._targets_match("notepad", "stop notepad"))
        self.assertFalse(self.engine._targets_match("notepad", "fake notepad launcher"))
        self.assertFalse(self.engine._targets_match("calculator", "open notepad"))
        self.assertFalse(self.engine._targets_match("chrome", "kill chrome now"))
        self.assertFalse(self.engine._targets_match("calc", "do not calculate"))

    def test_different_applications_rejected(self):
        """Different concrete applications must never match."""
        self.assertFalse(self.engine._targets_match("notepad", "calculator"))
        self.assertFalse(self.engine._targets_match("calc", "chrome"))
        self.assertFalse(self.engine._targets_match("edge", "firefox"))


class TestGate5C4Regressions(BaseGate5C4TestCase):
    """Ensure legitimate user workflows remain fully operational."""

    @patch("executor.Executor.execute_app", return_value=(True, "launched"))
    def test_legitimate_open_commands(self, mock_launch):
        """Legitimate open commands continue to execute."""
        for cmd in ["Open Notepad", "Open Calculator", "Open VS Code", "Open Chrome"]:
            with self.subTest(command=cmd):
                result = self.engine.process_command_to_result(cmd)
                self.assertEqual(result.status, ExecutionStatus.SUCCESS)

    @patch("app_closer.AppCloser.close_app", return_value=(True, "closed"))
    def test_legitimate_close_command(self, mock_close):
        """Legitimate close command continues to execute."""
        result = self.engine.process_command_to_result("Close Chrome")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        mock_close.assert_called_once()

    @patch("executor.Executor.execute_app", return_value=(True, "launched"))
    def test_multi_action_chain_open_notepad_and_calc(self, mock_launch):
        """Legitimate multi-action chain executes sequentially."""
        response = self.engine.process_command("Open Notepad and Calculator")
        self.assertIn("Completed 2 actions successfully", response)

    @patch("executor.Executor.execute_app", return_value=(True, "launched"))
    @patch("app_closer.AppCloser.close_app", return_value=(True, "closed"))
    def test_multi_action_chain_open_then_close(self, mock_close, mock_launch):
        """'Open Notepad, then close it' executes sequentially through WindowCloseAction when window_resolver is active."""
        from models import WindowDisplayState, WindowInfo
        from window_resolver import MockWindowResolver

        wr = MockWindowResolver()
        eng = ArcEngine(allow_close=True, window_resolver=wr)
        eng.app_resolver = self._hermetic_app_resolver
        eng.planner.app_resolver = self._hermetic_app_resolver
        use_executor_trusting(eng, self._hermetic_app_resolver)
        eng.state = ArcEngine.STATE_ACTIVE
        eng.controller_mode = False

        def _launch_with_fg(*args, **kwargs):

            # M8.2: the real Executor records the PID it started; this mocked launch reports 2001.

            eng.executor.last_launch_pid = 2001
            wr.add_window(WindowInfo(
                hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "launched")

        mock_launch.side_effect = _launch_with_fg
        # M8.2: "close it" is bound to step 1's launch; report the PID (2001) owning the launched window.
        with patch.object(eng.execution_engine.observer, "is_process_running", return_value=True), \
             patch.object(eng.execution_engine.observer, "observe_state", return_value={
                 "telemetry_available": True, "process_running": True,
                 "app_launch_outcome": {"process_telemetry_available": True, "new_pid": True, "new_pids": [2001]}}):
            response = eng.process_command("Open Notepad, then close it")
        self.assertIn("Completed 2 actions successfully", response)
        self.assertIsNone(wr.get_window_by_hwnd(101))
        mock_close.assert_not_called()

    @patch("executor.Executor.execute_app", return_value=(True, "launched"))
    def test_abstract_workflows_preserved(self, mock_launch):
        """Abstract workflows continue to function."""
        # 1. Abstract with concrete target
        prop1 = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=prop1)
        res1 = self.engine.process_command_to_result("Prepare workspace with Notepad")
        self.assertEqual(res1.status, ExecutionStatus.SUCCESS)

        # 2. Pure abstract workflow
        prop2 = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
            ]
        })
        self.engine.reasoner.transport = MockTransport(default_response=prop2)
        res2 = self.engine.process_command_to_result("Prepare dev environment")
        self.assertEqual(res2.status, ExecutionStatus.SUCCESS)


if __name__ == "__main__":
    unittest.main()
