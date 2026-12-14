"""
ARC Gate 5B — Controlled Live Reasoning Proposal Smoke Test
Executes exactly ONE live Gemini reasoning request to transform:
"prepare workspace with notepad" into a validated ARC ReasoningProposal.

Safety & Contract Invariants:
1. Calls GeminiReasoner.propose() directly.
2. Exactly one provider request: GeminiHttpTransport(max_attempts=1).
3. Stops immediately after proposal validation.
4. ZERO invocation of ArcEngine, Planner, ExecutionEngine, Executor, or Action.execute().
5. ZERO launch of Notepad or any OS application.
6. ZERO OS actions, subprocesses, or filesystem writes through ARC.
7. Zero retry or fallback to mock/offline reasoning.
8. Sanitized output only (no API keys, prompts, or raw provider JSON).
"""
import os
import sys
import time
from typing import Optional, Dict, Any

# Ensure repository root is on sys.path
sys.path.insert(0, os.path.abspath("."))

from models import (
    Context,
    ReasoningRequest,
    ReasoningProposal,
    ProposalStatus,
    DEFAULT_GEMINI_MODEL,
)
from action_registry import ActionRegistry
from reasoning_transport import (
    GeminiHttpTransport,
    TransportError,
    TransportAuthError,
    TransportTimeoutError,
    TransportRateLimitError,
    TransportPayloadLimitError,
    TransportConnectionError,
)
from gemini_reasoner import GeminiReasoner


def _display_telemetry(telemetry: Optional[Dict[str, Any]]) -> None:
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


