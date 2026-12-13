"""
Gate 5A Preflight: Controlled Live Gemini Transport Smoke Test (Final Approved Revision)
Standalone, isolated, read-only verification of GeminiHttpTransport over HTTPS.
ZERO invocation of ArcEngine, Planner, Executor, or OS subprocesses.

Safety & Contract Invariants:
1. Raw model output is NEVER printed to stdout or written to logs.
2. Response is parsed internally and validated for strict structure:
   - JSON root is a dictionary.
   - Keys are exactly {"status", "message"}.
   - status == "ok".
   - message == "pong".
3. Displays only sanitized PASS/FAIL indicators and verified numeric telemetry.
4. Exception messages are NOT echoed directly; only exception type and safe category are printed.
5. Strictly max_attempts=1 enforced (zero retries).
6. Target model and endpoint path are derived directly from transport configuration.
7. Harmless connectivity ping only; zero ARC commands, files, or execution state.
"""
import json
import os
import sys
import time

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath("."))

from models import DEFAULT_GEMINI_MODEL
from reasoning_transport import (
    GeminiHttpTransport,
    TransportError,
    TransportAuthError,
    TransportTimeoutError,
    TransportRateLimitError,
    TransportPayloadLimitError,
    TransportConnectionError,
)


def _display_telemetry(telemetry):
    """Safely print verified numeric execution telemetry without secrets or payloads."""
    if not telemetry:
        return
    print("\n--- Verified Execution Telemetry ---")
    print(f"HTTP Status:      {telemetry.get('http_status')}")
    print(f"Latency (ms):     {telemetry.get('latency_ms')}")
    print(f"Attempts:         {telemetry.get('attempts')}")
    print(f"Request Bytes:    {telemetry.get('request_bytes')}")
    print(f"Response Bytes:   {telemetry.get('response_bytes')}")
    token_usage = telemetry.get("token_usage")
    if isinstance(token_usage, dict):
        print(f"Prompt Tokens:    {token_usage.get('prompt_tokens')}")
        print(f"Candidate Tokens: {token_usage.get('candidate_tokens')}")
        print(f"Total Tokens:     {token_usage.get('total_tokens')}")
    print("------------------------------------\n")


def run_gate5a_smoke_test():
    print("=" * 60)
    print("ARC Gate 5A — Controlled Gemini Transport Smoke Test")
    print("=" * 60)

    # 1. Credential presence check (Never print, log, or expose the key value)
    has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    if not has_key:
        print("[FAIL] GEMINI_API_KEY environment variable is ABSENT.")
        sys.exit(1)
    print("[PASS] Credential presence: PRESENT (value not displayed).")

    # 2. Instantiate pure transport with strictly one attempt
    transport = GeminiHttpTransport(max_attempts=1)

    # Derive exact resolved model and endpoint path directly from transport configuration
    resolved_model = (transport.model or os.environ.get("ARC_GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    target_path = f"/v1beta/models/{resolved_model}:generateContent"

    print(f"[INFO] Endpoint Host:   {transport.host}:{transport.port}")
    print(f"[INFO] Request Path:    {target_path}")
    print(f"[INFO] Target Model:    {resolved_model}")
    print(f"[INFO] Connect Timeout: {transport.connect_timeout}s | Read Timeout: {transport.read_timeout}s")
    print(f"[INFO] Max Attempts:    {transport.max_attempts} (Strictly 1 attempt; no retries)")

    # 3. Construct harmless payload requesting exact JSON structure
    # Contains no ARC goals, context, action vocabulary, or tool calls
    payload = {
        "instructions": (
            "Return ONLY a valid JSON object matching: "
            "{\"status\": \"ok\", \"message\": \"pong\"}. "
            "Do not include markdown code fences, comments, or extra text."
        ),
        "ping": "test_connectivity"
    }

    print("[INFO] Sending single harmless request...")
    t0 = time.monotonic()
    raw_response = None

    # 4. Execute request with sanitized exception handling (no raw error message echo)
    try:
        raw_response = transport.send(payload)
    except TransportAuthError:
        print("[FAIL] Authentication failed: Provider rejected credentials or key is missing.")
        print("[CATEGORY] AUTH_FAILURE")
        sys.exit(2)
    except TransportTimeoutError:
        print("[FAIL] Request timed out: Connect or read deadline exceeded.")
        print("[CATEGORY] TIMEOUT")
        sys.exit(3)
    except TransportRateLimitError:
        print("[FAIL] Quota exceeded: Provider returned HTTP 429.")
        print("[CATEGORY] RATE_LIMIT_EXCEEDED")
        sys.exit(4)
    except TransportPayloadLimitError:
        print("[FAIL] Size limit exceeded: Payload exceeded 64 KB limit.")
        print("[CATEGORY] PAYLOAD_LIMIT_EXCEEDED")
        sys.exit(5)
    except TransportConnectionError:
        print("[FAIL] Connection failed: Network socket or TLS handshake failed.")
        print("[CATEGORY] CONNECTION_FAILURE")
        sys.exit(6)
    except TransportError as err:
        status_code = getattr(err, "http_status", None)
        telemetry = transport.get_last_telemetry()
        if status_code is None and telemetry:
            status_code = telemetry.get("http_status")

        if status_code == 400:
            category = "BAD_REQUEST"
        elif status_code == 404:
            category = "MODEL_NOT_FOUND"
        elif status_code == 200:
            category = "MALFORMED_PROVIDER_RESPONSE"
        elif isinstance(status_code, int) and 500 <= status_code <= 599:
            category = "PROVIDER_SERVER_ERROR"
        elif isinstance(status_code, int):
            category = "PROVIDER_HTTP_ERROR"
        else:
            category = "UNKNOWN_PROVIDER_ERROR"

        status_repr = str(status_code) if status_code is not None else "N/A"
        print(f"[FAIL] Transport failure: HTTP status = {status_repr}")
        print(f"[CATEGORY] {category}")
        print(f"[HTTP_STATUS] {status_repr}")
        _display_telemetry(telemetry)
        sys.exit(7)
    except Exception as exc:
        print(f"[FAIL] Unexpected failure: {type(exc).__name__}")
        print("[CATEGORY] UNEXPECTED_ERROR")
        sys.exit(8)

    elapsed_ms = (time.monotonic() - t0) * 1000.0
    print(f"[PASS] Response received in {elapsed_ms:.1f}ms")

    # 5. Parse response internally without printing raw model output
    try:
        parsed_data = json.loads(raw_response.strip())
    except (json.JSONDecodeError, ValueError):
        print("[FAIL] Response was not valid JSON.")
        sys.exit(9)

    # 6. Strict validation: root is dict, keys exactly {"status", "message"}, values "ok"/"pong"
    if not isinstance(parsed_data, dict):
        print("[FAIL] Response JSON root is not a dictionary.")
        sys.exit(10)

    if set(parsed_data.keys()) != {"status", "message"}:
        print("[FAIL] Response keys do not match expected set {'status', 'message'}.")
        sys.exit(11)

    if parsed_data.get("status") != "ok" or parsed_data.get("message") != "pong":
        print("[FAIL] Response values do not match expected status='ok', message='pong'.")
        sys.exit(12)

    print("[PASS] Exact structure verified: keys={'status', 'message'}, status='ok', message='pong'.")

    # 7. Display confirmed telemetry fields directly from transport history
    telemetry = transport.get_last_telemetry()
    _display_telemetry(telemetry)

    print("[VERDICT] Gate 5A Transport Smoke Test PASSED.")


if __name__ == "__main__":
    run_gate5a_smoke_test()
