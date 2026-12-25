"""
ARC Milestone 2B.5 - Gate 3 GeminiReasoner Integration Unit Test Suite
100% Offline, Deterministic, Zero-Network Tests.
Covers:
1. Mode Selection (default mock, injected mock, explicit live mode, precedence)
2. Failure Handling (missing credentials, timeout, rate limit, transport error propagation)
3. Prompt & Authority Boundaries (non-autonomous, no execution authority, no fabricated targets)
4. Context Minimization (direct command minimization, relevance filtering, privacy/secrets safety)
5. Validation Pipeline (single authoritative validation path, schema enforcement, plan length limit)
6. Safety (zero OS actions, zero file modifications, zero subprocesses)
"""

import json
import os
import subprocess
import unittest
from unittest.mock import patch, MagicMock

from models import Context, ProposalStatus, ReasoningRequest, Intent
from action_registry import ActionRegistry
from reasoning_transport import (
    MockTransport,
    GeminiHttpTransport,
    TransportError,
    TransportTimeoutError,
    TransportAuthError,
    TransportRateLimitError,
)
from gemini_reasoner import (
    GeminiReasoner,
    build_reasoning_prompt,
    extract_verified_context,
)


class TestGeminiReasonerGate3Integration(unittest.TestCase):
    """Gate 3 tests for GeminiReasoner mode selection, context minimization, and validation."""

    def setUp(self):
        self.registry = ActionRegistry()
        self.sample_context = Context(
            active_app="notepad",
            last_opened_app="notepad",
            last_opened_browser="chrome",
            last_referenced_file="C:\\docs\\notes.txt",
            last_referenced_website="https://example.com"
        )

    # =========================================================================
    # 1. Mode Selection Tests
    # =========================================================================

    def test_01_default_mode_uses_mock_transport(self):
        """Calling GeminiReasoner() with no arguments safely defaults to MockTransport."""
        reasoner = GeminiReasoner(action_registry=self.registry)
        self.assertIsInstance(reasoner.transport, MockTransport)
        self.assertNotIsInstance(reasoner.transport, GeminiHttpTransport)

    def test_02_explicit_mock_injection(self):
        """Explicitly passing MockTransport uses the injected mock."""
        mock_transport = MockTransport(default_response='{"status": "UNSUPPORTED"}')
        reasoner = GeminiReasoner(transport=mock_transport, action_registry=self.registry)
        self.assertIs(reasoner.transport, mock_transport)

    def test_03_explicit_live_mode_creates_gemini_http_transport(self):
        """Passing live=True instantiates GeminiHttpTransport."""
        reasoner = GeminiReasoner(live=True, action_registry=self.registry, api_key="test-key-123")
        self.assertIsInstance(reasoner.transport, GeminiHttpTransport)

    def test_04_injected_transport_takes_precedence_over_live_flag(self):
        """An explicit transport injection takes precedence even if live=True."""
        mock_transport = MockTransport(default_response='{"status": "UNSUPPORTED"}')
        reasoner = GeminiReasoner(transport=mock_transport, live=True, action_registry=self.registry)
        self.assertIs(reasoner.transport, mock_transport)
        self.assertNotIsInstance(reasoner.transport, GeminiHttpTransport)

    # =========================================================================
    # 2. Failure Handling & Non-Fabrication Tests
    # =========================================================================

    def test_05_live_mode_without_credentials_fails_explicitly(self):
        """In live mode without GEMINI_API_KEY, propose() raises TransportAuthError; no silent fallback."""
        with patch.dict(os.environ, {}, clear=True):
            reasoner = GeminiReasoner(live=True, action_registry=self.registry)
            with self.assertRaises(TransportAuthError) as ctx:
                reasoner.propose(ReasoningRequest(raw_command="prepare dev workspace", context=Context()))
            self.assertIn("missing or empty", str(ctx.exception))

    def test_06_transport_timeout_propagates_without_fabrication(self):
        """TransportTimeoutError propagates cleanly out of propose() without swallowing."""
        mock_transport = MockTransport(error_to_raise=TransportTimeoutError("Provider read timeout"))
        reasoner = GeminiReasoner(transport=mock_transport, action_registry=self.registry)

        with self.assertRaises(TransportTimeoutError) as ctx:
            reasoner.propose(ReasoningRequest(raw_command="open dev workspace", context=Context()))
        self.assertIn("Provider read timeout", str(ctx.exception))

    def test_07_transport_rate_limit_propagates(self):
        """TransportRateLimitError (HTTP 429) propagates without becoming a fake success."""
        mock_transport = MockTransport(error_to_raise=TransportRateLimitError("Quota exceeded (HTTP 429)"))
        reasoner = GeminiReasoner(transport=mock_transport, action_registry=self.registry)

        with self.assertRaises(TransportRateLimitError) as ctx:
            reasoner.propose(ReasoningRequest(raw_command="setup project", context=Context()))
        self.assertIn("429", str(ctx.exception))

    def test_08_generic_transport_error_propagates(self):
        """Generic TransportError propagates out of propose()."""
        mock_transport = MockTransport(error_to_raise=TransportError("Provider HTTP 500 Internal Error"))
        reasoner = GeminiReasoner(transport=mock_transport, action_registry=self.registry)

        with self.assertRaises(TransportError) as ctx:
            reasoner.propose(ReasoningRequest(raw_command="setup project", context=Context()))
        self.assertIn("HTTP 500", str(ctx.exception))

    def test_09_no_silent_fallback_to_mock_on_live_failure(self):
        """A live transport failure never switches to canned mock strings or fabricated success."""
        mock_live_transport = MagicMock(spec=GeminiHttpTransport)
        mock_live_transport.send.side_effect = TransportError("Network connection reset")

        reasoner = GeminiReasoner(transport=mock_live_transport, action_registry=self.registry)
        with self.assertRaises(TransportError):
            reasoner.propose(ReasoningRequest(raw_command="prepare dev environment", context=Context()))

    # =========================================================================
    # 3. Prompt Hardening & Authority Boundaries Tests
    # =========================================================================

    def test_10_prompt_contains_explicit_authority_boundaries(self):
        """Prompt explicitly establishes Gemini is not an autonomous agent and cannot execute code."""
        req = ReasoningRequest(raw_command="prepare dev workspace", context=Context())
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        instructions = payload["instructions"]
        self.assertIn("NOT an autonomous agent", instructions)
        self.assertIn("execution authority", instructions)
        self.assertIn("cannot execute actions or shell commands", instructions)

    def test_11_prompt_prohibits_unsupported_goals_and_fabricated_targets(self):
        """Prompt instructs model not to invent actions, fabricate targets, or output shell code."""
        req = ReasoningRequest(raw_command="prepare dev workspace", context=Context())
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        instructions = payload["instructions"]
        self.assertIn("Never invent actions", instructions)
        self.assertIn("fabricate file paths", instructions)
        self.assertIn("Never output executable shell code", instructions)

    # =========================================================================
    # 4. Context Minimization & Privacy Boundary Tests
    # =========================================================================

    def test_12_context_minimized_for_direct_commands(self):
        """Direct, self-contained commands transmit empty verified_context (strict minimization)."""
        ctx = self.sample_context

        # "open Chrome" -> self-contained -> empty context
        req_chrome = ReasoningRequest(raw_command="open Chrome", context=ctx)
        payload_chrome = build_reasoning_prompt(req_chrome, self.registry.get_capability_descriptors())
        self.assertEqual(payload_chrome["verified_context"], {})

        # "open VS Code" -> self-contained -> empty context
        req_vscode = ReasoningRequest(raw_command="open VS Code", context=ctx)
        payload_vscode = build_reasoning_prompt(req_vscode, self.registry.get_capability_descriptors())
        self.assertEqual(payload_vscode["verified_context"], {})

    def test_13_context_included_when_relevant_file_reference(self):
        """Commands referencing a file transmit only the name of the verified file, excluding browser/website."""
        ctx = self.sample_context
        req = ReasoningRequest(raw_command="open the file I mentioned earlier", context=ctx)
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        v_ctx = payload["verified_context"]
        self.assertEqual(v_ctx, {"last_referenced_file": "notes.txt"})
        self.assertNotIn("last_referenced_website", v_ctx)
        self.assertNotIn("last_opened_browser", v_ctx)

    def test_13b_folders_pages_and_tokens_are_never_sent(self):
        ctx = Context(active_app="notepad", last_opened_app="chrome", last_opened_browser="chrome",
                      last_referenced_file="C:\\Users\\jane doe\\Divorce\\salary 2026.xlsx",
                      last_referenced_website="https://jane:pw@example.com/reset/T0KEN?token=SECRET#x")
        file, site = {"last_referenced_file": "salary 2026.xlsx"}, {"last_referenced_website": "https://example.com"}
        apps = {"active_app": "notepad", "last_opened_app": "chrome"}
        browser = {"last_opened_browser": "chrome"}
        for command, expected in (("close it", {**apps, **browser}), ("minimize that", {**apps, **browser}),
                                  ("do that again", {**file, **site, **apps, **browser}),
                                  ("open the file again", file), ("open that site again", site),
                                  ("prepare my setup", {}), ("organize the workspace", {})):
            with self.subTest(command=command):
                self.assertEqual(extract_verified_context(ctx, command), expected)
        for address, sent in (("example.com/reset/T0KEN", "example.com"), ("example.com?t=1", "example.com"),
                              ("https://a:b@c@h.com:81/x", "https://h.com:81"), ("a:b@h.com", "h.com")):
            with self.subTest(address=address):
                self.assertEqual(extract_verified_context(Context(last_referenced_website=address), "open that site"),
                                 {"last_referenced_website": sent})

    def test_13c_the_full_target_is_put_back_on_this_computer(self):
        path, address = "C:\\docs\\notes.txt", "https://example.com/a?b=1"
        ctx = Context(last_referenced_file=path, last_referenced_website=address)
        for command, goal, key, answer, expected in (
            ("open the file again", "OPEN_FILE", "path_ref", "notes.txt", path),
            ("open that site again", "OPEN_WEBSITE", "website", "https://example.com", address),
            ("open the file again", "OPEN_FILE", "path_ref", "other.txt", "other.txt"),
            ("open that notes.txt again", "OPEN_FILE", "path_ref", "notes.txt", "notes.txt"),  # the user's own words
        ):
            with self.subTest(command=command, answer=answer):
                transport = MockTransport(default_response=json.dumps(
                    {"status": "PROPOSED", "intents": [{"goal": goal, "entities": {key: answer}}]}))
                proposal = GeminiReasoner(transport=transport).propose(ReasoningRequest(command, ctx))
                self.assertEqual(proposal.proposed_intents[0].entities[key], expected)

    def test_14_context_included_when_relevant_website_reference(self):
        """Commands referencing a website transmit only the verified URL, excluding files/browsers."""
        ctx = self.sample_context
        req = ReasoningRequest(raw_command="open that website again", context=ctx)
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        v_ctx = payload["verified_context"]
        self.assertEqual(v_ctx, {"last_referenced_website": "https://example.com"})
        self.assertNotIn("last_referenced_file", v_ctx)
        self.assertNotIn("last_opened_browser", v_ctx)

    def test_15_context_included_when_relevant_browser_reference(self):
        """Commands referencing the browser transmit only verified browser context."""
        ctx = self.sample_context
        req = ReasoningRequest(raw_command="close the browser", context=ctx)
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        v_ctx = payload["verified_context"]
        self.assertIn("last_opened_browser", v_ctx)
        self.assertEqual(v_ctx["last_opened_browser"], "chrome")
        self.assertNotIn("last_referenced_file", v_ctx)
        self.assertNotIn("last_referenced_website", v_ctx)

    def test_16_context_excludes_secrets_env_vars_and_file_contents(self):
        """Verifies no file contents, environment variables, or recent command history ever enter the payload."""
        ctx = Context(
            active_app="notepad",
            last_referenced_file="C:\\secret\\passwords.env"
        )
        ctx.recent_commands = ["git commit -m 'secret'", "set API_KEY=123"]

        req = ReasoningRequest(raw_command="open the file", context=ctx)
        payload = build_reasoning_prompt(req, self.registry.get_capability_descriptors())

        payload_json = json.dumps(payload)
        self.assertNotIn("recent_commands", payload_json)
        self.assertNotIn("passwords.env contents", payload_json)
        self.assertNotIn("API_KEY", payload_json)

    # =========================================================================
    # 5. Validation Pipeline Invariants (Single Authoritative Path)
    # =========================================================================

    def test_17_valid_proposal_passes_validation(self):
        """A valid model proposal is parsed into a structured ReasoningProposal."""
        valid_response = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                {"goal": "OPEN_WEBSITE", "entities": {"website": "https://python.org"}}
            ]
        })
        transport = MockTransport(default_response=valid_response)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="setup workspace", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(len(proposal.proposed_intents), 2)
        self.assertEqual(proposal.proposed_intents[0].goal, "OPEN_APP")
        self.assertEqual(proposal.proposed_intents[0].entities["target_app"], "notepad")

    def test_18_malformed_json_returns_invalid(self):
        """Malformed JSON string returns ProposalStatus.INVALID without crashing."""
        transport = MockTransport(default_response="Not JSON at all! { [")
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="test", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Malformed JSON", proposal.clarification_message)

    def test_19_unexpected_root_keys_rejected(self):
        """Model response with unapproved root keys returns ProposalStatus.INVALID."""
        bad_json = json.dumps({
            "status": "PROPOSED",
            "execute_immediately": True,  # Unapproved root key
            "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]
        })
        transport = MockTransport(default_response=bad_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="test", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("Unexpected root key", proposal.clarification_message)

    def test_20_unknown_goal_rejected(self):
        """Hallucinated or unsupported capability returns ProposalStatus.INVALID."""
        bad_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "EXECUTE_SHELL", "entities": {"command": "dir"}}]
        })
        transport = MockTransport(default_response=bad_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="run shell", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("unsupported goal", proposal.clarification_message)

    def test_21_missing_required_entity_rejected(self):
        """Intent missing a mandatory entity returns ProposalStatus.INVALID."""
        bad_json = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "OPEN_APP", "entities": {"wrong_key": "notepad"}}]
        })
        transport = MockTransport(default_response=bad_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="open notepad", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("missing required entity", proposal.clarification_message)

    def test_22_oversized_plan_rejected(self):
        """Plan with > 5 sequential intents is rejected."""
        intents = [{"goal": "OPEN_APP", "entities": {"target_app": f"app_{i}"}} for i in range(6)]
        bad_json = json.dumps({
            "status": "PROPOSED",
            "intents": intents
        })
        transport = MockTransport(default_response=bad_json)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        proposal = reasoner.propose(ReasoningRequest(raw_command="open many apps", context=Context()))
        self.assertEqual(proposal.status, ProposalStatus.INVALID)
        self.assertIn("exceeds maximum limit of 5", proposal.clarification_message)

    # =========================================================================
    # 6. Safety & Non-Execution Invariants
    # =========================================================================

    def test_23_reasoning_produces_zero_os_actions(self):
        """Proposing an action plan never launches processes or executes OS actions."""
        valid_response = json.dumps({
            "status": "PROPOSED",
            "intents": [
                {"goal": "OPEN_APP", "entities": {"target_app": "calc"}},
                {"goal": "CLOSE_APP", "entities": {"target_app": "calc"}}
            ]
        })
        transport = MockTransport(default_response=valid_response)
        reasoner = GeminiReasoner(transport=transport, action_registry=self.registry)

        with patch("subprocess.run") as mock_subproc, \
             patch("subprocess.Popen") as mock_popen, \
             patch("os.system") as mock_sys:
            proposal = reasoner.propose(ReasoningRequest(raw_command="toggle calc", context=Context()))
            self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
            mock_subproc.assert_not_called()
            mock_popen.assert_not_called()
            mock_sys.assert_not_called()


if __name__ == "__main__":
    unittest.main()
