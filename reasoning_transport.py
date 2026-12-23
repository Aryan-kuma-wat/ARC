"""
ARC Reasoning Transport Component - Milestone 2B.2 & 2B.5
Defines the transport abstraction, typed transport exceptions, deterministic MockTransport,
and production-ready standard library HTTPS GeminiHttpTransport.
Provides a decoupled communication interface for external reasoning providers.
"""

from abc import ABC, abstractmethod
import copy
import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
from typing import Dict, Any, List, Optional, Tuple

from models import DEFAULT_GEMINI_MODEL


# Maximum payload limits (64 KB UTF-8)
MAX_PAYLOAD_BYTES = 64 * 1024  # 65,536 bytes
CHUNK_READ_SIZE = 4096

DEFAULT_ENDPOINT_HOST = "generativelanguage.googleapis.com"
DEFAULT_ENDPOINT_PORT = 443
MODEL_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9.-]+$")


class TransportError(Exception):
    """Base exception for reasoning transport and provider failures."""
    def __init__(self, message: str, http_status: Optional[int] = None):
        super().__init__(message)
        self.http_status = http_status


class TransportAuthError(TransportError):
    """Raised when authentication credentials are missing or rejected (HTTP 401/403)."""
    pass


class TransportTimeoutError(TransportError):
    """Raised when transport times out waiting for provider response."""
    pass


class TransportRateLimitError(TransportError):
    """Raised when provider rate limits or quotas are exceeded (HTTP 429)."""
    pass


class TransportPayloadLimitError(TransportError):
    """Raised when request or response payload exceeds maximum size limit (64 KB)."""
    pass


class TransportConnectionError(TransportError):
    """Raised when network connection fails before or during communication."""
    pass


class ReasoningTransport(ABC):
    """Abstract transport interface for sending reasoning requests to a provider."""

    @abstractmethod
    def send(self, payload: Dict[str, Any]) -> str:
        """
        Send a constructed request payload to the reasoning provider.

        Args:
            payload: Serializable dictionary containing prompt and context.

        Returns:
            Raw response text from the provider (e.g., JSON string).

        Raises:
            TransportTimeoutError: If the request exceeds the timeout threshold.
            TransportError: If network, transport, or provider communication failure occurs.
        """
        pass


class MockTransport(ReasoningTransport):
    """
    Deterministic, controllable mock transport for testing reasoning components offline.
    Records immutable-in-practice snapshots of all submitted payloads.
    """

    def __init__(
        self,
        default_response: Optional[str] = None,
        responses: Optional[List[str]] = None,
        error_to_raise: Optional[Exception] = None
    ):
        self.default_response = default_response or ""
        self.responses = list(responses) if responses is not None else []
        self.error_to_raise = error_to_raise
        self.recorded_payloads: List[Dict[str, Any]] = []

    def send(self, payload: Dict[str, Any]) -> str:
        """
        Record an immutable snapshot of payload and return configured response or raise error.
        """
        # Record an immutable snapshot via deep copy to prevent mutation leakage
        self.recorded_payloads.append(copy.deepcopy(payload))

        if self.error_to_raise is not None:
            raise self.error_to_raise

        if self.responses:
            return self.responses.pop(0)

        return self.default_response

    def reset(self):
        """Clear recorded payloads and queued responses"""
        self.recorded_payloads.clear()
        self.responses.clear()
        self.error_to_raise = None


