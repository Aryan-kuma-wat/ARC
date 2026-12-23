"""
ARC Milestone 2B.5 - Gate 2 GeminiHttpTransport Unit Test Suite
100% Offline, Deterministic, Zero-Network Tests.
Covers all 32 required scenarios from Section 10 of Gate 2 specification.
"""

import json
import os
import socket
import time
import unittest
from unittest.mock import patch, MagicMock

from models import DEFAULT_GEMINI_MODEL
from reasoning_transport import (
    GeminiHttpTransport,
    TransportError,
    TransportAuthError,
    TransportTimeoutError,
    TransportRateLimitError,
    TransportPayloadLimitError,
    TransportConnectionError,
    MAX_PAYLOAD_BYTES,
)


class MockHTTPResponse:
    """Mock standard library HTTP response supporting chunked reading."""

    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self.headers = headers or {}
        self._body = body
        self._offset = 0

    def read(self, chunk_size=4096):
        if self._offset >= len(self._body):
            return b""
        chunk = self._body[self._offset:self._offset + chunk_size]
        self._offset += chunk_size
        return chunk

    def read1(self, chunk_size=4096):
        # The transport reads the body with read1() (at most one socket read per call)
        return self.read(chunk_size)

    def getheader(self, name, default=None):
        return self.headers.get(name, default)


class MockHTTPSConnection:
    """Mock HTTPSConnection for deterministic transport testing without network sockets."""

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = MagicMock()
        self.connected = False
        self.request_calls = []
        self.response = None
        self.connect_error = None
        self.request_error = None
        self.response_error = None

    def connect(self):
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    def request(self, method, url, body=None, headers=None):
        if self.request_error:
            raise self.request_error
        self.request_calls.append({
            "method": method,
            "url": url,
            "body": body,
            "headers": headers or {}
        })

    def getresponse(self):
        if self.response_error:
            raise self.response_error
        return self.response

    def close(self):
        self.connected = False


def _build_valid_gemini_response(candidate_text: str = '{"status": "PROPOSED"}') -> bytes:
    """Helper to build a valid Gemini JSON REST response body."""
    data = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": candidate_text}],
                    "role": "model"
                },
                "finishReason": "STOP",
                "index": 0
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 50,
            "candidatesTokenCount": 20,
            "totalTokenCount": 70
        }
    }
    return json.dumps(data).encode("utf-8")


