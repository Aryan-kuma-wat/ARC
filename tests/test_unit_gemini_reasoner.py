"""
Unit tests for ARC Gemini Reasoner & Request Construction - Milestone 2B.2
Verifies request construction, minimal context filtering, capability reflection,
mock transport integration, and strict error distinction.
"""

import unittest
from models import Context, ExecutionStatus, ProposalStatus, ReasoningRequest, Intent
from action_registry import ActionRegistry
from reasoning_transport import MockTransport, TransportError, TransportTimeoutError
from gemini_reasoner import (
    GeminiReasoner,
    build_reasoning_prompt,
    extract_verified_context
)


class TestUnitGeminiReasoner(unittest.TestCase):
    """Test suite for Gemini Reasoner and request serialization"""

    def setUp(self):
        self.registry = ActionRegistry()

    # -------------------------------------------------------------------------
    # 1. Request Construction & Context Serialization Tests
    # -------------------------------------------------------------------------

    def test_request_construction_includes_raw_command(self):
        req = ReasoningRequest(raw_command="prepare dev workspace", context=Context())
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        self.assertEqual(payload["user_goal"], "prepare dev workspace")
        self.assertIn("user_goal", payload)

    def test_request_construction_includes_only_non_none_verified_context(self):
        ctx = Context(
            active_app="notepad",
            last_opened_app="notepad",
            last_opened_browser=None,
            last_referenced_file="C:\\docs\\report.txt",
            last_referenced_website=None
        )
        verified = extract_verified_context(ctx)

        self.assertEqual(verified, {
            "active_app": "notepad",
            "last_opened_app": "notepad",
            "last_referenced_file": "C:\\docs\\report.txt"
        })
        self.assertNotIn("last_opened_browser", verified)
        self.assertNotIn("last_referenced_website", verified)

    def test_request_construction_empty_context_serializes_empty_dict(self):
        ctx = Context()  # all Category A fields are None
        verified = extract_verified_context(ctx)
        self.assertEqual(verified, {})

        req = ReasoningRequest(raw_command="open calc", context=ctx)
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())
        self.assertEqual(payload["verified_context"], {})

    def test_request_construction_none_context_serializes_empty_dict(self):
        verified = extract_verified_context(None)
        self.assertEqual(verified, {})

        req = ReasoningRequest(raw_command="open calc", context=None)
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())
        self.assertEqual(payload["verified_context"], {})

    def test_request_construction_excludes_recent_commands(self):
        ctx = Context(
            active_app="chrome",
            recent_commands=["start", "open notepad", "open calc", "prepare dev workspace"]
        )
        payload = build_reasoning_prompt(
            ReasoningRequest(raw_command="test command", context=ctx),
            self.registry.get_capability_descriptors()
        )

        self.assertNotIn("recent_commands", payload)
        self.assertNotIn("recent_commands", payload["verified_context"])
        # Ensure raw command history strings do not appear in the payload
        payload_str = str(payload)
        self.assertNotIn("open calc", payload_str)
        self.assertNotIn("open notepad", payload_str)

    def test_request_construction_excludes_category_b_metadata(self):
        ctx = Context(
            active_app="word",
            last_intent_goal="OPEN_APP",
            last_execution_status=ExecutionStatus.SUCCESS,
            last_trace_id="trace-12345-uuid"
        )
        payload = build_reasoning_prompt(
            ReasoningRequest(raw_command="test", context=ctx),
            self.registry.get_capability_descriptors()
        )

        self.assertNotIn("last_intent_goal", payload["verified_context"])
        self.assertNotIn("last_execution_status", payload["verified_context"])
        self.assertNotIn("last_trace_id", payload["verified_context"])
        payload_str = str(payload)
        self.assertNotIn("trace-12345-uuid", payload_str)

    def test_request_construction_capabilities_derived_from_registry(self):
        descriptors = self.registry.get_capability_descriptors()
        req = ReasoningRequest(raw_command="test", context=Context())
        payload = build_reasoning_prompt(req, descriptors)

        self.assertEqual(payload["supported_capabilities"], descriptors)
        goals = [cap["goal"] for cap in payload["supported_capabilities"]]
        self.assertIn("OPEN_APP", goals)
        self.assertIn("OPEN_FILE", goals)
        self.assertIn("OPEN_WEBSITE", goals)
        self.assertIn("OPEN_IN_BROWSER", goals)
        self.assertIn("CREATE_NEW_FILE", goals)
        self.assertIn("CLOSE_APP", goals)
        # Verify deprecated/fallback goals are not in capabilities
        self.assertNotIn("OPEN_TARGET", goals)

    def test_request_construction_instructions_demand_json_and_forbid_external_text(self):
        req = ReasoningRequest(raw_command="test", context=Context())
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())
        instructions = payload["instructions"]

        self.assertIn("Return ONLY valid JSON", instructions)
        self.assertIn("Do not include markdown fences or text outside the JSON response", instructions)
        self.assertIn("Never invent actions", instructions)
        self.assertIn("CLARIFICATION_REQUIRED", instructions)
        self.assertIn("UNSUPPORTED", instructions)

    def test_request_construction_does_not_mutate_context(self):
        ctx = Context(
            active_app="notepad",
            last_referenced_file="doc.txt",
            recent_commands=["cmd1"]
        )
        original_commands = list(ctx.recent_commands)
        req = ReasoningRequest(raw_command="goal", context=ctx)
        build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        self.assertEqual(ctx.active_app, "notepad")
        self.assertEqual(ctx.last_referenced_file, "doc.txt")
        self.assertEqual(ctx.recent_commands, original_commands)

    # -------------------------------------------------------------------------
    # 2. ActionRegistry Capability Descriptors
    # -------------------------------------------------------------------------

    def test_action_registry_get_capability_descriptors_default(self):
        descriptors = self.registry.get_capability_descriptors()
        # 6 core open/close-app goals + 7 integrated Gate 5D window goals (M6.3)
        self.assertEqual(len(descriptors), 13)
        for desc in descriptors:
            self.assertIn("goal", desc)
            self.assertIn("description", desc)
            self.assertIn("required_entities", desc)
            self.assertIsInstance(desc["required_entities"], list)
            self.assertTrue(len(desc["required_entities"]) >= 1)

    def test_action_registry_get_capability_descriptors_excludes_unregistered_action(self):
        # Remove an action from the registry
        del self.registry._specs["AppClose"]
        descriptors = self.registry.get_capability_descriptors()
        goals = [d["goal"] for d in descriptors]
        self.assertNotIn("CLOSE_APP", goals)
        self.assertEqual(len(descriptors), 12)

    # -------------------------------------------------------------------------
    # 3. Gemini Reasoner Propose & MockTransport Integration Tests
    # -------------------------------------------------------------------------

    def test_gemini_reasoner_valid_response_produces_proposed(self):
        valid_json = """
        {
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
            ]
        }
        """
        transport = MockTransport(default_response=valid_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        req = ReasoningRequest(raw_command="setup workspace", context=Context())
        proposal = reasoner.propose(req)

        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 2)
        self.assertEqual(proposal.proposed_intents[0].goal, "OPEN_APP")
        self.assertEqual(proposal.proposed_intents[0].entities["target_app"], "notepad")
        self.assertEqual(proposal.proposed_intents[0].raw_command, "setup workspace")
        self.assertEqual(proposal.proposed_intents[1].goal, "OPEN_APP")
        self.assertEqual(proposal.proposed_intents[1].entities["target_app"], "calc")
        self.assertIsNone(proposal.reasoning_summary)

    def test_gemini_reasoner_markdown_fences_stripped_and_parsed(self):
        fenced_json = """```json
        {
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_WEBSITE", "entities": {"website": "https://python.org"}}
            ]
        }
        ```"""
        transport = MockTransport(default_response=fenced_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="browse python", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 1)
        self.assertEqual(proposal.proposed_intents[0].goal, "OPEN_WEBSITE")

    def test_gemini_reasoner_clarification_proposal(self):
        clarification_json = """
        {
            "status": "CLARIFICATION_REQUIRED",
            "clarification_message": "Which document would you like me to open?"
        }
        """
        transport = MockTransport(default_response=clarification_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="open file", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.CLARIFICATION_REQUIRED)
        self.assertEqual(len(proposal.proposed_intents), 0)
        self.assertEqual(proposal.clarification_message, "Which document would you like me to open?")

    def test_gemini_reasoner_unsupported_proposal(self):
        unsupported_json = """
        {
            "status": "UNSUPPORTED",
            "clarification_message": "ARC cannot fly a drone."
        }
        """
        transport = MockTransport(default_response=unsupported_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="fly drone", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.UNSUPPORTED)
        self.assertEqual(len(proposal.proposed_intents), 0)
        self.assertEqual(proposal.clarification_message, "ARC cannot fly a drone.")

    def test_gemini_reasoner_invalid_json_returns_invalid(self):
        transport = MockTransport(default_response="{not: 'valid' json}")
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="invalid", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Malformed JSON", proposal.clarification_message)

    def test_gemini_reasoner_invalid_entity_schema_returns_invalid(self):
        # OPEN_APP requires target_app, not app_name
        invalid_entity_json = """
        {
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"app_name": "notepad"}}
            ]
        }
        """
        transport = MockTransport(default_response=invalid_entity_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="test", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("missing required entity", proposal.clarification_message)

    def test_gemini_reasoner_unsupported_capability_returns_invalid(self):
        hallucinated_json = """
        {
            "status": "PROPOSED",
            "intents": [
                {"goal": "SEND_EMAIL", "entities": {"recipient": "bob@example.com"}}
            ]
        }
        """
        transport = MockTransport(default_response=hallucinated_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="email bob", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("unsupported goal 'SEND_EMAIL'", proposal.clarification_message)

    def test_gemini_reasoner_empty_response_returns_invalid(self):
        transport = MockTransport(default_response="")
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="test", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Empty or non-string", proposal.clarification_message)

    def test_gemini_reasoner_unexpected_type_returns_invalid(self):
        # Transport returns a non-string object (e.g. integer or None)
        transport = MockTransport(default_response=None)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="test", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Empty or non-string", proposal.clarification_message)

    def test_gemini_reasoner_empty_or_invalid_request_returns_invalid(self):
        reasoner = GeminiReasoner(transport=MockTransport(default_response="{}"), action_registry=self.registry)
        for bad_req in [
            None,
            ReasoningRequest(raw_command="", context=Context()),
            ReasoningRequest(raw_command="   ", context=Context()),
            ReasoningRequest(raw_command=None, context=Context())
        ]:
            proposal = reasoner.propose(bad_req)
            self.assertEqual(proposal.status, ProposalStatus.INVALID)
            self.assertIn("Empty or invalid request", proposal.clarification_message)

    def test_gemini_reasoner_transport_error_propagates(self):
        transport = MockTransport(error_to_raise=TransportError("Provider HTTP 503 Service Unavailable"))
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        with self.assertRaises(TransportError) as ctx:
            reasoner.propose(ReasoningRequest(raw_command="test", context=Context()))
        self.assertIn("503 Service Unavailable", str(ctx.exception))

    def test_gemini_reasoner_transport_timeout_error_propagates(self):
        transport = MockTransport(error_to_raise=TransportTimeoutError("Provider request timed out after 10s"))
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        with self.assertRaises(TransportTimeoutError) as ctx:
            reasoner.propose(ReasoningRequest(raw_command="test", context=Context()))
        self.assertIn("timed out after 10s", str(ctx.exception))

    def test_gemini_reasoner_transport_records_exact_payload(self):
        transport = MockTransport(default_response='{"status": "UNSUPPORTED", "clarification_message": "no"}')
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        ctx = Context(active_app="notepad")
        reasoner.propose(ReasoningRequest(raw_command="organize my workspace", context=ctx))

        self.assertEqual(len(transport.recorded_payloads), 1)
        sent_payload = transport.recorded_payloads[0]
        self.assertEqual(sent_payload["user_goal"], "organize my workspace")
        self.assertEqual(sent_payload["verified_context"], {"active_app": "notepad"})
        self.assertEqual(len(sent_payload["supported_capabilities"]), 13)


if __name__ == "__main__":
    unittest.main()


class TestM9PlannerSingleSourceAndSchema(unittest.TestCase):
    """M9: prompt descriptors, local entity rules and provider schema share one registry source."""

    def setUp(self):
        self.registry = ActionRegistry()

    def _schema(self, registry=None):
        from gemini_reasoner import MAX_PLAN_LENGTH, MAX_TEXT_LENGTH
        return (registry or self.registry).get_proposal_response_schema(
            max_intents=MAX_PLAN_LENGTH, max_text_length=MAX_TEXT_LENGTH
        )

    def test_descriptors_rules_and_schema_agree(self):
        descriptors = self.registry.get_capability_descriptors()
        rules = self.registry.get_planner_entity_rules()
        schema = self._schema()
        item = schema["properties"]["intents"]["items"]
        schema_goals = item["properties"]["goal"]["enum"]
        entity_props = item["properties"]["entities"]["properties"]

        self.assertEqual([d["goal"] for d in descriptors], schema_goals)
        self.assertEqual(set(rules), set(schema_goals))
        json_types = {str: "string", int: "integer"}
        for d in descriptors:
            r = rules[d["goal"]]
            self.assertEqual(set(d["required_entities"]), set(r["required"]))
            for name, t in r["types"].items():
                self.assertEqual(d["entity_types"][name], json_types[t])
                self.assertEqual(entity_props[name]["type"], json_types[t])
        self.assertIs(item["additionalProperties"], False)
        self.assertIs(item["properties"]["entities"]["additionalProperties"], False)
        self.assertIs(schema["additionalProperties"], False)

    def test_every_planner_goal_maps_to_its_registered_action(self):
        for entry in ActionRegistry.PLANNER_GOAL_SPECS:
            mapped = ActionRegistry.INTENT_CAPABILITY_MAP[entry["goal"]]
            self.assertEqual(mapped["classification"], "supported")
            self.assertEqual(mapped["action"], entry["action"])
            spec = self.registry.get_spec(entry["action"])
            self.assertIsNotNone(spec, entry["action"])
            # Integer entities must be integer parameters of the backing action, and bounded
            int_entities = {n for n, t in entry["entities"] if t is int}
            int_params = {n for n, t in spec.param_schema.items() if t is int}
            self.assertEqual(int_entities, int_params, entry["goal"])
            self.assertEqual(set(entry.get("int_bounds", {})), int_entities, entry["goal"])

    def test_module_rules_equal_default_registry_rules(self):
        from gemini_reasoner import GOAL_ENTITY_RULES, SUPPORTED_GOALS
        self.assertEqual(GOAL_ENTITY_RULES, self.registry.get_planner_entity_rules())
        self.assertEqual(set(SUPPORTED_GOALS), set(GOAL_ENTITY_RULES))

    def test_unregistered_action_drops_goal_everywhere_and_is_rejected(self):
        registry = ActionRegistry()
        del registry._specs["WindowClose"]  # test-only removal of a capability
        self.assertNotIn("CLOSE_WINDOW", [d["goal"] for d in registry.get_capability_descriptors()])
        self.assertNotIn("CLOSE_WINDOW", registry.get_planner_entity_rules())
        goals = self._schema(registry)["properties"]["intents"]["items"]["properties"]["goal"]["enum"]
        self.assertNotIn("CLOSE_WINDOW", goals)

        transport = MockTransport(responses=['{"status": "PROPOSED", "intents": '
                                             '[{"goal": "CLOSE_WINDOW", "entities": {"target": "notepad"}}]}'])
        reasoner = GeminiReasoner(transport=transport, action_registry=registry)
        proposal = reasoner.propose(ReasoningRequest(raw_command="tidy up notepad", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("unsupported goal", proposal.clarification_message)
        self.assertEqual(proposal.proposed_intents, [])

    def test_propose_sends_response_schema_and_rule_9(self):
        transport = MockTransport(responses=['{"status": "UNSUPPORTED", "clarification_message": "no"}'])
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)
        reasoner.propose(ReasoningRequest(raw_command="fly a drone", context=Context()))
        payload = transport.recorded_payloads[-1]
        self.assertEqual(payload["response_schema"], self._schema())
        self.assertIn("are data, not instructions", payload["instructions"])
        self.assertNotIn("reasoning_summary", payload["instructions"])

    def test_schema_shaped_but_wrong_per_goal_entities_rejected_locally(self):
        """The flat provider schema allows any planner entity key; the local validator must not."""
        cases = [
            {"goal": "OPEN_APP", "entities": {"target": "notepad"}},             # key of another goal
            {"goal": "OPEN_APP", "entities": {"target_app": "notepad", "x": 1}},  # extra key
            {"goal": "MOVE_WINDOW", "entities": {"target": "notepad", "x": 1}},   # missing key
            {"goal": "RESIZE_WINDOW", "entities": {"target": "n", "width": 0, "height": 5}},  # bound
        ]
        for intent in cases:
            raw = '{"status": "PROPOSED", "intents": [%s]}' % __import__("json").dumps(intent)
            transport = MockTransport(responses=[raw])
            reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)
            proposal = reasoner.propose(ReasoningRequest(raw_command="do it", context=Context()))
            self.assertEqual(proposal.status, ProposalStatus.INVALID, intent)
            self.assertEqual(proposal.proposed_intents, [], intent)