class GeminiHttpTransport(ReasoningTransport):
    """
    Standard-library HTTPS transport for Google Gemini generateContent REST API.
    Enforces secure credential handling, bounded timeouts, strict retry boundaries,
    and payload size limits with zero external network dependencies.

    Timeouts: generateContent is non-streaming, so the provider sends no bytes until the whole
    response is generated. The socket read timeout therefore bounds the full model latency, not
    an idle gap. A live run with read_timeout=4.0 timed out at about 4.3 s with zero response
    bytes (gate5b, 2026-12-23), so the defaults give the read 8 s inside a 9 s attempt and keep
    the 11 s overall cap. Only pre-transmission failures are retried, so a read timeout ends the
    request after one attempt.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        connect_timeout: float = 2.0,
        read_timeout: float = 8.0,
        attempt_timeout: float = 9.0,
        overall_timeout: float = 11.0,
        backoff_seconds: float = 1.0,
        max_attempts: int = 2,
        host: str = DEFAULT_ENDPOINT_HOST,
        port: int = DEFAULT_ENDPOINT_PORT,
    ):
        self.api_key = api_key
        self.model = model
        self.connect_timeout = float(connect_timeout)
        self.read_timeout = float(read_timeout)
        self.attempt_timeout = float(attempt_timeout)
        self.overall_timeout = float(overall_timeout)
        self.backoff_seconds = float(backoff_seconds)
        self.max_attempts = int(max_attempts)
        self.host = host
        self.port = port
        self._telemetry_history: List[Dict[str, Any]] = []

    def _create_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPSConnection:
        """Create HTTPS connection using standard library with default TLS context."""
        context = ssl.create_default_context()
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=context)

    def _format_gemini_request(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Convert ARC reasoning request payload dictionary into Gemini REST format."""
        if not isinstance(payload, dict):
            raise TransportError("Reasoning payload must be a dictionary.")

        system_instruction = payload.get("instructions")
        # M9: 'response_schema' goes to generationConfig for constrained decoding, never into
        # the prompt text. The caller still validates the response locally.
        response_schema = payload.get("response_schema")
        if response_schema is not None and not isinstance(response_schema, dict):
            raise TransportError("Reasoning payload 'response_schema' must be a dictionary.")
        user_content = {
            k: v for k, v in payload.items() if k not in ("instructions", "response_schema")
        }
        prompt_text = json.dumps(user_content, indent=2) if user_content else json.dumps(payload, indent=2)

        req_body: Dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt_text}]
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json"
            }
        }
        if response_schema:
            req_body["generationConfig"]["responseJsonSchema"] = response_schema

        if system_instruction and isinstance(system_instruction, str) and system_instruction.strip():
            req_body["systemInstruction"] = {
                "parts": [{"text": system_instruction.strip()}]
            }

        return req_body

    def _record_telemetry(
        self,
        model: str,
        latency_ms: float,
        attempts: int,
        http_status: Optional[int],
        success: bool,
        error_category: Optional[str],
        retried: bool,
        request_bytes: int,
        response_bytes: int,
        token_usage: Optional[Dict[str, Any]] = None
    ):
        """Record privacy-safe structured execution telemetry without secrets or raw payloads."""
        record = {
            "provider": "google-gemini",
            "model": model,
            "latency_ms": round(latency_ms, 2),
            "attempts": attempts,
            "http_status": http_status,
            "success": success,
            "error_category": error_category,
            "retried": retried,
            "request_bytes": request_bytes,
            "response_bytes": response_bytes,
            "token_usage": token_usage,
        }
        self._telemetry_history.append(record)

    def get_telemetry_history(self) -> List[Dict[str, Any]]:
        """Return a copy of the telemetry history."""
        return [copy.deepcopy(t) for t in self._telemetry_history]

    def get_last_telemetry(self) -> Optional[Dict[str, Any]]:
        """Return the most recent telemetry record if available."""
        if self._telemetry_history:
            return copy.deepcopy(self._telemetry_history[-1])
        return None

    def clear_telemetry(self):
        """Clear recorded telemetry history."""
        self._telemetry_history.clear()

    def _classify_exception(self, exc: Exception, transmission_started: bool) -> Tuple[TransportError, bool]:
        """
        Classify caught exception into typed TransportError and determine retry eligibility.
        Returns: (classified_error, is_pre_transmission_retryable)
        """
        if isinstance(exc, (TransportAuthError, TransportRateLimitError, TransportPayloadLimitError)):
            return exc, False

        if isinstance(exc, TransportTimeoutError):
            return exc, False

        if isinstance(exc, TransportError):
            return exc, False

        # Socket timeout or Python 3.10+ TimeoutError
        if isinstance(exc, (socket.timeout, TimeoutError)):
            if not transmission_started:
                return TransportConnectionError("Connect timed out before request transmission."), True
            else:
                return TransportTimeoutError("Read timed out waiting for provider response."), False

        # Connection establishment failures
        if isinstance(exc, (ConnectionRefusedError, socket.gaierror)):
            if not transmission_started:
                return TransportConnectionError(f"Connection failed before request transmission: {type(exc).__name__}"), True
            else:
                return TransportConnectionError(f"Connection dropped during response: {type(exc).__name__}"), False

        if isinstance(exc, ssl.SSLError):
            if not transmission_started:
                return TransportConnectionError(f"SSL/TLS handshake failed: {type(exc).__name__}"), True
            else:
                return TransportConnectionError(f"SSL error during communication: {type(exc).__name__}"), False

        if isinstance(exc, OSError):
            if not transmission_started:
                return TransportConnectionError(f"OS network error before transmission: {type(exc).__name__}"), True
            else:
                return TransportError(f"OS network error during communication: {type(exc).__name__}"), False

        # General unexpected failure -> uncertain transmission status -> do not retry
        return TransportError(f"Unexpected transport failure: {type(exc).__name__}"), False

    def _get_error_category(self, error: Optional[Exception]) -> str:
        """Map exception to structured telemetry category string."""
        if isinstance(error, TransportAuthError):
            return "AUTH_ERROR"
        if isinstance(error, TransportRateLimitError):
            return "RATE_LIMIT"
        if isinstance(error, TransportTimeoutError):
            return "TIMEOUT"
        if isinstance(error, TransportPayloadLimitError):
            return "PAYLOAD_LIMIT"
        if isinstance(error, TransportConnectionError):
            return "CONNECTION_ERROR"
        if isinstance(error, TransportError):
            return "HTTP_OR_PROVIDER_ERROR"
        return "UNKNOWN_ERROR"

    def send(self, payload: Dict[str, Any]) -> str:
        """
        Send constructed reasoning request to Gemini REST API and return generated text.

        Raises:
            TransportAuthError: When API key is missing, empty, or rejected (401/403).
            TransportTimeoutError: When per-attempt or overall deadline is exceeded.
            TransportRateLimitError: When HTTP 429 quota is exceeded.
            TransportPayloadLimitError: When request or response exceeds 64 KB.
            TransportConnectionError: When network connection fails before or during dispatch.
            TransportError: On malformed responses, provider errors, or HTTP 4xx/5xx.
        """
        overall_start = time.monotonic()
        overall_deadline = overall_start + self.overall_timeout

        # 1. Credential validation
        api_key = self.api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key or not isinstance(api_key, str) or not api_key.strip():
            self._record_telemetry(
                model=self.model or DEFAULT_GEMINI_MODEL,
                latency_ms=0.0,
                attempts=0,
                http_status=None,
                success=False,
                error_category="AUTH_ERROR",
                retried=False,
                request_bytes=0,
                response_bytes=0
            )
            raise TransportAuthError("GEMINI_API_KEY environment variable is missing or empty.")

        # 2. Model resolution and validation
        model_name = self.model or os.environ.get("ARC_GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        if not model_name or not isinstance(model_name, str) or not MODEL_NAME_PATTERN.match(model_name.strip()):
            self._record_telemetry(
                model=str(model_name),
                latency_ms=0.0,
                attempts=0,
                http_status=None,
                success=False,
                error_category="INVALID_MODEL",
                retried=False,
                request_bytes=0,
                response_bytes=0
            )
            raise TransportError(f"Invalid model identifier: '{model_name}'. Model names must match pattern ^[a-zA-Z0-9.-]+$")

        clean_model = model_name.strip()

        # 3. Request serialization and preflight size limit check
        req_body = self._format_gemini_request(payload)
        request_bytes = json.dumps(req_body).encode("utf-8")
        if len(request_bytes) > MAX_PAYLOAD_BYTES:
            self._record_telemetry(
                model=clean_model,
                latency_ms=0.0,
                attempts=0,
                http_status=None,
                success=False,
                error_category="PAYLOAD_LIMIT",
                retried=False,
                request_bytes=len(request_bytes),
                response_bytes=0
            )
            raise TransportPayloadLimitError(
                f"Request payload size ({len(request_bytes)} bytes) exceeds maximum limit of {MAX_PAYLOAD_BYTES} bytes."
            )

        endpoint_path = f"/v1beta/models/{clean_model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key.strip(),
        }

        last_error: Optional[Exception] = None
        attempts_made = 0
        retried = False

        for attempt in range(1, self.max_attempts + 1):
            attempts_made = attempt
            now = time.monotonic()
            if now >= overall_deadline:
                last_error = TransportTimeoutError(
                    f"Overall request deadline ({self.overall_timeout}s) exceeded before attempt dispatch."
                )
                break

            attempt_start = now
            attempt_deadline = min(attempt_start + self.attempt_timeout, overall_deadline)
            transmission_started = False
            conn = None
            watchdog = None
            watchdog_fired = threading.Event()

            try:
                # Phase 1: Connection establishment (pre-transmission)
                remaining = attempt_deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportTimeoutError("Per-attempt deadline exceeded before connection establishment.")
                actual_connect_timeout = min(self.connect_timeout, remaining)

                conn = self._create_connection(self.host, self.port, timeout=actual_connect_timeout)
                conn.connect()

                # Keep our own socket reference: http.client may drop conn.sock after
                # getresponse() when the server closes the connection, but the response still
                # reads from this socket.
                sock = conn.sock if hasattr(conn, "sock") else None

                # Deadline watchdog (M9.1 audit LOW-1): socket timeouts bound each recv, not a
                # sequence of them, so a provider trickling response headers or chunk-size lines
                # could hold readline() past the deadline. At the attempt deadline the watchdog
                # shuts the socket down; any blocked read then fails and is reported as a timeout.
                if sock:
                    def _abort_at_deadline(s=sock, fired=watchdog_fired):
                        fired.set()
                        try:
                            s.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                    watchdog = threading.Timer(
                        max(0.0, attempt_deadline - time.monotonic()), _abort_at_deadline
                    )
                    watchdog.daemon = True
                    watchdog.start()

                # Phase 2: Request transmission (headers & body sent)
                remaining = attempt_deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportTimeoutError("Per-attempt deadline exceeded before request transmission.")

                transmission_started = True
                conn.request("POST", endpoint_path, body=request_bytes, headers=headers)

                # Phase 3: Response reception (post-transmission)
                remaining = attempt_deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportTimeoutError("Per-attempt deadline exceeded before reading response.")
                actual_read_timeout = min(self.read_timeout, remaining)

                if sock:
                    sock.settimeout(actual_read_timeout)

                response = conn.getresponse()
                http_status = response.status

                # Handle HTTP Status codes
                if http_status in (401, 403):
                    raise TransportAuthError(
                        f"Provider rejected authentication with HTTP status {http_status}.",
                        http_status=http_status
                    )
                elif http_status == 429:
                    raise TransportRateLimitError(
                        "Provider rate limit or quota exceeded (HTTP 429).",
                        http_status=http_status
                    )
                elif http_status >= 400:
                    raise TransportError(
                        f"Provider returned HTTP error {http_status}.",
                        http_status=http_status
                    )

                # Bounded read of response body (64 KB ceiling)
                total_bytes_read = 0
                chunks = []
                while True:
                    # Enforce the attempt deadline during the body read (audit M9 re-audit LOW-1):
                    # re-arm the socket timeout to the time left, and use read1() so each call
                    # makes at most one socket read. read() loops until it has the full chunk,
                    # so a provider trickling bytes could hold it open past the deadline.
                    remaining = attempt_deadline - time.monotonic()
                    if remaining <= 0:
                        raise TransportTimeoutError("Per-attempt deadline exceeded while reading response body.")
                    if sock:
                        sock.settimeout(min(self.read_timeout, remaining))
                    chunk = response.read1(CHUNK_READ_SIZE)
                    if not chunk:
                        break
                    total_bytes_read += len(chunk)
                    if total_bytes_read > MAX_PAYLOAD_BYTES:
                        raise TransportPayloadLimitError(
                            f"Response payload size exceeded maximum limit of {MAX_PAYLOAD_BYTES} bytes."
                        )
                    chunks.append(chunk)

                if watchdog_fired.is_set():
                    raise TransportTimeoutError("Per-attempt deadline exceeded while reading response body.")

                raw_response_bytes = b"".join(chunks)
                if not raw_response_bytes:
                    raise TransportError("Provider returned empty response body.", http_status=http_status)

                try:
                    response_text = raw_response_bytes.decode("utf-8")
                except UnicodeDecodeError as err:
                    raise TransportError(f"Provider response could not be decoded as UTF-8: {err}", http_status=http_status)

                # Parse JSON and extract candidate generated text
                try:
                    resp_data = json.loads(response_text)
                except (json.JSONDecodeError, ValueError) as err:
                    raise TransportError(f"Provider response was not valid JSON: {err}", http_status=http_status)

                candidates = resp_data.get("candidates")
                if not candidates or not isinstance(candidates, list):
                    if "error" in resp_data and isinstance(resp_data["error"], dict):
                        err_msg = resp_data["error"].get("message", "Unknown provider error")
                        raise TransportError(f"Provider returned error: {err_msg}", http_status=http_status)
                    raise TransportError("Provider response missing 'candidates' list.", http_status=http_status)

                first_candidate = candidates[0]
                content = first_candidate.get("content")
                if not content or not isinstance(content, dict):
                    raise TransportError("Provider response candidate missing 'content'.", http_status=http_status)

                parts = content.get("parts")
                if not parts or not isinstance(parts, list):
                    raise TransportError("Provider response content missing 'parts'.", http_status=http_status)

                first_part = parts[0]
                if not isinstance(first_part, dict) or "text" not in first_part:
                    raise TransportError("Provider response part missing 'text'.", http_status=http_status)

                generated_text = first_part["text"]
                if not isinstance(generated_text, str):
                    raise TransportError("Provider response 'text' is not a string.", http_status=http_status)

                # Extract token usage metadata if available
                token_usage = None
                if "usageMetadata" in resp_data and isinstance(resp_data["usageMetadata"], dict):
                    usage = resp_data["usageMetadata"]
                    token_usage = {
                        "prompt_tokens": usage.get("promptTokenCount"),
                        "candidate_tokens": usage.get("candidatesTokenCount"),
                        "total_tokens": usage.get("totalTokenCount"),
                    }

                # Record success telemetry
                elapsed_ms = (time.monotonic() - overall_start) * 1000.0
                self._record_telemetry(
                    model=clean_model,
                    latency_ms=elapsed_ms,
                    attempts=attempts_made,
                    http_status=http_status,
                    success=True,
                    error_category=None,
                    retried=retried,
                    request_bytes=len(request_bytes),
                    response_bytes=len(raw_response_bytes),
                    token_usage=token_usage
                )

                return generated_text

            except Exception as e:
                if watchdog_fired.is_set():
                    classified_error, is_pre_transmission = TransportTimeoutError(
                        "Per-attempt deadline exceeded; connection closed by the deadline watchdog."
                    ), False
                else:
                    classified_error, is_pre_transmission = self._classify_exception(e, transmission_started)
                last_error = classified_error

                # Strictly bounded retry: only when pre-transmission failure is confirmed
                if is_pre_transmission and attempt < self.max_attempts:
                    if (time.monotonic() + self.backoff_seconds) >= overall_deadline:
                        last_error = TransportTimeoutError(
                            "Overall request deadline exceeded before retry backoff could complete."
                        )
                        break
                    retried = True
                    time.sleep(self.backoff_seconds)
                    continue
                else:
                    break
            finally:
                if watchdog is not None:
                    watchdog.cancel()
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        # Record failure telemetry
        elapsed_ms = (time.monotonic() - overall_start) * 1000.0
        error_cat = self._get_error_category(last_error)
        http_code = getattr(last_error, "http_status", None) if hasattr(last_error, "http_status") else None
        self._record_telemetry(
            model=clean_model,
            latency_ms=elapsed_ms,
            attempts=attempts_made,
            http_status=http_code,
            success=False,
            error_category=error_cat,
            retried=retried,
            request_bytes=len(request_bytes),
            response_bytes=0
        )

        if last_error:
            raise last_error
        raise TransportError("Request failed without specific exception.")