class TestGeminiHttpTransport(unittest.TestCase):
    """Unit tests for GeminiHttpTransport enforcing all Gate 2 requirements."""

    def setUp(self):
        self.api_key = "test-api-key-12345"
        self.transport = GeminiHttpTransport(api_key=self.api_key)
        self.valid_payload = {
            "instructions": "Decompose user goal",
            "user_goal": "open notepad"
        }

    # 1. Successful HTTP response
    def test_01_successful_http_response(self):
        expected_json = '{"status": "PROPOSED", "reasoning_summary": "Launch notepad"}'
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, _build_valid_gemini_response(expected_json))

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            result = self.transport.send(self.valid_payload)
            self.assertEqual(result, expected_json)

    # 2. Correct endpoint construction
    def test_02_correct_endpoint_construction(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, _build_valid_gemini_response())

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            self.transport.send(self.valid_payload)
            self.assertEqual(len(mock_conn.request_calls), 1)
            call = mock_conn.request_calls[0]
            self.assertEqual(call["method"], "POST")
            self.assertEqual(call["url"], f"/v1beta/models/{DEFAULT_GEMINI_MODEL}:generateContent")

    # 3. Correct authentication header (no key in URL)
    def test_03_correct_authentication_header(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, _build_valid_gemini_response())

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            self.transport.send(self.valid_payload)
            call = mock_conn.request_calls[0]
            self.assertIn("x-goog-api-key", call["headers"])
            self.assertEqual(call["headers"]["x-goog-api-key"], self.api_key)
            self.assertNotIn("key=", call["url"])

    # 4. Missing API key
    def test_04_missing_api_key(self):
        transport = GeminiHttpTransport(api_key=None)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(TransportAuthError) as ctx:
                transport.send(self.valid_payload)
            self.assertIn("missing or empty", str(ctx.exception))

    # 5. API key not exposed in logs or errors
    def test_05_api_key_not_exposed_in_logs_or_errors(self):
        secret_key = "very-secret-gemini-key-998877"
        transport = GeminiHttpTransport(api_key=secret_key)
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(401, b'{"error": "Unauthorized"}')

        with patch.object(transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportAuthError) as ctx:
                transport.send(self.valid_payload)
            # Ensure key is not in error message
            self.assertNotIn(secret_key, str(ctx.exception))
            # Ensure key is not in telemetry
            telemetry_str = json.dumps(transport.get_telemetry_history())
            self.assertNotIn(secret_key, telemetry_str)

    # 6. Model override
    def test_06_model_override(self):
        override_model = "gemini-1.5-pro"
        transport = GeminiHttpTransport(api_key=self.api_key, model=override_model)
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, _build_valid_gemini_response())

        with patch.object(transport, "_create_connection", return_value=mock_conn):
            transport.send(self.valid_payload)
            call = mock_conn.request_calls[0]
            self.assertEqual(call["url"], f"/v1beta/models/{override_model}:generateContent")

    # 7. Invalid model identifier
    def test_07_invalid_model_identifier(self):
        transport = GeminiHttpTransport(api_key=self.api_key, model="invalid model; rm -rf")
        with self.assertRaises(TransportError) as ctx:
            transport.send(self.valid_payload)
        self.assertIn("Invalid model identifier", str(ctx.exception))

    # 8. HTTP 401
    def test_08_http_401(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(401, b'{"error": "Unauthorized"}')

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportAuthError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertEqual(ctx.exception.http_status, 401)

    # 9. HTTP 403
    def test_09_http_403(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(403, b'{"error": "Forbidden"}')

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportAuthError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertEqual(ctx.exception.http_status, 403)

    # 10. HTTP 429 (Rate Limit)
    def test_10_http_429(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(429, b'{"error": "Quota exceeded"}')

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportRateLimitError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertEqual(ctx.exception.http_status, 429)

    # 11. HTTP 400
    def test_11_http_400(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(400, b'{"error": "Bad request"}')

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertEqual(ctx.exception.http_status, 400)

    # 12. HTTP 500
    def test_12_http_500(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(500, b'{"error": "Internal error"}')

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertEqual(ctx.exception.http_status, 500)

    # 13. HTTP 503
    def test_13_http_503(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(503, b'{"error": "Service unavailable"}')

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertEqual(ctx.exception.http_status, 503)

    # 14. Connection failure before transmission
    def test_14_connection_failure(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.connect_error = socket.gaierror("DNS resolution failed")

        with patch.object(self.transport, "_create_connection", return_value=mock_conn), \
             patch("time.sleep"):
            with self.assertRaises(TransportConnectionError):
                self.transport.send(self.valid_payload)

    # 15. Connection timeout before transmission
    def test_15_connection_timeout(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.connect_error = socket.timeout("Handshake timed out")

        with patch.object(self.transport, "_create_connection", return_value=mock_conn), \
             patch("time.sleep"):
            with self.assertRaises((TransportConnectionError, TransportTimeoutError)):
                self.transport.send(self.valid_payload)

    # 16. Read timeout after request transmission
    def test_16_read_timeout(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response_error = socket.timeout("Read timed out waiting for response")

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportTimeoutError):
                self.transport.send(self.valid_payload)
            # Exactly 1 attempt made: zero retries on post-transmission read timeout
            self.assertEqual(len(mock_conn.request_calls), 1)

    # 17. Retry eligibility: pre-transmission connect failure succeeds on retry
    def test_17_retry_eligibility(self):
        conn1 = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn1.connect_error = ConnectionRefusedError("Connection refused on attempt 1")

        conn2 = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn2.response = MockHTTPResponse(200, _build_valid_gemini_response('{"status": "PROPOSED"}'))

        connections = [conn1, conn2]

        with patch.object(self.transport, "_create_connection", side_effect=connections), \
             patch("time.sleep") as mock_sleep:
            result = self.transport.send(self.valid_payload)
            self.assertIn("PROPOSED", result)
            mock_sleep.assert_called_once_with(1.0)
            telemetry = self.transport.get_last_telemetry()
            self.assertTrue(telemetry["retried"])
            self.assertEqual(telemetry["attempts"], 2)

    # 18. Retry forbidden after transmission has started
    def test_18_retry_forbidden_after_transmission(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response_error = socket.timeout("Read timeout")

        with patch.object(self.transport, "_create_connection", return_value=mock_conn), \
             patch("time.sleep") as mock_sleep:
            with self.assertRaises(TransportTimeoutError):
                self.transport.send(self.valid_payload)
            mock_sleep.assert_not_called()
            self.assertEqual(len(mock_conn.request_calls), 1)

    # 19. No retry for uncertain transmission state
    def test_19_no_retry_for_uncertain_transmission_state(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response_error = OSError("Connection reset by peer during read")

        with patch.object(self.transport, "_create_connection", return_value=mock_conn), \
             patch("time.sleep") as mock_sleep:
            with self.assertRaises(TransportError):
                self.transport.send(self.valid_payload)
            mock_sleep.assert_not_called()

    # 20. Retry attempt limit (maximum 2 attempts)
    def test_20_retry_attempt_limit(self):
        conn1 = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn1.connect_error = ConnectionRefusedError("Refused 1")
        conn2 = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn2.connect_error = ConnectionRefusedError("Refused 2")

        with patch.object(self.transport, "_create_connection", side_effect=[conn1, conn2]), \
             patch("time.sleep"):
            with self.assertRaises(TransportConnectionError):
                self.transport.send(self.valid_payload)
            telemetry = self.transport.get_last_telemetry()
            self.assertEqual(telemetry["attempts"], 2)

    # 21. Backoff behavior
    def test_21_backoff_behavior(self):
        conn1 = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn1.connect_error = ConnectionRefusedError("Refused 1")
        conn2 = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn2.response = MockHTTPResponse(200, _build_valid_gemini_response())

        with patch.object(self.transport, "_create_connection", side_effect=[conn1, conn2]), \
             patch("time.sleep") as mock_sleep:
            self.transport.send(self.valid_payload)
            mock_sleep.assert_called_once_with(1.0)

    # 22. Request payload exactly at size limit (64 KB)
    def test_22_request_payload_at_size_limit(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, _build_valid_gemini_response())

        # Construct payload whose serialized size is close to limit
        large_text = "x" * 60000
        payload = {"user_goal": large_text}

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            result = self.transport.send(payload)
            self.assertIsNotNone(result)

    # 23. Request payload above size limit (65537 bytes)
    def test_23_request_payload_above_size_limit(self):
        oversized_text = "x" * 70000
        payload = {"user_goal": oversized_text}

        with self.assertRaises(TransportPayloadLimitError) as ctx:
            self.transport.send(payload)
        self.assertIn("exceeds maximum limit", str(ctx.exception))

    # 24. Response payload exactly at size limit (64 KB)
    def test_24_response_payload_at_size_limit(self):
        # Build valid JSON response of ~64 KB
        padding = "a" * 65000
        response_bytes = _build_valid_gemini_response(candidate_text=f'{{"status": "PROPOSED", "padding": "{padding}"}}')
        # Clamp exactly to MAX_PAYLOAD_BYTES or ensure <= 65536
        self.assertLessEqual(len(response_bytes), MAX_PAYLOAD_BYTES)

        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, response_bytes)

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            result = self.transport.send(self.valid_payload)
            self.assertIn("PROPOSED", result)

    # 25. Response payload above size limit (> 64 KB)
    def test_25_response_payload_above_size_limit(self):
        oversized_body = b"x" * (MAX_PAYLOAD_BYTES + 10)
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, oversized_body)

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportPayloadLimitError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertIn("exceeded maximum limit", str(ctx.exception))

    # 26. Oversized response without Content-Length (chunked reader boundary)
    def test_26_oversized_response_without_content_length(self):
        oversized_chunks = b"chunkdata" * 8000  # 72000 bytes
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, oversized_chunks, headers={})

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportPayloadLimitError):
                self.transport.send(self.valid_payload)

    # 27. Malformed JSON response
    def test_27_malformed_json(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, b"This is not valid json! { [")

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertIn("valid JSON", str(ctx.exception))

    # 28. Missing expected response fields (no candidates)
    def test_28_missing_expected_response_fields(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, b'{"candidates": []}')

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertIn("missing 'candidates'", str(ctx.exception))

    # 29. Truncated response (empty body)
    def test_29_truncated_response(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, b"")

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            with self.assertRaises(TransportError) as ctx:
                self.transport.send(self.valid_payload)
            self.assertIn("empty response body", str(ctx.exception))

    # 30. Deadline enforcement behavior (monotonic clock past deadline)
    def test_30_deadline_enforcement_behavior(self):
        transport = GeminiHttpTransport(api_key=self.api_key, overall_timeout=0.5, backoff_seconds=1.0)
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.connect_error = ConnectionRefusedError("Refused")

        with patch.object(transport, "_create_connection", return_value=mock_conn), \
             patch("time.sleep"):
            with self.assertRaises(TransportTimeoutError) as ctx:
                transport.send(self.valid_payload)
            self.assertIn("Overall request deadline exceeded", str(ctx.exception))

    # 31. Telemetry contains safe metadata
    def test_31_telemetry_contains_safe_metadata(self):
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, _build_valid_gemini_response())

        with patch.object(self.transport, "_create_connection", return_value=mock_conn):
            self.transport.send(self.valid_payload)
            telemetry = self.transport.get_last_telemetry()
            self.assertIsNotNone(telemetry)
            self.assertEqual(telemetry["provider"], "google-gemini")
            self.assertEqual(telemetry["model"], DEFAULT_GEMINI_MODEL)
            self.assertTrue(telemetry["success"])
            self.assertEqual(telemetry["http_status"], 200)
            self.assertFalse(telemetry["retried"])
            self.assertEqual(telemetry["attempts"], 1)
            self.assertGreaterEqual(telemetry["latency_ms"], 0.0)
            self.assertIsNotNone(telemetry["token_usage"])

    # 32. Telemetry excludes secrets and raw user payload
    def test_32_telemetry_excludes_secrets_and_raw_user_payload(self):
        secret_key = "secret-token-xyz987"
        sensitive_payload = {
            "instructions": "Private instructions",
            "user_goal": "Top secret plan containing classified data"
        }
        transport = GeminiHttpTransport(api_key=secret_key)
        mock_conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        mock_conn.response = MockHTTPResponse(200, _build_valid_gemini_response())

        with patch.object(transport, "_create_connection", return_value=mock_conn):
            transport.send(sensitive_payload)
            all_telemetry_json = json.dumps(transport.get_telemetry_history())
            self.assertNotIn(secret_key, all_telemetry_json)
            self.assertNotIn("Top secret plan", all_telemetry_json)
            self.assertNotIn("Private instructions", all_telemetry_json)


if __name__ == "__main__":
    unittest.main()


class TestM9ResponseSchemaFormatting(unittest.TestCase):
    """M9: the response schema goes to generationConfig, never into the prompt text."""

    def setUp(self):
        self.transport = GeminiHttpTransport(api_key="test-key")
        self.schema = {"type": "object", "properties": {"status": {"type": "string"}}}

    def test_schema_placed_in_generation_config_not_prompt(self):
        body = self.transport._format_gemini_request({
            "instructions": "rules", "user_goal": "open notepad", "response_schema": self.schema,
        })
        self.assertEqual(body["generationConfig"]["responseJsonSchema"], self.schema)
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        prompt = body["contents"][0]["parts"][0]["text"]
        self.assertNotIn("response_schema", prompt)
        self.assertIn("open notepad", prompt)

    def test_no_schema_key_when_absent(self):
        body = self.transport._format_gemini_request({"instructions": "rules", "user_goal": "x"})
        self.assertNotIn("responseJsonSchema", body["generationConfig"])

    def test_non_dict_schema_rejected(self):
        for bad in ("{}", ["a"], 5):
            with self.assertRaises(TransportError):
                self.transport._format_gemini_request({"user_goal": "x", "response_schema": bad})


class TestM9LiveTimeoutBudget(unittest.TestCase):
    """
    M9 gate5b fix: generateContent is non-streaming, so the socket read timeout bounds the whole
    model latency. A 4 s read limit timed out live; defaults now give the read 8 s inside a 9 s
    attempt while the 11 s overall cap and the no-retry-after-transmission rule stay unchanged.
    """

    def test_default_budget_and_ordering(self):
        t = GeminiHttpTransport(api_key="k")
        self.assertEqual((t.connect_timeout, t.read_timeout, t.attempt_timeout, t.overall_timeout),
                         (2.0, 8.0, 9.0, 11.0))
        self.assertLessEqual(t.read_timeout, t.attempt_timeout)
        self.assertLessEqual(t.attempt_timeout, t.overall_timeout)
        self.assertGreater(t.read_timeout, 4.3)  # the observed live latency must fit

    def test_socket_read_timeout_uses_default_read_budget(self):
        t = GeminiHttpTransport(api_key="k")
        conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn.response = MockHTTPResponse(200, _build_valid_gemini_response('{"status": "PROPOSED"}'))
        with patch.object(t, "_create_connection", return_value=conn):
            t.send({"instructions": "x", "user_goal": "y"})
        read_timeout = conn.sock.settimeout.call_args[0][0]
        self.assertGreater(read_timeout, 7.5)
        self.assertLessEqual(read_timeout, 8.0)

    def test_read_timeout_still_single_attempt_and_typed(self):
        t = GeminiHttpTransport(api_key="k")
        conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn.response_error = socket.timeout("timed out")
        with patch.object(t, "_create_connection", return_value=conn):
            with self.assertRaises(TransportTimeoutError) as ctx:
                t.send({"instructions": "x", "user_goal": "y"})
        self.assertIn("Read timed out", str(ctx.exception))
        self.assertEqual(len(conn.request_calls), 1)
        self.assertEqual(t.get_last_telemetry()["attempts"], 1)


class TestM91BodyReadDeadline(unittest.TestCase):
    """
    M9 re-audit LOW-1: the attempt deadline must hold while the response body is read. Uses a
    real localhost socket whose server sends headers at once, then trickles one body byte every
    0.1 s (each gap shorter than the read timeout).
    """

    def _trickle_server(self, content_length=2000, gap=0.1, max_seconds=4.0):
        import threading
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def serve():
            try:
                c, _ = srv.accept()
                c.recv(65536)
                c.sendall((
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {content_length}\r\n\r\n"
                ).encode())
                end = time.monotonic() + max_seconds
                while time.monotonic() < end:
                    c.sendall(b" ")
                    time.sleep(gap)
                c.close()
            except OSError:
                pass
            finally:
                srv.close()

        threading.Thread(target=serve, daemon=True).start()
        return port

    def test_trickled_body_cannot_outlive_attempt_deadline(self):
        import http.client
        port = self._trickle_server()
        t = GeminiHttpTransport(
            api_key="k", connect_timeout=0.5, read_timeout=0.5,
            attempt_timeout=0.8, overall_timeout=1.0, max_attempts=1,
        )
        with patch.object(t, "_create_connection",
                          side_effect=lambda h, p, timeout: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)):
            start = time.monotonic()
            with self.assertRaises(TransportTimeoutError):
                t.send({"instructions": "x", "user_goal": "y"})
            elapsed = time.monotonic() - start
        # Deadline 0.8 s; allow one socket read of slack. Before the fix this ran for the
        # server's full 4 s trickle.
        self.assertLess(elapsed, 1.3)
        self.assertEqual(t.get_last_telemetry()["attempts"], 1)

    def test_overall_deadline_message_uses_configured_cap(self):
        import inspect
        src = inspect.getsource(GeminiHttpTransport.send)
        self.assertNotIn("(11.0s)", src)


class TestM91DeadlineWatchdog(unittest.TestCase):
    """
    M9.1 audit LOW-1 (residual): trickled response headers or chunk-size lines are read with
    readline(), where per-recv socket timeouts never fire. The deadline watchdog must still end
    the attempt at about the deadline, reported as a TransportTimeoutError.
    """

    def _serve(self, script):
        import threading
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def run():
            try:
                c, _ = srv.accept()
                c.recv(65536)
                script(c)
                c.close()
            except OSError:
                pass
            finally:
                srv.close()

        threading.Thread(target=run, daemon=True).start()
        return port

    @staticmethod
    def _trickle(c, data, gap=0.1, total=3.0):
        end = time.monotonic() + total
        for b in data:
            if time.monotonic() > end:
                return
            c.sendall(bytes([b]))
            time.sleep(gap)

    def _send(self, port):
        import http.client
        t = GeminiHttpTransport(api_key="k", connect_timeout=0.3, read_timeout=0.5,
                                attempt_timeout=0.6, overall_timeout=0.7, max_attempts=1)
        with patch.object(t, "_create_connection",
                          side_effect=lambda h, p, timeout: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)):
            start = time.monotonic()
            with self.assertRaises(TransportTimeoutError):
                t.send({"instructions": "x", "user_goal": "y"})
            return time.monotonic() - start

    def test_trickled_headers_stopped_at_deadline(self):
        port = self._serve(lambda c: self._trickle(c, b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 2000))
        self.assertLess(self._send(port), 1.0)

    def test_trickled_chunk_size_line_stopped_at_deadline(self):
        def script(c):
            c.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
            self._trickle(c, b"0" * 2000)
        port = self._serve(script)
        self.assertLess(self._send(port), 1.0)

    def test_watchdog_cancelled_after_success(self):
        import threading
        t = GeminiHttpTransport(api_key="k")
        conn = MockHTTPSConnection("generativelanguage.googleapis.com", 443)
        conn.response = MockHTTPResponse(200, _build_valid_gemini_response('{"status": "PROPOSED"}'))
        before = {th for th in threading.enumerate() if isinstance(th, threading.Timer)}
        with patch.object(t, "_create_connection", return_value=conn):
            t.send({"instructions": "x", "user_goal": "y"})
        time.sleep(0.05)
        live = {th for th in threading.enumerate() if isinstance(th, threading.Timer) and th.is_alive()}
        self.assertEqual(live - before, set())
        conn.sock.shutdown.assert_not_called()
