"""
Unit tests for ARC Reasoner & ActionRegistry components - Milestone 2A
"""

import unittest
from models import Context, Intent, ReasoningRequest, ProposalStatus, RiskLevel
from action_registry import ActionRegistry
from reasoner import MockReasoner
from actions import AppLaunchAction


class TestUnitReasonerAndRegistry(unittest.TestCase):

    def setUp(self):
        self.registry = ActionRegistry()
        self.reasoner = MockReasoner()

    def test_action_registry_defaults(self):
        self.assertTrue(self.registry.is_registered("AppLaunch"))
        self.assertTrue(self.registry.is_registered("FileOpen"))
        self.assertTrue(self.registry.is_registered("WebOpen"))
        self.assertTrue(self.registry.is_registered("AppClose"))
        self.assertTrue(self.registry.is_registered("CreateFilePrepare"))

        spec = self.registry.get_spec("AppClose")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.risk_level, RiskLevel.HIGH)

    def test_action_registry_schema_validation(self):
        # Valid parameters
        valid, msg = self.registry.validate_schema("AppLaunch", {"app_name": "notepad"})
        self.assertTrue(valid)

        # Missing parameter
        valid, msg = self.registry.validate_schema("AppLaunch", {})
        self.assertFalse(valid)
        self.assertIn("Missing required parameter 'app_name'", msg)

        # Unregistered action
        valid, msg = self.registry.validate_schema("NonexistentAction", {})
        self.assertFalse(valid)
        self.assertIn("is not registered", msg)

    def test_action_registry_create_action(self):
        intent = Intent(goal="OPEN_APP", entities={"target_app": "calc"})
        actions = self.registry.create_action(intent)
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], AppLaunchAction)
        self.assertEqual(actions[0].parameters["app_name"], "calc")

    def test_mock_reasoner_proposed_status(self):
        req = ReasoningRequest(raw_command="prepare dev environment", context=Context())
        proposal = self.reasoner.propose(req)

        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 2)
        self.assertEqual(proposal.proposed_intents[0].entities["target_app"], "notepad")
        self.assertEqual(proposal.proposed_intents[1].entities["target_app"], "calc")

    def test_mock_reasoner_clarification_required_status(self):
        req = ReasoningRequest(raw_command="open file", context=Context())
        proposal = self.reasoner.propose(req)

        self.assertEqual(proposal.status, ProposalStatus.CLARIFICATION_REQUIRED)
        self.assertIn("Which file would you like to open?", proposal.clarification_message)

    def test_mock_reasoner_unsupported_status(self):
        req = ReasoningRequest(raw_command="fly drone", context=Context())
        proposal = self.reasoner.propose(req)

        self.assertEqual(proposal.status, ProposalStatus.UNSUPPORTED)
        self.assertIn("does not support the requested capability", proposal.clarification_message)

    def test_mock_reasoner_invalid_status(self):
        req = ReasoningRequest(raw_command="invalid request", context=Context())
        proposal = self.reasoner.propose(req)

        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Invalid or malformed", proposal.clarification_message)


if __name__ == "__main__":
    unittest.main()
