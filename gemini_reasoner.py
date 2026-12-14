"""
ARC Gemini Reasoner Component - Milestone 2B.2
Defines the reasoning request construction, transport interaction, and strict proposal validation.
Operates via abstract transport interface with zero direct network or execution engine dependency.
"""

import json
import re
from typing import Dict, Any, List, Optional, Set
from models import Intent, ReasoningProposal, ProposalStatus, ReasoningRequest, Context
from reasoner import BaseReasoner
from action_registry import ActionRegistry
from actions import (
    is_positional_or_relational_window_target,
    is_raw_numeric_window_target,
    is_tab_reference_text,
    validate_app_close_target,
    validate_window_close_target,
)
from reasoning_transport import (
    ReasoningTransport,
    MockTransport,
    GeminiHttpTransport,
    TransportError,
    TransportTimeoutError,
    TransportAuthError,
    TransportRateLimitError,
    TransportPayloadLimitError,
    TransportConnectionError
)


# Maximum plan length for MVP (1 to 5 sequential actions)
MAX_PLAN_LENGTH = 5

# Maximum raw response payload size (64 KB UTF-8)
MAX_RAW_RESPONSE_BYTES = 64 * 1024  # 65536 bytes

# String length limits
MAX_ENTITY_LENGTH = 255
MAX_TEXT_LENGTH = 500

# Canonical supported intent goals in ARC
SUPPORTED_GOALS: Set[str] = {
    "OPEN_APP",
    "OPEN_FILE",
    "OPEN_WEBSITE",
    "OPEN_IN_BROWSER",
    "CREATE_NEW_FILE",
    "CLOSE_APP",
    "FOCUS_WINDOW",
    "MINIMIZE_WINDOW",
    "MAXIMIZE_WINDOW",
    "RESTORE_WINDOW",
    "CLOSE_WINDOW",
    "MOVE_WINDOW",
    "RESIZE_WINDOW",
}

# Strict capability-specific entity requirements, types, and bounds per goal
GOAL_ENTITY_RULES: Dict[str, Dict[str, Any]] = {
    "OPEN_APP": {
        "required": {"target_app"},
        "types": {"target_app": str},
    },
    "OPEN_FILE": {
        "required": {"path_ref"},
        "types": {"path_ref": str},
    },
    "OPEN_WEBSITE": {
        "required": {"website"},
        "types": {"website": str},
    },
    "OPEN_IN_BROWSER": {
        "required": {"website", "browser"},
        "types": {"website": str, "browser": str},
    },
    "CREATE_NEW_FILE": {
        "required": {"target_app"},
        "types": {"target_app": str},
    },
    "CLOSE_APP": {
        "required": {"target_app"},
        "types": {"target_app": str},
    },
    "FOCUS_WINDOW": {
        "required": {"target"},
        "types": {"target": str},
    },
    "MINIMIZE_WINDOW": {
        "required": {"target"},
        "types": {"target": str},
    },
    "MAXIMIZE_WINDOW": {
        "required": {"target"},
        "types": {"target": str},
    },
    "RESTORE_WINDOW": {
        "required": {"target"},
        "types": {"target": str},
    },
    "CLOSE_WINDOW": {
        "required": {"target"},
        "types": {"target": str},
    },
    "MOVE_WINDOW": {
        "required": {"target", "x", "y"},
        "types": {"target": str, "x": int, "y": int},
        "int_bounds": {"x": (-100_000, 100_000), "y": (-100_000, 100_000)},
    },
    "RESIZE_WINDOW": {
        "required": {"target", "width", "height"},
        "types": {"target": str, "width": int, "height": int},
        "int_bounds": {"width": (1, 50_000), "height": (1, 50_000)},
    },
}

ALLOWED_ROOT_KEYS: Set[str] = {
    "status",
    "reasoning_summary",
    "clarification_message",
    "intents",
}

ALLOWED_INTENT_KEYS: Set[str] = {
    "goal",
    "entities",
}

