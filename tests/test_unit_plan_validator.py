"""
Unit tests for ARC PlanValidator component - Milestone 2A
"""

import os
import unittest
from unittest.mock import patch
from models import Intent, Plan, ExecutionStatus, FailureCategory, RiskLevel
from actions import Action, AppLaunchAction, AppCloseAction
from action_registry import ActionRegistry
from plan_validator import PlanValidator


class DummyUnregisteredAction(Action):
    def __init__(self):
        super().__init__(name="UnregisteredAction", parameters={})
    def validate(self):
        return True, "Valid"
    def execute(self):
        return True, "Executed", {}
    def observe(self):
        return True, "Observed"
    def get_expected_state(self):
        return None
    def rollback(self):
        return False, "Not supported"


class TestUnitPlanValidator(unittest.TestCase):

    def setUp(self):
        self.registry = ActionRegistry()
        self.validator = PlanValidator(action_registry=self.registry)

    def test_valid_plan_preflight_passes(self):
        intent = Intent(goal="OPEN_APP", entities={"target_app": "notepad"})
        action = AppLaunchAction(app_name="notepad")
        plan = Plan(intent=intent, actions=[action])

        valid, msg, status, category = self.validator.validate_plan(plan)
        self.assertTrue(valid)
        self.assertEqual(msg, "Plan preflight validation passed.")
        self.assertIsNone(status)

    def test_unregistered_action_plan_rejected(self):
        intent = Intent(goal="UNKNOWN")
        unregistered = DummyUnregisteredAction()
        plan = Plan(intent=intent, actions=[unregistered])

        valid, msg, status, category = self.validator.validate_plan(plan)
        self.assertFalse(valid)
        self.assertIn("is not registered in ActionRegistry", msg)
        self.assertEqual(status, ExecutionStatus.FAILED)
        self.assertEqual(category, FailureCategory.ACTION_VALIDATION_FAILED)

    def test_missing_schema_param_plan_rejected(self):
        intent = Intent(goal="OPEN_APP")
        # AppLaunchAction missing required app_name parameter
        action = AppLaunchAction(app_name="")
        plan = Plan(intent=intent, actions=[action])

        valid, msg, status, category = self.validator.validate_plan(plan)
        self.assertFalse(valid)
        self.assertIn("Missing required parameter 'app_name'", msg)
        self.assertEqual(status, ExecutionStatus.FAILED)

    def test_safety_freeze_high_risk_plan_rejected(self):
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            intent = Intent(goal="CLOSE_APP", entities={"target_app": "notepad"})
            action = AppCloseAction(app_name="notepad")
            plan = Plan(intent=intent, actions=[action])

            valid, msg, status, category = self.validator.validate_plan(plan)
            self.assertFalse(valid)
            self.assertIn("disabled in development mode", msg)
            self.assertEqual(status, ExecutionStatus.BLOCKED)
            self.assertEqual(category, FailureCategory.SAFETY_BLOCKED)


if __name__ == "__main__":
    unittest.main()
