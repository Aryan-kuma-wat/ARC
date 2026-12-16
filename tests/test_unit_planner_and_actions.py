"""
Unit Tests for Planner and Action abstractions - Milestone 1A
Tests Plan creation, Action validation, and RiskLevel assignments using mocks.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock
from models import Intent, Plan, RiskLevel, ExecutionResult, ExecutionStatus
from planner import Planner
from actions import AppLaunchAction, FileOpenAction, WebOpenAction, AppCloseAction, CreateFilePrepareAction


class TestUnitPlannerAndActions(unittest.TestCase):
    """Unit tests for Planner, Action validation, and data model consistency"""

    def setUp(self):
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_pa_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        dummy_exe = os.path.join(tmp_dir, "notepad.exe")  # M6.6: known app must resolve to its allowlisted image
        with open(dummy_exe, "wb") as f:
            f.write(b"MZ")

        self.mock_app_resolver = MagicMock()
        self.mock_file_resolver = MagicMock()
        self.mock_web_resolver = MagicMock()

        self.mock_app_resolver._trusted_roots = (tmp_dir,)
        self.mock_app_resolver.resolve.return_value = dummy_exe
        self.mock_app_resolver.is_known_app_or_browser.return_value = True
        
        self.planner = Planner(
            app_resolver=self.mock_app_resolver,
            file_resolver=self.mock_file_resolver,
            web_resolver=self.mock_web_resolver
        )

    def test_planner_maps_open_app_intent(self):
        """Test Planner creates valid Plan with AppLaunchAction"""
        intent = Intent(goal="OPEN_APP", entities={"target_app": "notepad"})
        plan = self.planner.create_plan(intent)
        
        self.assertIsInstance(plan, Plan)
        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)
        self.assertIsInstance(plan.actions[0], AppLaunchAction)
        self.assertEqual(plan.actions[0].risk_level, RiskLevel.LOW)

    def test_planner_maps_create_new_file_intent(self):
        """Test Planner creates valid Plan with CreateFilePrepareAction for 'word'"""
        intent = Intent(
            goal="CREATE_NEW_FILE",
            entities={"item": "new file", "target_app": "word"},
            context={"app": "word"}
        )
        plan = self.planner.create_plan(intent)
        
        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)
        self.assertIsInstance(plan.actions[0], CreateFilePrepareAction)
        self.assertEqual(plan.actions[0].parameters.get("target_app"), "word")

    def test_action_validation_failure(self):
        """Test action validation failure creates invalid Plan"""
        self.mock_app_resolver.resolve.return_value = None  # App not found
        intent = Intent(goal="OPEN_APP", entities={"target_app": "nonexistent_app"})
        plan = self.planner.create_plan(intent)
        
        self.assertFalse(plan.is_valid)
        self.assertIn("Could not find application", plan.validation_error)

    def test_app_close_action_risk_level(self):
        """Test AppCloseAction has HIGH risk level"""
        action = AppCloseAction(app_name="chrome")
        self.assertEqual(action.risk_level, RiskLevel.HIGH)

    def test_execution_result_model(self):
        """Test ExecutionResult data model structure"""
        result = ExecutionResult(
            status=ExecutionStatus.SUCCESS,
            message="Test message",
            action_results=[{"action": "AppLaunch", "success": True}],
            observations=[{"action": "AppLaunch", "success": True, "message": "Observed"}]
        )
        self.assertTrue(result.success)
        self.assertEqual(result.message, "Test message")
        self.assertEqual(len(result.action_results), 1)
        self.assertEqual(len(result.observations), 1)


if __name__ == "__main__":
    unittest.main()