ALLOWED_STATUSES: Set[str] = {
    "PROPOSED",
    "CLARIFICATION_REQUIRED",
    "UNSUPPORTED",
}


def _strip_markdown_fences(text: str) -> str:
    """Remove leading and trailing markdown code fences if present."""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    return stripped


def _has_control_characters(s: str, allow_newlines_tabs: bool = False) -> bool:
    """Check if string contains ASCII control characters."""
    for c in s:
        code = ord(c)
        if code < 32:
            if allow_newlines_tabs and c in ("\t", "\n", "\r"):
                continue
            return True
        if code == 127:
            return True
    return False


def parse_and_validate_proposal(raw_response: str, raw_command: str = "") -> ReasoningProposal:
    """
    Parse a raw JSON response string from an external reasoning model and strictly validate
    structural schema conformance, string constraints, and capability-specific entities.

    Args:
        raw_response: Raw response string from reasoning model.
        raw_command: Original user command for intent attribution.

    Returns:
        ReasoningProposal instance with status PROPOSED, CLARIFICATION_REQUIRED,
        UNSUPPORTED, or INVALID.
    """
    if not isinstance(raw_response, str):
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message="Empty or non-string reasoning response."
        )

    # Check raw byte length (UTF-8) before any processing or parsing
    raw_bytes = raw_response.encode("utf-8", errors="replace")
    if len(raw_bytes) > MAX_RAW_RESPONSE_BYTES:
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message=f"Reasoning response exceeds maximum payload size of {MAX_RAW_RESPONSE_BYTES} bytes."
        )

    if not raw_response.strip():
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message="Empty or non-string reasoning response."
        )

    # 1. Strip markdown fences and parse JSON
    cleaned_json = _strip_markdown_fences(raw_response)
    try:
        data = json.loads(cleaned_json)
    except (json.JSONDecodeError, ValueError) as err:
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message=f"Malformed JSON in reasoning response: {err}"
        )

    # 2. Root structure check
    if not isinstance(data, dict):
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message="Reasoning response root must be a JSON object."
        )

    # 3. Check for unexpected root keys
    extra_root_keys = set(data.keys()) - ALLOWED_ROOT_KEYS
    if extra_root_keys:
        sorted_keys = sorted(extra_root_keys)
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message=f"Unexpected root key(s) in reasoning response: {sorted_keys}"
        )

    # 4. Status validation
    if "status" not in data:
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message="Missing required 'status' key in reasoning response."
        )

    status_str = data["status"]
    if not isinstance(status_str, str) or status_str not in ALLOWED_STATUSES:
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message=(
                f"Invalid status '{status_str}'. Must be one of: "
                f"{sorted(ALLOWED_STATUSES)}"
            )
        )

    # 5. String fields validation (reasoning_summary, clarification_message)
    reasoning_summary = data.get("reasoning_summary")
    if reasoning_summary is not None:
        if not isinstance(reasoning_summary, str):
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message="'reasoning_summary' must be a string."
            )
        if len(reasoning_summary) > MAX_TEXT_LENGTH:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=(
                    f"'reasoning_summary' exceeds maximum length of {MAX_TEXT_LENGTH} characters."
                )
            )
        if _has_control_characters(reasoning_summary, allow_newlines_tabs=True):
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message="'reasoning_summary' contains forbidden control characters."
            )

    clarification_msg = data.get("clarification_message")
    if clarification_msg is not None:
        if not isinstance(clarification_msg, str):
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message="'clarification_message' must be a string."
            )
        if len(clarification_msg) > MAX_TEXT_LENGTH:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=(
                    f"'clarification_message' exceeds maximum length of {MAX_TEXT_LENGTH} characters."
                )
            )
        if _has_control_characters(clarification_msg, allow_newlines_tabs=True):
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message="'clarification_message' contains forbidden control characters."
            )

    # 6. Status-specific semantic rules
    if status_str in ("CLARIFICATION_REQUIRED", "UNSUPPORTED"):
        if not clarification_msg or not clarification_msg.strip():
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=(
                    f"'{status_str}' status requires a non-empty 'clarification_message'."
                )
            )
        if "intents" in data and data["intents"]:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=(
                    f"'{status_str}' status must not contain proposed intents."
                )
            )

        status_enum = (
            ProposalStatus.CLARIFICATION_REQUIRED
            if status_str == "CLARIFICATION_REQUIRED"
            else ProposalStatus.UNSUPPORTED
        )
        return ReasoningProposal(
            status=status_enum,
            proposed_intents=[],
            clarification_message=clarification_msg.strip(),
            reasoning_summary=reasoning_summary
        )

    # 7. PROPOSED status validation
    if "intents" not in data:
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message="'PROPOSED' status requires 'intents' list."
        )

    raw_intents = data["intents"]
    if not isinstance(raw_intents, list):
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message="'intents' must be a list of intent objects."
        )

    if len(raw_intents) == 0:
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message="'PROPOSED' status requires at least one intent."
        )

    if len(raw_intents) > MAX_PLAN_LENGTH:
        return ReasoningProposal(
            status=ProposalStatus.INVALID,
            clarification_message=(
                f"Proposed plan length ({len(raw_intents)}) exceeds maximum limit of {MAX_PLAN_LENGTH}."
            )
        )

    # 8. Per-intent item structural and entity validation
    parsed_intents: List[Intent] = []
    for idx, item in enumerate(raw_intents, start=1):
        if not isinstance(item, dict):
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=f"Intent #{idx} must be a dictionary object."
            )

        # Check for unexpected keys in intent item
        extra_intent_keys = set(item.keys()) - ALLOWED_INTENT_KEYS
        if extra_intent_keys:
            sorted_keys = sorted(extra_intent_keys)
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=f"Intent #{idx} contains unexpected key(s): {sorted_keys}"
            )

        if "goal" not in item:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=f"Intent #{idx} missing required 'goal' key."
            )

        goal = item["goal"]
        if not isinstance(goal, str) or goal not in SUPPORTED_GOALS:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=f"Intent #{idx} specifies unsupported goal '{goal}'."
            )

        if "entities" not in item:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=f"Intent #{idx} missing required 'entities' key."
            )

        entities = item["entities"]
        if not isinstance(entities, dict):
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=f"Intent #{idx} 'entities' must be a dictionary object."
            )

        # Capability-specific entity validation
        rules = GOAL_ENTITY_RULES[goal]
        required_keys = rules["required"]
        types_map = rules.get("types", {})
        int_bounds = rules.get("int_bounds", {})
        actual_keys = set(entities.keys())

        missing_keys = required_keys - actual_keys
        if missing_keys:
            sorted_missing = sorted(missing_keys)
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=(
                    f"Intent #{idx} ('{goal}') missing required entity: {sorted_missing}"
                )
            )

        extra_entity_keys = actual_keys - required_keys
        if extra_entity_keys:
            sorted_extra = sorted(extra_entity_keys)
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message=(
                    f"Intent #{idx} ('{goal}') contains unexpected entity: {sorted_extra}"
                )
            )

        # Validate entity values according to exact parameter schema (str or bounded int)
        clean_entities: Dict[str, Any] = {}
        for entity_key in required_keys:
            val = entities[entity_key]
            expected_type = types_map.get(entity_key, str)

            if expected_type is int:
                if not isinstance(val, int) or isinstance(val, bool):
                    return ReasoningProposal(
                        status=ProposalStatus.INVALID,
                        clarification_message=(
                            f"Intent #{idx} entity '{entity_key}' must be an integer, got {type(val).__name__}."
                        )
                    )
                if entity_key in int_bounds:
                    min_v, max_v = int_bounds[entity_key]
                    if val < min_v or val > max_v:
                        return ReasoningProposal(
                            status=ProposalStatus.INVALID,
                            clarification_message=(
                                f"Intent #{idx} entity '{entity_key}' value {val} out of bounds [{min_v}, {max_v}]."
                            )
                        )
                clean_entities[entity_key] = val
                continue

            if not isinstance(val, str):
                return ReasoningProposal(
                    status=ProposalStatus.INVALID,
                    clarification_message=(
                        f"Intent #{idx} entity '{entity_key}' must be a string, got {type(val).__name__}."
                    )
                )

            stripped_val = val.strip()
            if not stripped_val:
                return ReasoningProposal(
                    status=ProposalStatus.INVALID,
                    clarification_message=(
                        f"Intent #{idx} entity '{entity_key}' cannot be empty or whitespace-only."
                    )
                )

            if len(stripped_val) > MAX_ENTITY_LENGTH:
                return ReasoningProposal(
                    status=ProposalStatus.INVALID,
                    clarification_message=(
                        f"Intent #{idx} entity '{entity_key}' exceeds maximum length of {MAX_ENTITY_LENGTH} characters."
                    )
                )

            if _has_control_characters(val, allow_newlines_tabs=False):
                return ReasoningProposal(
                    status=ProposalStatus.INVALID,
                    clarification_message=(
                        f"Intent #{idx} entity '{entity_key}' contains forbidden control characters."
                    )
                )

            if (
                entity_key in ("target", "target_app")
                and goal in {
                    "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW",
                    "RESTORE_WINDOW", "CLOSE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
                    "CLOSE_APP",
                }
            ):
                if is_raw_numeric_window_target(stripped_val):
                    return ReasoningProposal(
                        status=ProposalStatus.INVALID,
                        clarification_message=(
                            f"Intent #{idx} entity '{entity_key}' cannot be an unverified raw numeric HWND ('{stripped_val}')."
                        )
                    )
                if (
                    is_tab_reference_text(stripped_val)
                    or (" - " not in stripped_val and re.search(r"\btabs?\b", stripped_val.lower()))
                ):
                    return ReasoningProposal(
                        status=ProposalStatus.INVALID,
                        clarification_message=(
                            f"Intent #{idx} ('{goal}') cannot target unsupported browser tab reference '{stripped_val}'."
                        )
                    )
                if is_positional_or_relational_window_target(
                    stripped_val,
                    allow_contextual_demonstrative_window=(goal == "CLOSE_WINDOW"),
                ):
                    return ReasoningProposal(
                        status=ProposalStatus.INVALID,
                        clarification_message=(
                            f"Intent #{idx} ('{goal}') cannot use positional or relational word '{stripped_val}' as a target."
                        )
                    )
                if goal == "CLOSE_APP":
                    ok_app, app_msg = validate_app_close_target(stripped_val)
                    if not ok_app:
                        return ReasoningProposal(
                            status=ProposalStatus.INVALID,
                            clarification_message=f"Intent #{idx} ('CLOSE_APP'): {app_msg}",
                        )

            clean_entities[entity_key] = stripped_val

        # Construct typed Intent
        parsed_intents.append(Intent(
            goal=goal,
            entities=clean_entities,
            raw_command=raw_command
        ))

    return ReasoningProposal(
        status=ProposalStatus.PROPOSED,
        proposed_intents=parsed_intents,
        reasoning_summary=reasoning_summary,
        clarification_message=clarification_msg
    )


