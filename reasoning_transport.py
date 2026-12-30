"""
ARC Reasoning Transport Component - Milestone 2B.2 & 2B.5
Defines the transport abstraction, typed transport exceptions, deterministic MockTransport,
the standard library HTTPS GeminiHttpTransport, and OllamaTransport for a model on this computer (M17).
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
from typing import Callable, Dict, Any, List, Optional, Tuple

from models import DEFAULT_GEMINI_MODEL


# Maximum payload limits (64 KB UTF-8)
MAX_PAYLOAD_BYTES = 64 * 1024  # 65,536 bytes
CHUNK_READ_SIZE = 4096

DEFAULT_ENDPOINT_HOST = "generativelanguage.googleapis.com"
DEFAULT_ENDPOINT_PORT = 443
MODEL_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9.-]+$")

# Fixed on purpose: "on this computer" must not depend on a setting, an environment variable or a DNS answer.
LOCAL_MODEL_HOST = "127.0.0.1"
LOCAL_MODEL_PORT = 11434  # Ollama's default
LOCAL_MODEL_VARIABLE = "ARC_LOCAL_MODEL"
# [namespace/]name[:tag], such as "qwen3:4b". No registry host, so no second colon.
LOCAL_MODEL_PATTERN = re.compile(r"(?:\w[\w.-]*/)*\w[\w.-]*(?::\w[\w.-]*)?", re.ASCII)


class TransportError(Exception):
    """Base exception for reasoning transport and provider failures."""
    def __init__(self, message: str, http_status: Optional[int] = None):
        super().__init__(message)
        self.http_status = http_status


class TransportAuthError(TransportError):
    """Raised when authentication credentials are missing or rejected (HTTP 401/403)."""
    pass


class MissingKeyError(TransportAuthError):
    """Raised when no Gemini key is set, so nothing was sent."""


def gemini_key_is_set() -> bool:
    """Whether GEMINI_API_KEY holds anything. Only Gemini itself can say if the key works."""
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())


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


class HttpTransport(ReasoningTransport):
    """
    What ARC's real providers share: one bounded HTTP request with typed errors, no redirects, no proxy from the
    environment, no third-party packages, and telemetry without prompts or keys.

    A provider adds two methods: ``_prepare`` (which model, and the request) and ``_read_answer`` (the text in the
    reply). Neither is trusted to judge the text: ``parse_and_validate_proposal`` does that for every provider.
    """

    PROVIDER = ""

    def __init__(
        self,
        host: str,
        port: int,
        connect_timeout: float,
        read_timeout: float,
        attempt_timeout: float,
        overall_timeout: float,
        backoff_seconds: float,
        max_attempts: int,
    ):
        self.host = host
        self.port = port
        self.connect_timeout = float(connect_timeout)
        self.read_timeout = float(read_timeout)
        self.attempt_timeout = float(attempt_timeout)
        self.overall_timeout = float(overall_timeout)
        self.backoff_seconds = float(backoff_seconds)
        self.max_attempts = int(max_attempts)
        self._telemetry_history: List[Dict[str, Any]] = []

    @abstractmethod
    def _create_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        """An unopened connection to the provider."""

    @abstractmethod
    def _prepare(self, payload: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any], Dict[str, str]]:
        """The model name, path, request body and headers. Raises a TransportError if the request can't be made."""

    @abstractmethod
    def _read_answer(self, reply: Any, http_status: int) -> Tuple[str, Optional[Dict[str, Any]]]:
        """The generated text and the token counts in a decoded reply. Raises a TransportError if there is no text."""

    @staticmethod
    def _split_payload(payload: Dict[str, Any]) -> Tuple[str, str, Optional[Dict[str, Any]]]:
        """
        ARC's request as (instructions, prompt text, response schema). The schema only narrows what a provider
        generates (M9), so it never goes into the prompt, and the caller still validates the answer locally.
        """
        if not isinstance(payload, dict):
            raise TransportError("Reasoning payload must be a dictionary.")
        schema = payload.get("response_schema")
        if schema is not None and not isinstance(schema, dict):
            raise TransportError("Reasoning payload 'response_schema' must be a dictionary.")
        instructions = payload.get("instructions")
        user_content = {k: v for k, v in payload.items() if k not in ("instructions", "response_schema")}
        return (instructions.strip() if isinstance(instructions, str) else "",
                json.dumps(user_content or payload, indent=2), schema)

    def _status_error(self, http_status: int) -> TransportError:
        """The typed error for any status other than 200."""
        if http_status in (401, 403):
            return TransportAuthError(
                f"Provider rejected authentication with HTTP status {http_status}.", http_status=http_status
            )
        if http_status == 429:
            return TransportRateLimitError(
                "Provider rate limit or quota exceeded (HTTP 429).", http_status=http_status
            )
        return TransportError(f"Provider returned HTTP error {http_status}.", http_status=http_status)

    def _not_sent(self, error: TransportError, category: str, model: str, request_bytes: int = 0) -> TransportError:
        """Record a request that was refused before anything was sent, and return the error to raise."""
        self._record_telemetry(
            model=model, latency_ms=0.0, attempts=0, http_status=None, success=False, error_category=category,
            retried=False, request_bytes=request_bytes, response_bytes=0
        )
        return error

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
            "provider": self.PROVIDER,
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
        Send the reasoning request to the provider and return the generated text.

        Raises:
            TransportAuthError: When credentials are missing or rejected (401/403).
            TransportTimeoutError: When per-attempt or overall deadline is exceeded.
            TransportRateLimitError: When HTTP 429 quota is exceeded.
            TransportPayloadLimitError: When request or response exceeds 64 KB.
            TransportConnectionError: When network connection fails before or during dispatch.
            TransportError: On malformed responses, provider errors, or HTTP 4xx/5xx.
        """
        overall_start = time.monotonic()
        overall_deadline = overall_start + self.overall_timeout

        # 1. Provider-specific checks and request format
        clean_model, endpoint_path, req_body, headers = self._prepare(payload)

        # 2. Request serialization and preflight size limit check
        request_bytes = json.dumps(req_body).encode("utf-8")
        if len(request_bytes) > MAX_PAYLOAD_BYTES:
            raise self._not_sent(TransportPayloadLimitError(
                f"Request payload size ({len(request_bytes)} bytes) exceeds maximum limit of {MAX_PAYLOAD_BYTES} bytes."
            ), "PAYLOAD_LIMIT", clean_model, len(request_bytes))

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

                if http_status != 200:
                    raise self._status_error(http_status)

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
                    # After a complete "Connection: close" reply the socket is already closed, and read1() returns b"".
                    if sock and sock.fileno() != -1:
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

                try:
                    resp_data = json.loads(response_text)
                except (ValueError, RecursionError) as err:
                    raise TransportError(f"Provider response was not valid JSON: {err}", http_status=http_status)
                generated_text, token_usage = self._read_answer(resp_data, http_status)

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
                        "The AI model did not answer in time. Try again in a moment."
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


class GeminiHttpTransport(HttpTransport):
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

    PROVIDER = "google-gemini"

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
        super().__init__(host, port, connect_timeout, read_timeout, attempt_timeout, overall_timeout,
                         backoff_seconds, max_attempts)
        self.api_key = api_key
        self.model = model

    def _create_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPSConnection:
        """Create HTTPS connection using standard library with default TLS context."""
        context = ssl.create_default_context()
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=context)

    def _format_gemini_request(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Convert ARC reasoning request payload dictionary into Gemini REST format."""
        system_instruction, prompt_text, response_schema = self._split_payload(payload)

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

        if system_instruction:
            req_body["systemInstruction"] = {
                "parts": [{"text": system_instruction}]
            }

        return req_body

    def _prepare(self, payload: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any], Dict[str, str]]:
        api_key = self.api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key or not isinstance(api_key, str) or not api_key.strip():
            raise self._not_sent(
                MissingKeyError("GEMINI_API_KEY environment variable is missing or empty."),
                "AUTH_ERROR", self.model or DEFAULT_GEMINI_MODEL)

        model_name = self.model or os.environ.get("ARC_GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        if not model_name or not isinstance(model_name, str) or not MODEL_NAME_PATTERN.match(model_name.strip()):
            raise self._not_sent(TransportError(
                f"Invalid model identifier: '{model_name}'. Model names must match pattern ^[a-zA-Z0-9.-]+$"
            ), "INVALID_MODEL", str(model_name))

        clean_model = model_name.strip()
        headers = {"Content-Type": "application/json", "x-goog-api-key": api_key.strip()}
        return clean_model, f"/v1beta/models/{clean_model}:generateContent", self._format_gemini_request(payload), headers

    def _read_answer(self, resp_data: Any, http_status: int) -> Tuple[str, Optional[Dict[str, Any]]]:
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
        return generated_text, token_usage


def local_model_name(name: Optional[str] = None) -> str:
    """
    The model to use on this computer: ``name``, or the ARC_LOCAL_MODEL environment variable. There is no default,
    because ARC can't know which models are installed. Raises TransportError for a missing, malformed or cloud name.
    """
    name = (os.environ.get(LOCAL_MODEL_VARIABLE, "") if name is None else name).strip()
    if not name:
        raise TransportError(f"No local model is chosen. Set {LOCAL_MODEL_VARIABLE} to a model that 'ollama list' shows.")
    if not LOCAL_MODEL_PATTERN.fullmatch(name):
        raise TransportError(f"{name!r} is not a model name. Use one that 'ollama list' shows.")
    base, _, tag = name.partition(":")
    if tag.lower() == "cloud" or tag.lower().endswith("-cloud"):
        raise TransportError(f"{name} runs on Ollama's servers, not on this computer, so ARC does not use it.")
    if tag.lower() == "local":  # Ollama's own way to say "not the cloud one", which OllamaTransport always adds
        tag = ""
    return f"{base}:{tag or 'latest'}"


class OllamaTransport(HttpTransport):
    """
    A model that Ollama runs on this computer, over plain HTTP to 127.0.0.1. There is no key and no cost.

    A local address alone does not keep a command on the computer: Ollama forwards the request to its own servers
    when the model is a cloud model. Three things prevent that:
    - A name with a cloud tag is refused here.
    - The request asks for "<model>:local". Ollama 0.18 and later then refuse a model that runs elsewhere, also
      one with a harmless name. The tag is always written out, so older versions, which don't know ":local", see
      a malformed name and refuse it too. (Checked against 0.40.25 and 0.17.5.)
    - An answer that names a remote host is not used. That one can only report the problem, not undo it.

    Limits: ARC can't tell Ollama from another program that listens on this port, so such a program could read the
    request. Its answer would get the same validation as any other. ARC also can't check what Ollama logs.

    Timeouts: loading the model and reading the first prompt can take minutes on an ordinary computer (on one with a
    4 GB graphics card, 43 seconds and 2 minutes). If ARC hangs up during that time, Ollama throws the work away (checked
    with 0.40.26). So the limit is long, warm_up() does the slow part before the first question, and on_wait tells the
    user that ARC still waits. ANSWER_TOKENS bounds the answer itself. Nothing is retried.
    """

    PROVIDER = "ollama"
    KEEP_LOADED = "30m"  # Ollama's default of 5 minutes means a new slow start after every short break
    FIRST_NOTE_SECONDS, NOTE_SECONDS = 5.0, 30.0
    CONTEXT_TOKENS = 8192  # Ollama's default can be 4096, and ARC's own prompt uses a good part of that
    ANSWER_TOKENS = 1024

    def __init__(self, model: Optional[str] = None, port: int = LOCAL_MODEL_PORT, timeout: float = 600.0):
        super().__init__(LOCAL_MODEL_HOST, port, connect_timeout=2.0, read_timeout=timeout, attempt_timeout=timeout,
                         overall_timeout=timeout, backoff_seconds=0.0, max_attempts=1)
        self.model = model
        self.on_wait: Optional[Callable[[str], None]] = None  # is given a line for the user, on another thread
        self._answered = False

    def warm_up(self, payload: Dict[str, Any]) -> None:
        """
        Have Ollama load the model and read ``payload``, a question that is still empty, and wait for that. Ollama
        remembers what it read, so a real question that starts the same is faster too. Raises TransportError.
        """
        _OllamaWarmUp(self.model, self.port, self.attempt_timeout).send(payload)

    def send(self, payload: Dict[str, Any]) -> str:
        done = threading.Event()
        if self.on_wait is not None:
            threading.Thread(target=self._tell_while_waiting, args=(done,), daemon=True).start()
        try:
            answer = super().send(payload)
            self._answered = True
            return answer
        except TransportTimeoutError:
            raise TransportTimeoutError(
                f"{local_model_name(self.model)} did not answer within {self.attempt_timeout / 60:.0f} minutes. Close "
                "programs that use a lot of memory or the graphics card and try again, or use a smaller model.") from None
        finally:
            done.set()

    def _tell_while_waiting(self, done: threading.Event) -> None:
        started, model = time.monotonic(), local_model_name(self.model)
        note = f"Waiting for {model}." + ("" if self._answered else " The first answer after a start can take a few minutes.")
        pause = self.FIRST_NOTE_SECONDS
        while not done.wait(pause):
            self.on_wait(note)
            pause = self.NOTE_SECONDS
            note = f"Still waiting for {model} ({time.monotonic() - started + pause:.0f} seconds)."

    def _create_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def _prepare(self, payload: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any], Dict[str, str]]:
        try:
            model = local_model_name(self.model)
        except TransportError as exc:
            raise self._not_sent(exc, "INVALID_MODEL", str(self.model))
        instructions, prompt, schema = self._split_payload(payload)
        body = {
            "model": f"{model}:local",
            "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": prompt}],
            "stream": False,
            "keep_alive": self.KEEP_LOADED,
            "think": False,
            "format": schema or "json",
            # A request that does not fit must fail. By default, Ollama silently drops the start of it.
            "truncate": False,
            "shift": False,
            "options": {"temperature": 0, "num_ctx": self.CONTEXT_TOKENS, "num_predict": self.ANSWER_TOKENS},
        }
        return model, "/api/chat", body, {"Content-Type": "application/json"}

    def _classify_exception(self, exc: Exception, transmission_started: bool) -> Tuple[TransportError, bool]:
        if isinstance(exc, ConnectionRefusedError):
            return TransportConnectionError("Ollama is not running on this computer. Start it and try again."), False
        return super()._classify_exception(exc, transmission_started)

    def _status_error(self, http_status: int) -> TransportError:
        if http_status == 404:
            return TransportError(
                f"Ollama has no model {local_model_name(self.model)} that runs on this computer. "
                "'ollama list' shows what is installed. ARC does not use cloud models.", http_status=http_status)
        if http_status == 400:
            return TransportError(
                "Ollama did not accept the request (HTTP 400). ARC needs Ollama 0.18 or later and a chat model. A very "
                "long command can also be the cause.",
                http_status=http_status)
        if http_status == 500:
            return TransportError(
                "Ollama could not run the model (HTTP 500). Too little free memory is a common cause. Close other programs "
                "and try again, or use a smaller model.", http_status=http_status)
        return super()._status_error(http_status)

    @staticmethod
    def _refuse_remote(reply: Any, http_status: int) -> None:
        if not isinstance(reply, dict):
            raise TransportError("Ollama's reply was not a JSON object.", http_status=http_status)
        if reply.get("remote_host") or reply.get("remote_model"):
            raise TransportError("Ollama sent this request to a model on another computer. ARC did not use the answer.",
                                 http_status=http_status)

    def _read_answer(self, reply: Any, http_status: int) -> Tuple[str, Optional[Dict[str, Any]]]:
        self._refuse_remote(reply, http_status)
        if reply.get("done") is not True or reply.get("done_reason") != "stop":
            raise TransportError("The local model did not finish its answer.", http_status=http_status)
        message = reply.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise TransportError("The local model gave no answer.", http_status=http_status)
        counts = [n if type(n) is int else None for n in (reply.get("prompt_eval_count"), reply.get("eval_count"))]
        return text, {"prompt_tokens": counts[0], "candidate_tokens": counts[1],
                      "total_tokens": None if None in counts else sum(counts)}


class _OllamaWarmUp(OllamaTransport):
    """
    A question of which only the first token of the answer is asked for, and not used. The options that Ollama loads a
    model with must be those of the real question, or that one would load the model again.
    """

    def send(self, payload: Dict[str, Any]) -> str:
        return HttpTransport.send(self, payload)

    def _prepare(self, payload: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any], Dict[str, str]]:
        model, path, body, headers = super()._prepare(payload)
        del body["format"]
        body["options"]["num_predict"] = 1
        return model, path, body, headers

    def _read_answer(self, reply: Any, http_status: int) -> Tuple[str, Optional[Dict[str, Any]]]:
        self._refuse_remote(reply, http_status)
        return "", None
