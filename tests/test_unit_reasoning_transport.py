"""
Unit tests for ARC Reasoning Transport & MockTransport - Milestone 2B.2
Verifies transport abstraction, deterministic queueing, error propagation, and snapshot immutability.
"""

import unittest
from reasoning_transport import (
    ReasoningTransport,
    MockTransport,
    TransportError,
    TransportTimeoutError
)


class TestUnitReasoningTransport(unittest.TestCase):
    """Test suite for reasoning transport components and mock transport harness"""

    def test_abstract_transport_cannot_be_instantiated(self):
        with self.assertRaises(TypeError):
            ReasoningTransport()  # pylint: disable=abstract-class-instantiated

    def test_transport_timeout_error_is_subclass_of_transport_error(self):
        self.assertTrue(issubclass(TransportTimeoutError, TransportError))
        self.assertTrue(issubclass(TransportTimeoutError, Exception))

    def test_mock_transport_default_response(self):
        transport = MockTransport(default_response='{"status": "PROPOSED"}')
        resp = transport.send({"goal": "test"})
        self.assertEqual(resp, '{"status": "PROPOSED"}')

    def test_mock_transport_queued_responses_order(self):
        transport = MockTransport(
            default_response='{"status": "DEFAULT"}',
            responses=['{"status": "FIRST"}', '{"status": "SECOND"}']
        )
        self.assertEqual(transport.send({"step": 1}), '{"status": "FIRST"}')
        self.assertEqual(transport.send({"step": 2}), '{"status": "SECOND"}')
        self.assertEqual(transport.send({"step": 3}), '{"status": "DEFAULT"}')

    def test_mock_transport_records_payload(self):
        transport = MockTransport(default_response="ok")
        payload1 = {"command": "open notepad"}
        payload2 = {"command": "open calc"}

        transport.send(payload1)
        transport.send(payload2)

        self.assertEqual(len(transport.recorded_payloads), 2)
        self.assertEqual(transport.recorded_payloads[0], {"command": "open notepad"})
        self.assertEqual(transport.recorded_payloads[1], {"command": "open calc"})

    def test_mock_transport_payload_is_deepcopy_snapshot(self):
        """Verify the recorded payload is an independent snapshot immune to post-call mutation"""
        transport = MockTransport(default_response="ok")
        payload = {
            "user_goal": "organize workspace",
            "verified_context": {"active_app": "notepad"},
            "nested_list": ["a", "b"]
        }

        transport.send(payload)

        # Mutate the original dictionary after sending
        payload["user_goal"] = "MUTATED"
        payload["verified_context"]["active_app"] = "MUTATED"
        payload["nested_list"].append("MUTATED")

        # The recorded snapshot must retain original values
        recorded = transport.recorded_payloads[0]
        self.assertEqual(recorded["user_goal"], "organize workspace")
        self.assertEqual(recorded["verified_context"]["active_app"], "notepad")
        self.assertEqual(recorded["nested_list"], ["a", "b"])

    def test_mock_transport_raises_transport_error(self):
        transport = MockTransport(error_to_raise=TransportError("Connection failed"))
        with self.assertRaises(TransportError) as ctx:
            transport.send({"goal": "test"})
        self.assertIn("Connection failed", str(ctx.exception))

    def test_mock_transport_raises_transport_timeout_error(self):
        transport = MockTransport(error_to_raise=TransportTimeoutError("Provider timeout after 10s"))
        with self.assertRaises(TransportTimeoutError) as ctx:
            transport.send({"goal": "test"})
        self.assertIn("Provider timeout after 10s", str(ctx.exception))

    def test_mock_transport_reset(self):
        transport = MockTransport(
            default_response="def",
            responses=["resp1"],
            error_to_raise=TransportError("err")
        )
        transport.recorded_payloads.append({"dummy": 1})

        transport.reset()
        self.assertEqual(len(transport.recorded_payloads), 0)
        self.assertEqual(len(transport.responses), 0)
        self.assertIsNone(transport.error_to_raise)
        self.assertEqual(transport.send({"dummy": 2}), "def")


if __name__ == "__main__":
    unittest.main()