def extract_verified_context(context: Optional[Context], raw_command: Optional[str] = None) -> Dict[str, str]:
    """
    Extract confirmed, non-None Category A verified facts from Context,
    applying strict minimization based on the command when provided.
    Strictly excludes Category B metadata (traces, status, goals), Category C history
    (recent_commands), environment variables, file contents, and secrets.
    """
    if not context:
        return {}

    verified: Dict[str, str] = {}
    if context.active_app:
        verified["active_app"] = context.active_app
    if context.last_opened_app:
        verified["last_opened_app"] = context.last_opened_app
    if context.last_opened_browser:
        verified["last_opened_browser"] = context.last_opened_browser
    if context.last_referenced_file:
        verified["last_referenced_file"] = context.last_referenced_file
    if context.last_referenced_website:
        verified["last_referenced_website"] = context.last_referenced_website

    # If raw_command is not supplied, preserve full verified Category A mapping
    if raw_command is None:
        return verified

    cmd_lower = raw_command.lower().strip()
    tokens = set(re.findall(r"\b\w+\b", cmd_lower))

    # Check for anaphoric or contextual triggers
    anaphoric_triggers = {
        "it", "that", "this", "them", "earlier", "previous", "again", "last",
        "file", "document", "folder", "website", "site", "url", "page", "browser",
        "app", "application", "window", "close"
    }

    # If the command has zero anaphoric triggers, and is a simple direct command,
    # transmit empty context (strict minimization)
    has_anaphora = bool(tokens.intersection(anaphoric_triggers))
    if not has_anaphora:
        # Check if command is an abstract goal (e.g. "organize my workspace", "prepare dev environment")
        abstract_triggers = {"workspace", "project", "environment", "dev", "demonstration", "setup", "prepare", "organize"}
        if not tokens.intersection(abstract_triggers):
            # Completely self-contained direct command (e.g., "open chrome", "open vs code") -> transmit no context
            return {}

    # Domain-specific noun precedence
    has_file_noun = bool(tokens.intersection({"file", "document", "folder"}))
    has_web_noun = bool(tokens.intersection({"website", "site", "url", "page", "link"}))
    has_browser_noun = bool(tokens.intersection({"browser"}))
    has_app_noun = bool(tokens.intersection({"app", "application"}))

    filtered: Dict[str, str] = {}

    if has_file_noun and not has_web_noun and not has_browser_noun:
        if "last_referenced_file" in verified:
            filtered["last_referenced_file"] = verified["last_referenced_file"]
        return filtered

    if has_web_noun and not has_file_noun and not has_browser_noun:
        if "last_referenced_website" in verified:
            filtered["last_referenced_website"] = verified["last_referenced_website"]
        return filtered

    if has_browser_noun and not has_file_noun and not has_web_noun:
        if "last_opened_browser" in verified:
            filtered["last_opened_browser"] = verified["last_opened_browser"]
        return filtered

    # Generic or multi-domain relevance fallback
    file_triggers = {"file", "document", "folder", "earlier", "it", "that", "again"}
    if tokens.intersection(file_triggers) and "last_referenced_file" in verified:
        filtered["last_referenced_file"] = verified["last_referenced_file"]

    web_triggers = {"website", "site", "url", "page", "link", "earlier", "it", "that", "again"}
    if tokens.intersection(web_triggers) and "last_referenced_website" in verified:
        filtered["last_referenced_website"] = verified["last_referenced_website"]

    browser_triggers = {"browser", "chrome", "edge", "firefox", "brave", "opera", "close", "it", "that"}
    if tokens.intersection(browser_triggers) and "last_opened_browser" in verified:
        filtered["last_opened_browser"] = verified["last_opened_browser"]

    app_triggers = {"app", "application", "window", "close", "it", "that", "workspace", "environment", "dev", "organize", "setup", "prepare"}
    if tokens.intersection(app_triggers):
        if "active_app" in verified:
            filtered["active_app"] = verified["active_app"]
        if "last_opened_app" in verified:
            filtered["last_opened_app"] = verified["last_opened_app"]

    return filtered


