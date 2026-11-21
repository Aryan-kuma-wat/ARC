"""
Unit tests for ARC Reasoning Proposal Contract & Structural Validation - Milestone 2B.1
Verifies strict JSON parsing, structural schema conformance, string constraints, and
capability-specific entity validation offline with zero network or external dependencies.
"""

import json
import unittest
from models import ProposalStatus, Intent
from gemini_reasoner import (
    parse_and_validate_proposal,
    MAX_PLAN_LENGTH,
    MAX_ENTITY_LENGTH,
    MAX_TEXT_LENGTH
)


class TestUnitProposalValidation(unittest.TestCase):
    """Test suite for reasoning response contract parsing and validation"""

    def test_valid_proposed_single_intent(self):
        raw = """
        {
            "status": "PROPOSED",
            "reasoning_summary": "Open Notepad application.",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {
                        "target_app": "notepad"
                    }
                }
            ]
        }
        """
        proposal = parse_and_validate_proposal(raw, raw_command="launch notepad")
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 1)
        self.assertEqual(proposal.reasoning_summary, "Open Notepad application.")

        intent = proposal.proposed_intents[0]
        self.assertIsInstance(intent, Intent)
        self.assertEqual(intent.goal, "OPEN_APP")
        self.assertEqual(intent.entities, {"target_app": "notepad"})
        self.assertEqual(intent.raw_command, "launch notepad")

    def test_valid_proposed_multiple_intents(self):
        raw = """
        {
            "status": "PROPOSED",
            "reasoning_summary": "Prepare development workspace.",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}},
                {"goal": "OPEN_WEBSITE", "entities": {"website": "https://github.com"}}
            ]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 3)
        self.assertEqual(proposal.proposed_intents[0].goal, "OPEN_APP")
        self.assertEqual(proposal.proposed_intents[1].goal, "OPEN_APP")
        self.assertEqual(proposal.proposed_intents[2].goal, "OPEN_WEBSITE")

    def test_valid_proposed_all_supported_goals(self):
        goals_and_entities = [
            ("OPEN_APP", {"target_app": "notepad"}),
            ("OPEN_FILE", {"path_ref": "report.docx"}),
            ("OPEN_WEBSITE", {"website": "https://google.com"}),
            ("OPEN_IN_BROWSER", {"website": "https://google.com", "browser": "edge"}),
            ("CREATE_NEW_FILE", {"target_app": "word"}),
        ]
        intents_json = [
            {"goal": g, "entities": e} for g, e in goals_and_entities
        ]
        raw = f"""
        {{
            "status": "PROPOSED",
            "intents": {intents_json}
        }}
        """.replace("'", '"')

        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 5)
        for idx, (expected_goal, expected_entities) in enumerate(goals_and_entities):
            self.assertEqual(proposal.proposed_intents[idx].goal, expected_goal)
            self.assertEqual(proposal.proposed_intents[idx].entities, expected_entities)

    def test_valid_proposed_with_markdown_fences(self):
        raw = """```json
        {
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}
            ]
        }
        ```"""
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 1)

    def test_valid_clarification_required(self):
        raw = """
        {
            "status": "CLARIFICATION_REQUIRED",
            "clarification_message": "Which document would you like me to open?",
            "reasoning_summary": "User did not specify a document name."
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.CLARIFICATION_REQUIRED)
        self.assertEqual(len(proposal.proposed_intents), 0)
        self.assertEqual(
            proposal.clarification_message,
            "Which document would you like me to open?"
        )
        self.assertEqual(
            proposal.reasoning_summary,
            "User did not specify a document name."
        )

    def test_valid_unsupported(self):
        raw = """
        {
            "status": "UNSUPPORTED",
            "clarification_message": "ARC cannot fly drones. ARC only supports desktop operations.",
            "reasoning_summary": "Drone flight is outside capability registry."
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.UNSUPPORTED)
        self.assertEqual(len(proposal.proposed_intents), 0)
        self.assertIn("cannot fly drones", proposal.clarification_message)

    def test_malformed_json_returns_invalid(self):
        raw = "{status: 'PROPOSED', missing_quotes: true"
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Malformed JSON", proposal.clarification_message)

    def test_empty_or_whitespace_or_non_string_returns_invalid(self):
        for invalid_input in ["", "   \n\t  ", None, 12345, []]:
            proposal = parse_and_validate_proposal(invalid_input)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)

    def test_root_not_a_json_object_returns_invalid(self):
        for raw in ['["PROPOSED"]', '"PROPOSED"', '123', 'true']:
            proposal = parse_and_validate_proposal(raw)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("root must be a JSON object", proposal.clarification_message)

    def test_unexpected_root_keys_rejected(self):
        raw = """
        {
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}],
            "unexpected_root_key": "not_allowed"
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Unexpected root key(s)", proposal.clarification_message)
        self.assertIn("unexpected_root_key", proposal.clarification_message)

    def test_missing_status_key_rejected(self):
        raw = """
        {
            "reasoning_summary": "No status key provided",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Missing required 'status' key", proposal.clarification_message)

    def test_invalid_status_value_rejected(self):
        for bad_status in ["SOMETHING_ELSE", "INVALID", 123, ""]:
            raw = json.dumps({"status": bad_status})
            proposal = parse_and_validate_proposal(raw)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("Invalid status", proposal.clarification_message)

    def test_proposed_missing_intents_key_rejected(self):
        raw = '{"status": "PROPOSED"}'
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("requires 'intents' list", proposal.clarification_message)

    def test_proposed_intents_not_a_list_rejected(self):
        raw = '{"status": "PROPOSED", "intents": "not-a-list"}'
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("must be a list", proposal.clarification_message)

    def test_proposed_zero_intents_rejected(self):
        raw = '{"status": "PROPOSED", "intents": []}'
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("requires at least one intent", proposal.clarification_message)

    def test_proposed_more_than_five_intents_rejected(self):
        intents = [
            {"goal": "OPEN_APP", "entities": {"target_app": f"app_{i}"}}
            for i in range(MAX_PLAN_LENGTH + 1)
        ]
        raw = f"""
        {{
            "status": "PROPOSED",
            "intents": {intents}
        }}
        """.replace("'", '"')
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("exceeds maximum limit", proposal.clarification_message)

    def test_clarification_required_with_intents_rejected(self):
        raw = """
        {
            "status": "CLARIFICATION_REQUIRED",
            "clarification_message": "Which file?",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("must not contain proposed intents", proposal.clarification_message)

    def test_clarification_required_missing_or_empty_message_rejected(self):
        for bad_msg in ["", "   ", None]:
            raw = json.dumps({
                "status": "CLARIFICATION_REQUIRED",
                "clarification_message": bad_msg
            })
            proposal = parse_and_validate_proposal(raw)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("requires a non-empty 'clarification_message'", proposal.clarification_message)

    def test_unsupported_with_intents_rejected(self):
        raw = """
        {
            "status": "UNSUPPORTED",
            "clarification_message": "Cannot fly drone.",
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("must not contain proposed intents", proposal.clarification_message)

    def test_unsupported_missing_or_empty_message_rejected(self):
        raw = '{"status": "UNSUPPORTED", "clarification_message": ""}'
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("requires a non-empty 'clarification_message'", proposal.clarification_message)

    def test_unexpected_intent_keys_rejected(self):
        raw = """
        {
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "notepad"},
                    "unauthorized_key": 42
                }
            ]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("unexpected key(s)", proposal.clarification_message)
        self.assertIn("unauthorized_key", proposal.clarification_message)

    def test_intent_missing_goal_or_entities_rejected(self):
        raw_missing_goal = """
        {
            "status": "PROPOSED",
            "intents": [{"entities": {"target_app": "notepad"}}]
        }
        """
        proposal = parse_and_validate_proposal(raw_missing_goal)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("missing required 'goal' key", proposal.clarification_message)

        raw_missing_entities = """
        {
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP"}]
        }
        """
        proposal = parse_and_validate_proposal(raw_missing_entities)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("missing required 'entities' key", proposal.clarification_message)

    def test_unsupported_goal_rejected(self):
        raw = """
        {
            "status": "PROPOSED",
            "intents": [{"goal": "DELETE_ALL_DATA", "entities": {"target_app": "os"}}]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("unsupported goal 'DELETE_ALL_DATA'", proposal.clarification_message)

    def test_intent_entities_not_a_dict_rejected(self):
        raw = """
        {
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": "notepad"}]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("'entities' must be a dictionary", proposal.clarification_message)

    def test_capability_missing_required_entity_rejected(self):
        cases = [
            ("OPEN_APP", {}),
            ("OPEN_FILE", {}),
            ("OPEN_WEBSITE", {}),
            ("OPEN_IN_BROWSER", {"website": "https://google.com"}),  # missing browser
            ("CREATE_NEW_FILE", {}),
            ("CLOSE_APP", {}),
        ]
        for goal, entities in cases:
            raw = f"""
            {{
                "status": "PROPOSED",
                "intents": [{{"goal": "{goal}", "entities": {entities}}}]
            }}
            """.replace("'", '"')
            proposal = parse_and_validate_proposal(raw)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("missing required entity", proposal.clarification_message)

    def test_capability_unexpected_or_forbidden_entity_rejected(self):
        # OPEN_APP with extra path_ref
        raw = """
        {
            "status": "PROPOSED",
            "intents": [
                {
                    "goal": "OPEN_APP",
                    "entities": {"target_app": "notepad", "path_ref": "invalid.txt"}
                }
            ]
        }
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("contains unexpected entity", proposal.clarification_message)
        self.assertIn("path_ref", proposal.clarification_message)

    def test_entity_value_not_a_string_rejected(self):
        for bad_val in [123, True, ["notepad"], {"nested": "value"}, None]:
            raw = json.dumps({
                "status": "PROPOSED",
                "intents": [
                    {"goal": "OPEN_APP", "entities": {"target_app": bad_val}}
                ]
            })
            proposal = parse_and_validate_proposal(raw)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("must be a string", proposal.clarification_message)

    def test_entity_value_empty_or_whitespace_only_rejected(self):
        for empty_val in ["", "   ", "\t"]:
            raw = json.dumps({
                "status": "PROPOSED",
                "intents": [
                    {"goal": "OPEN_APP", "entities": {"target_app": empty_val}}
                ]
            })
            proposal = parse_and_validate_proposal(raw)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("cannot be empty", proposal.clarification_message)

    def test_entity_value_string_length_exceeded_rejected(self):
        long_val = "a" * (MAX_ENTITY_LENGTH + 1)
        raw = f"""
        {{
            "status": "PROPOSED",
            "intents": [
                {{"goal": "OPEN_APP", "entities": {{"target_app": "{long_val}"}}}}
            ]
        }}
        """
        proposal = parse_and_validate_proposal(raw)
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("exceeds maximum length", proposal.clarification_message)

    def test_entity_value_control_characters_rejected(self):
        for bad_char in ["\x00", "\x07", "\x1b", "\x7f", "\n", "\t"]:
            bad_str = f"app{bad_char}name"
            raw = json.dumps({
                "status": "PROPOSED",
                "intents": [
                    {"goal": "OPEN_APP", "entities": {"target_app": bad_str}}
                ]
            })
            proposal = parse_and_validate_proposal(raw)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("forbidden control characters", proposal.clarification_message)

    def test_summary_and_clarification_length_and_control_chars_rejected(self):
        # Summary too long
        long_summary = "a" * (MAX_TEXT_LENGTH + 1)
        raw1 = json.dumps({
            "status": "PROPOSED",
            "reasoning_summary": long_summary,
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        proposal1 = parse_and_validate_proposal(raw1)
        self.assertEqual(proposal1.status, ProposalStatus.INVALID)
        self.assertIn("exceeds maximum length", proposal1.clarification_message)

        # Clarification message too long
        long_clarify = "a" * (MAX_TEXT_LENGTH + 1)
        raw2 = json.dumps({
            "status": "CLARIFICATION_REQUIRED",
            "clarification_message": long_clarify
        })
        proposal2 = parse_and_validate_proposal(raw2)
        self.assertEqual(proposal2.status, ProposalStatus.INVALID)
        self.assertIn("exceeds maximum length", proposal2.clarification_message)

        # Control characters in clarification message
        raw3 = json.dumps({
            "status": "CLARIFICATION_REQUIRED",
            "clarification_message": "Which file?\x00"
        })
        proposal3 = parse_and_validate_proposal(raw3)
        self.assertEqual(proposal3.status, ProposalStatus.INVALID)
        self.assertIn("forbidden control characters", proposal3.clarification_message)


if __name__ == "__main__":
    unittest.main()