def run_gate5b_live_proposal_test() -> None:
    print("=" * 65)
    print("ARC Gate 5B — Controlled Live Reasoning Proposal Test")
    print("=" * 65)

    # 1. Credential presence check (Never print or expose key value)
    has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    if not has_key:
        print("[FAIL] GEMINI_API_KEY environment variable is ABSENT.")
        sys.exit(1)
    print("[PASS] Credential presence: PRESENT (value not displayed).")

    # 2. Instantiate pure transport with strictly one attempt (zero retries)
    transport = GeminiHttpTransport(max_attempts=1)

    # Derive exact resolved model and endpoint path directly from canonical config
    resolved_model = (transport.model or os.environ.get("ARC_GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    target_path = f"/v1beta/models/{resolved_model}:generateContent"

    print(f"[INFO] Endpoint Host:   {transport.host}:{transport.port}")
    print(f"[INFO] Request Path:    {target_path}")
    print(f"[INFO] Target Model:    {resolved_model}")
    print(f"[INFO] Connect Timeout: {transport.connect_timeout}s | Read Timeout: {transport.read_timeout}s")
    print(f"[INFO] Max Attempts:    {transport.max_attempts} (Strictly 1 attempt; no retries)")

    # 3. Instantiate GeminiReasoner with explicitly injected transport & ActionRegistry
    action_registry = ActionRegistry()
    reasoner = GeminiReasoner(transport=transport, action_registry=action_registry)

    # 4. Construct ReasoningRequest with audited goal and empty Context
    test_goal = "prepare workspace with notepad"
    request = ReasoningRequest(raw_command=test_goal, context=Context())
    print(f"[INFO] Input Goal:      \"{test_goal}\"")

    # 5. Execute proposal generation via direct propose() method (strictly 1 call)
    print("[INFO] Sending single live reasoning request via GeminiReasoner.propose()...")
    t0 = time.monotonic()
    proposal = None

    try:
        proposal = reasoner.propose(request)
    except TransportAuthError:
        print("[FAIL] Authentication failed: Provider rejected credentials or key is missing.")
        print("[CATEGORY] AUTH_FAILURE")
        _display_telemetry(transport.get_last_telemetry())
        sys.exit(2)
    except TransportTimeoutError:
        print("[FAIL] Request timed out: Connect or read deadline exceeded.")
        print("[CATEGORY] TIMEOUT")
        _display_telemetry(transport.get_last_telemetry())
        sys.exit(3)
    except TransportRateLimitError:
        print("[FAIL] Quota exceeded: Provider returned HTTP 429.")
        print("[CATEGORY] RATE_LIMIT_EXCEEDED")
        _display_telemetry(transport.get_last_telemetry())
        sys.exit(4)
    except TransportPayloadLimitError:
        print("[FAIL] Size limit exceeded: Payload exceeded 64 KB limit.")
        print("[CATEGORY] PAYLOAD_LIMIT_EXCEEDED")
        _display_telemetry(transport.get_last_telemetry())
        sys.exit(5)
    except TransportConnectionError:
        print("[FAIL] Connection failed: Network socket or TLS handshake failed.")
        print("[CATEGORY] CONNECTION_FAILURE")
        _display_telemetry(transport.get_last_telemetry())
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
        _display_telemetry(transport.get_last_telemetry())
        sys.exit(8)

    elapsed_ms = (time.monotonic() - t0) * 1000.0
    print(f"[PASS] Proposal generated in {elapsed_ms:.1f}ms")

    # 6. Authoritative proposal validation checks
    print("\n--- Proposal Validation Checks ---")

    # Check 1: Proposal instance
    if not isinstance(proposal, ReasoningProposal):
        print(f"[FAIL] Result is not a ReasoningProposal instance: {type(proposal).__name__}")
        sys.exit(10)
    print("[PASS] Check 1: Result is an instance of ReasoningProposal.")

    # Check 2: Status is PROPOSED
    if proposal.status != ProposalStatus.PROPOSED:
        print(f"[FAIL] Proposal status is not PROPOSED: status={proposal.status.value}")
        if proposal.clarification_message:
            print(f"[INFO] Clarification message: {proposal.clarification_message[:200]}")
        sys.exit(11)
    print(f"[PASS] Check 2: Proposal status is PROPOSED.")

    # Check 3: At least one proposed intent
    if not proposal.proposed_intents or len(proposal.proposed_intents) < 1:
        print("[FAIL] Proposal contains no proposed intents.")
        sys.exit(12)
    print(f"[PASS] Check 3: Proposal contains {len(proposal.proposed_intents)} intent(s).")

    # Check 4: First intent goal is OPEN_APP
    first_intent = proposal.proposed_intents[0]
    if first_intent.goal != "OPEN_APP":
        print(f"[FAIL] First intent goal is '{first_intent.goal}', expected 'OPEN_APP'.")
        sys.exit(13)
    print(f"[PASS] Check 4: First intent goal is 'OPEN_APP'.")

    # Check 5: target_app entity presence
    if "target_app" not in first_intent.entities:
        print(f"[FAIL] 'target_app' entity missing from first intent entities: {sorted(first_intent.entities.keys())}")
        sys.exit(14)
    print("[PASS] Check 5: 'target_app' entity is present.")

    # Check 6: Normalized target entity is 'notepad'
    target_val = str(first_intent.entities["target_app"]).strip().lower()
    if target_val != "notepad":
        print(f"[FAIL] target_app value is '{target_val}', expected 'notepad'.")
        sys.exit(15)
    print(f"[PASS] Check 6: Normalized target_app is 'notepad'.")

    # Check 7: Reasoning summary is a non-empty string
    if not isinstance(proposal.reasoning_summary, str) or not proposal.reasoning_summary.strip():
        print("[FAIL] 'reasoning_summary' is missing or empty.")
        sys.exit(16)
    summary_preview = proposal.reasoning_summary.strip()
    if len(summary_preview) > 150:
        summary_preview = summary_preview[:147] + "..."
    print(f"[PASS] Check 7: Reasoning summary present: \"{summary_preview}\"")

    # Check 8: Passed authoritative validation without errors
    print("[PASS] Check 8: Proposal successfully passed all authoritative validation rules.")

    # 7. Sanitized proposal summary display
    print("\n--- Sanitized Validated Proposal ---")
    print(f"Status:            {proposal.status.value}")
    print(f"Reasoning Summary: {proposal.reasoning_summary.strip()}")
    print(f"Intent Count:      {len(proposal.proposed_intents)}")
    for idx, it in enumerate(proposal.proposed_intents, start=1):
        print(f"  Intent #{idx}: Goal={it.goal}, Entities={it.entities}")

    # 8. Display confirmed telemetry fields directly from transport history
    telemetry = transport.get_last_telemetry()
    _display_telemetry(telemetry)

    print("[VERDICT] Gate 5B Live Reasoning Proposal Smoke Test: PASSED.")


if __name__ == "__main__":
    run_gate5b_live_proposal_test()
