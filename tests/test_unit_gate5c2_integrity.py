"""
ARC Gate 5C.2 — Target & Action Integrity Unit Test Suite
100% Offline, Deterministic, Zero-Network Tests.

Verifies:
1. Action-Goal Integrity (OPEN vs CLOSE conflicts rejected)
2. Target Integrity (Target mismatches rejected, canonical aliases accepted)
3. Abstract Workflow Integrity (Concrete targets in abstract prefixes enforced; pure abstract workflows preserved)
4. Scope Integrity (Single-action commands cannot expand into unexpected multi-intent plans)
5. Fail-Closed Invariants (Missing/malformed targets and integrity failures halt before execution)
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
from reasoning_transport import MockTransport
from tests.hermetic_support import use_executor_trusting


class BaseIntegrityTestCase(unittest.TestCase):
    """Base test case setting up offline mocks and environment cleanups."""

    def setUp(self):
        # Prevent ANTIGRAVITY_AGENT environment variable from triggering dev-mode safety freeze during tests
        self._env_patch = patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        if "ANTIGRAVITY_AGENT" in os.environ:
            del os.environ["ANTIGRAVITY_AGENT"]

        # Mock Verifier and Observer so tests don't depend on live OS windows/processes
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
        self.engine = ArcEngine()
        self.engine.state = ArcEngine.STATE_ACTIVE
        self.engine.app_resolver = self._hermetic_app_resolver
        self.engine.planner.app_resolver = self._hermetic_app_resolver
        use_executor_trusting(self.engine, self._hermetic_app_resolver)
        self.engine.controller_mode = False

    def _make_hermetic_app_resolver(self) -> AppResolver:
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c2_")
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


class TestGate5C2ActionIntegrity(BaseIntegrityTestCase):
    """Action-goal integrity tests (GAP A)"""

    @patch("executor.Executor.execute_app")
    def test_open_notepad_accepts_open_notepad(self, mock_launch):
        """Open Notepad -> OPEN_APP/notepad is ACCEPTED."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        # Force reasoner path to test reconciliation
        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.SUCCESS)
            mock_launch.assert_called_once()
            self.assertIn("notepad", mock_launch.call_args[0][0].lower())

    @patch("app_closer.AppCloser.close_app")
    def test_open_notepad_rejects_close_notepad(self, mock_close):
        """Open Notepad -> CLOSE_APP/notepad is REJECTED (action goal conflict)."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with user open/launch command", result.message)
            mock_close.assert_not_called()

    @patch("app_closer.AppCloser.close_app")
    def test_close_chrome_accepts_close_chrome(self, mock_close):
        """Close Chrome -> CLOSE_APP/chrome is ACCEPTED (with explicit engine allow_close=True)."""
        mock_close.return_value = (True, "closed")
        engine = ArcEngine(allow_close=True)
        engine.state = ArcEngine.STATE_ACTIVE
        engine.app_resolver = self._hermetic_app_resolver
        engine.planner.app_resolver = self._hermetic_app_resolver
        use_executor_trusting(engine, self._hermetic_app_resolver)
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "chrome"}}]
        })
        engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(engine, "_is_direct_command", return_value=False):
            result = engine.process_command_to_result("Close Chrome")
            self.assertEqual(result.status, ExecutionStatus.SUCCESS)
            mock_close.assert_called_once()
            self.assertIn("chrome", mock_close.call_args[0][0].lower())

    @patch("executor.Executor.execute_app")
    def test_close_chrome_rejects_open_chrome(self, mock_launch):
        """Close Chrome -> OPEN_APP/chrome is REJECTED (action goal conflict)."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "chrome"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Close Chrome")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with user close command", result.message)
            mock_launch.assert_not_called()

    @patch("app_closer.AppCloser.close_app")
    def test_open_website_rejects_close_chrome(self, mock_close):
        """Open website -> CLOSE_APP/chrome is REJECTED."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "chrome"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open https://example.com")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with user open/launch command", result.message)
            mock_close.assert_not_called()


class TestGate5C2TargetIntegrity(BaseIntegrityTestCase):
    """Target integrity and alias canonicalization tests"""

    @patch("executor.Executor.execute_app")
    def test_open_notepad_rejects_open_calculator(self, mock_launch):
        """Open Notepad -> OPEN_APP/calculator is REJECTED (target mismatch)."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with user-requested target", result.message)
            mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_open_calculator_rejects_open_notepad(self, mock_launch):
        """Open Calculator -> OPEN_APP/notepad is REJECTED (target mismatch)."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Calculator")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertTrue(
                "conflicts with user-requested target" in result.message.lower()
                or "incompatible with requested category" in result.message.lower()
            )
            mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_target_alias_resolves_and_accepts(self, mock_launch):
        """'Open VS Code' with proposal OPEN_APP(code) is ACCEPTED via alias set."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "code"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open VS Code")
            self.assertEqual(result.status, ExecutionStatus.SUCCESS)
            mock_launch.assert_called_once()

    @patch("executor.Executor.execute_app")
    def test_unresolved_conflicting_target_rejects(self, mock_launch):
        """'Open Blender' with proposal OPEN_APP(calc) is REJECTED."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("Open Blender")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("conflicts with user-requested target 'blender'", result.message)
        mock_launch.assert_not_called()


class TestGate5C2AbstractWorkflowIntegrity(BaseIntegrityTestCase):
    """Abstract workflow prefix and concrete target extraction tests (GAP B)"""

    @patch("executor.Executor.execute_app")
    def test_prepare_dev_environment_preserves_abstract_workflow(self, mock_launch):
        """'prepare dev environment' has no concrete target -> Mode C2 exemption applies."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
            ]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("prepare dev environment")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 2)

    @patch("executor.Executor.execute_app")
    def test_prepare_workspace_with_notepad_validates_notepad(self, mock_launch):
        """'prepare workspace with notepad' extracts notepad and ACCEPTS OPEN_APP(notepad)."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("prepare workspace with notepad")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)
        self.assertIn("notepad", mock_launch.call_args[0][0].lower())

    @patch("executor.Executor.execute_app")
    def test_prepare_workspace_with_notepad_rejects_calculator_proposal(self, mock_launch):
        """'prepare workspace with notepad' REJECTS proposal OPEN_APP(calc)."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "calc"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("prepare workspace with notepad")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("conflicts with user-requested target 'notepad'", result.message)
        mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_setup_chrome_validates_chrome(self, mock_launch):
        """'setup chrome' extracts chrome and ACCEPTS OPEN_APP(chrome)."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "chrome"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("setup chrome")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)
        self.assertIn("chrome", mock_launch.call_args[0][0].lower())

    @patch("executor.Executor.execute_app")
    def test_configure_workspace_using_vscode_validates_vscode(self, mock_launch):
        """'configure workspace using VS Code' extracts VS Code and ACCEPTS OPEN_APP(code)."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "code"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("configure workspace using VS Code")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 1)