def build_reasoning_prompt(
    request: ReasoningRequest,
    capability_descriptors: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Construct a bounded, structured reasoning payload for the reasoning provider.
    Includes only user goal, minimal verified context facts, and authoritative capabilities.
    Does not transmit history, execution metadata, system environment, or unverified facts.
    """
    raw_command = request.raw_command if request else ""
    context = request.context if request else None
    verified_context = extract_verified_context(context, raw_command=raw_command)

    instructions = (
        "You are ARC's reasoning module, NOT an autonomous agent or execution authority. "
        "You have no direct access to operating system resources and cannot execute actions or shell commands.\n"
        "Your role is strictly to convert the user's high-level goal into a sequence of 1 to 5 structured actions "
        "using ONLY the supported capabilities provided in 'supported_capabilities'.\n"
        "Rules:\n"
        "1. Return ONLY valid JSON matching the schema: "
        "{\"status\": \"PROPOSED\"|\"CLARIFICATION_REQUIRED\"|\"UNSUPPORTED\", "
        "\"reasoning_summary\": \"...\", \"clarification_message\": \"...\", "
        "\"intents\": [{\"goal\": \"...\", \"entities\": {...}}]}.\n"
        "2. Do not include markdown fences or text outside the JSON response.\n"
        "3. Use only the capabilities listed in 'supported_capabilities'. Never invent actions or goals.\n"
        "4. Never invent missing context, assume applications are installed, or fabricate file paths/URLs.\n"
        "5. If the user's goal is ambiguous or missing required parameters, return status 'CLARIFICATION_REQUIRED' "
        "with a clear 'clarification_message'.\n"
        "6. If the requested task is outside the supported capabilities, return status 'UNSUPPORTED' "
        "with an explanation in 'clarification_message'.\n"
        "7. For 'PROPOSED', produce 1 to 5 sequential intents. For 'CLARIFICATION_REQUIRED' or 'UNSUPPORTED', "
        "do not include 'intents'.\n"
        "8. Never output executable shell code, scripts, or commands as a substitute for structured intents."
    )

    return {
        "instructions": instructions,
        "supported_capabilities": capability_descriptors,
        "verified_context": verified_context,
        "user_goal": raw_command
    }


class GeminiReasoner(BaseReasoner):
    """
    Reasoning component interacting with an external reasoning provider via a transport interface.
    Constructs bounded request, sends through transport, and strictly validates the proposal.
    Does not execute actions, access the OS, or modify system state.
    """

    def __init__(
        self,
        transport: Optional[ReasoningTransport] = None,
        action_registry: Optional[ActionRegistry] = None,
        live: bool = False,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
    ):
        """
        Initialize GeminiReasoner with explicit mode selection and transport injection.

        Args:
            transport: Injected ReasoningTransport instance (e.g. MockTransport for testing).
                       Takes precedence over all other mode flags.
            action_registry: ActionRegistry defining supported ARC capabilities.
            live: If True and transport is None, instantiates live GeminiHttpTransport.
                  If False and transport is None, safely defaults to MockTransport.
            model: Optional model identifier override for live transport.
            api_key: Optional API key override for live transport.
        """
        self.action_registry = action_registry or ActionRegistry()

        if transport is not None:
            # Explicitly injected transport takes precedence (offline tests, mocks, etc.)
            self.transport = transport
        elif live:
            # Explicit live mode requested -> instantiate GeminiHttpTransport
            self.transport = GeminiHttpTransport(api_key=api_key, model=model)
        else:
            # Safe default: deterministic, zero-network MockTransport
            self.transport = MockTransport()

    def propose(self, request: ReasoningRequest) -> ReasoningProposal:
        """
        Generate a validated ReasoningProposal from a ReasoningRequest.

        Args:
            request: ReasoningRequest containing user raw_command and context.

        Returns:
            ReasoningProposal containing status, proposed_intents, or clarification message.

        Raises:
            TransportTimeoutError: If the transport request times out.
            TransportError: If a provider or transport failure occurs.
        """
        if not request or not isinstance(request.raw_command, str) or not request.raw_command.strip():
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message="Empty or invalid request provided to Reasoner."
            )

        # 1. Obtain authoritative capability descriptors from ActionRegistry
        capabilities = self.action_registry.get_capability_descriptors()

        # 2. Construct bounded reasoning request payload
        payload = build_reasoning_prompt(request, capabilities)

        # 3. Transmit payload via transport (TransportError / TransportTimeoutError propagate)
        raw_response = self.transport.send(payload)

        # 4. Strictly validate and parse the response (single authoritative validation path)
        return parse_and_validate_proposal(raw_response, raw_command=request.raw_command)