class TestGate5C2ScopeIntegrity(BaseIntegrityTestCase):
    """Scope integrity and unexpected intent expansion tests (GAP C)"""

    @patch("executor.Executor.execute_app")
    def test_open_notepad_single_intent_accepted(self, mock_launch):
        """Open Notepad -> single correct intent is ACCEPTED."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.SUCCESS)
            mock_launch.assert_called_once()

    @patch("executor.Executor.execute_app")
    def test_open_notepad_additional_unrelated_intent_rejected(self, mock_launch):
        """Open Notepad -> OPEN_APP(notepad) + OPEN_APP(calc) is REJECTED (unauthorized scope)."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
            ]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertTrue(
                "unexpected additional intent" in result.message.lower()
                or "conflicts with user-requested target" in result.message.lower()
            )
            mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("app_closer.AppCloser.close_app")
    def test_open_notepad_opposing_action_same_target_rejected(self, mock_close, mock_launch):
        """Open Notepad -> OPEN_APP(notepad) + CLOSE_APP(notepad) is REJECTED."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "CLOSE_APP", "entities": {"target_app": "notepad"}}
            ]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            mock_launch.assert_not_called()
            mock_close.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_abstract_multi_step_workflow_preserved(self, mock_launch):
        """Abstract workflows ('setup workspace') legitimately preserve multi-intent proposals."""
        mock_launch.return_value = (True, "launched")
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
            ]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        result = self.engine.process_command_to_result("setup workspace")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(mock_launch.call_count, 2)


class TestGate5C2FailClosedBehavior(BaseIntegrityTestCase):
    """Fail-closed invariants for invalid/malformed proposals"""

    @patch("executor.Executor.execute_app")
    def test_missing_target_fails_closed(self, mock_launch):
        """Missing target in proposal fails closed with ACTION_VALIDATION_FAILED."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_unsupported_action_fails_closed(self, mock_launch):
        """Unsupported action goal in proposal fails closed."""
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "FLY_DRONE", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", return_value=False):
            result = self.engine.process_command_to_result("Open Notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            mock_launch.assert_not_called()

    @patch("executor.Executor.execute_app")
    def test_chain_preflight_halts_when_step2_has_action_goal_conflict(self, mock_launch):
        """In chain ('open calc and open notepad'), if step 2 proposes CLOSE_APP -> Step 1 never runs."""
        mock_launch.return_value = (True, "launched")
        # Step 2 proposal attempts to close notepad instead of opening it
        proposal_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_APP", "entities": {"target_app": "notepad"}}]
        })
        self.engine.reasoner.transport = MockTransport(default_response=proposal_json)

        with patch.object(self.engine, "_is_direct_command", side_effect=lambda intent: intent.entities.get("target") == "calc"):
            response = self.engine.process_command("open calc and open notepad")
            self.assertIn("Chain stopped at step 2 of 2", response)
            self.assertIn("conflicts with user open/launch command", response)
            # Invariant: Step 1 ('open calc') was NEVER executed
            mock_launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
