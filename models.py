"""
ARC Data Models Layer - Milestone 1C
Pure typed data classes and enums with zero behavioral logic.
"""

from __future__ import annotations
import hashlib
import math
import os
from enum import Enum
from dataclasses import dataclass, field, InitVar
from types import MappingProxyType
from typing import Dict, Any, FrozenSet, List, Optional, Tuple, Mapping
from unittest.mock import Base as _MockBase

# Centralized default reasoning model configuration
DEFAULT_GEMINI_MODEL: str = "gemini-3.5-flash-lite"


class RiskLevel(Enum):
    """Safety classification risk level for actions"""
    LOW = "LOW"         # Safe read-only, search, opening app/website/file
    MEDIUM = "MEDIUM"   # Modifying non-critical files, workspace state change
    HIGH = "HIGH"       # Destructive file ops, process kill/closing apps, system changes


class ExecutionStatus(Enum):
    """Broad execution outcomes beyond simple boolean success"""
    SUCCESS = "SUCCESS"             # Outcome fully executed and verified (success=True)
    FAILED = "FAILED"               # Execution or verification failed (success=False)
    PARTIAL = "PARTIAL"             # Intermediate step completed, full outcome incomplete (success=False)
    BLOCKED = "BLOCKED"             # Prevented by safety policy (success=False)
    NOT_VERIFIED = "NOT_VERIFIED"   # Telemetry unavailable or unverified (success=False)


class FailureCategory(Enum):
    """Structured categories for execution/verification failures"""
    ACTION_VALIDATION_FAILED = "ACTION_VALIDATION_FAILED"
    APP_NOT_FOUND = "APP_NOT_FOUND"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    OBSERVATION_FAILED = "OBSERVATION_FAILED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    SAFETY_BLOCKED = "SAFETY_BLOCKED"
    TIMEOUT = "TIMEOUT"
    REASONING_FAILED = "REASONING_FAILED"
    PERMISSION_DENIED = "PERMISSION_DENIED"  # M10: the user (or no interactive user) did not approve the plan
    UNKNOWN = "UNKNOWN"


class ResolutionStatus(Enum):
    """Status outcomes for contextual pronoun/reference resolution"""
    RESOLVED = "RESOLVED"           # Exactly one candidate found, reference resolved
    AMBIGUOUS = "AMBIGUOUS"         # Multiple candidates found -> prompt for clarification & STOP
    UNAVAILABLE = "UNAVAILABLE"     # Zero candidates found -> prompt & STOP


class ProposalStatus(Enum):
    """Status outcomes for reasoning layer proposals"""
    PROPOSED = "PROPOSED"                       # Valid proposed action sequence generated
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED" # Input ambiguous or missing parameters -> prompt & STOP
    UNSUPPORTED = "UNSUPPORTED"                 # Requested capability not in ActionRegistry -> prompt & STOP
    INVALID = "INVALID"                         # Malformed or invalid request -> error & STOP


@dataclass
class ReasoningRequest:
    """Input payload provided to Reasoner"""
    raw_command: str
    context: Context


@dataclass
class ReasoningProposal:
    """Structured output returned by Reasoner"""
    status: ProposalStatus
    proposed_intents: List[Any] = field(default_factory=list) # List of Intent instances
    clarification_message: Optional[str] = None
    reasoning_summary: Optional[str] = None


@dataclass(frozen=True)
class ActionSpec:
    """Immutable authoritative capability specification for registered ARC actions"""
    name: str
    action_class: type
    param_schema: Mapping[str, type]
    risk_level: RiskLevel
    required_permission: Optional[str] = None
    is_destructive: bool = False
    is_protected: bool = False
    aliases: Tuple[str, ...] = ()

    def __post_init__(self):
        if isinstance(self.param_schema, dict):
            object.__setattr__(self, "param_schema", MappingProxyType(dict(self.param_schema)))
        if isinstance(self.aliases, list):
            object.__setattr__(self, "aliases", tuple(self.aliases))


@dataclass
class ContextResolutionResult:
    """Outcome of resolving contextual references"""
    status: ResolutionStatus
    resolved_entity: Optional[str] = None
    clarification_message: Optional[str] = None
    candidates: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class LastUsedWindow:
    """
    What ARC's last step opened or acted on, so that a later "it" can mean exactly that window. Not an open handle:
    whoever uses it must find the window again and check it. Never sent to a model.
    """
    app: Optional[str] = None                 # the name used to open it
    hwnd: Optional[int] = None                # the window a window step acted on, with its owner at that time
    pid: Optional[int] = None
    process_name: Optional[str] = None
    launched_pids: Tuple[int, ...] = ()       # processes that ARC's launch started
    store_app_id: Optional[str] = None
    windows_before: Optional[FrozenSet[int]] = None  # windows that were there before the launch


@dataclass
class Context:
    """Structured 3-category session execution context for state continuity"""
    # Category A: Verified Contextual Facts (Updated ONLY when verified)
    active_app: Optional[str] = None             # Currently active app (e.g. 'chrome', 'word')
    last_opened_app: Optional[str] = None        # Last verified opened app
    last_opened_browser: Optional[str] = None    # Last verified browser
    last_referenced_file: Optional[str] = None   # Last verified file/folder path
    last_referenced_website: Optional[str] = None# Last verified URL / website

    # Category B: Execution Metadata
    last_intent_goal: Optional[str] = None       # Last executed goal string
    last_execution_status: Optional[ExecutionStatus] = None # Last execution status
    last_trace_id: Optional[str] = None          # Reference to ExecutionTrace ID
    active_app_from_focus: bool = False          # True when active_app was updated by verified FOCUS_WINDOW
    last_used_window: Optional[LastUsedWindow] = None  # None after a step that did not leave one certain window

    # Category C: Bounded History
    recent_commands: List[str] = field(default_factory=list) # Raw command string history


@dataclass
class ExpectedState:
    """Describes target system invariants after an Action executes"""
    process_name: Optional[str] = None          # Expected running process (e.g. 'Code.exe', 'chrome.exe')
    file_path: Optional[str] = None             # Target file/folder path
    url_domain: Optional[str] = None            # Web domain / URL requested
    expect_process_running: bool = True         # True if process should be running, False if closed
    is_intermediate: bool = False               # True if state represents intermediate preparation (PARTIAL)
    description: str = ""                       # Human-readable state description
    window_state: Optional[ExpectedWindowState] = None # Declarative window verification criteria (Gate 5D)
    action_kind: Optional[str] = None           # Outcome mode ('uwp_launch', 'file_open', 'web_open', or None)
    uwp_app_id: Optional[str] = None            # Exact AUMID (without 'uwp:' prefix)
    uwp_package_family: Optional[str] = None    # PackageFamilyName extracted from AUMID
    uwp_display_name: Optional[str] = None      # Observational display name (never fabricated into .exe)
    requires_launch_delta_for_success: bool = False
    expected_title_keywords: Tuple[str, ...] = ()
    baseline_observation: Optional[Dict[str, Any]] = None
    file_change: Optional[Dict[str, Any]] = None  # M11: kind, source, destination, source_identity
    launched_process: Optional[Any] = None  # web_open: the subprocess.Popen that was given the address
    app_close: Optional[Dict[str, Any]] = None  # process, windows asked to close (HWNDs), store


@dataclass
class VerificationResult:
    """Outcome of comparing ExpectedState against Observer telemetry"""
    verified: bool                              # True ONLY if expected invariants matched
    status: ExecutionStatus                     # SUCCESS, FAILED, PARTIAL, BLOCKED, NOT_VERIFIED
    category: Optional[FailureCategory] = None
    details: str = ""
    telemetry_available: bool = True           # False if OS telemetry could not be gathered
    matched_conditions: List[str] = field(default_factory=list)
    unmatched_conditions: List[str] = field(default_factory=list)


@dataclass
class ExecutionTrace:
    """In-memory lifecycle record of a command execution (Decoupled from ExecutionResult)"""
    execution_id: str
    raw_command: str
    intent_goal: Optional[str]
    plan_action_names: List[str]
    start_time: float
    end_time: float = 0.0
    status: ExecutionStatus = ExecutionStatus.NOT_VERIFIED
    failure_category: Optional[FailureCategory] = None
    action_traces: List[Dict[str, Any]] = field(default_factory=list)
    verification_results: List[VerificationResult] = field(default_factory=list)
    # M7.1: False when the command finished without ever reaching ExecutionEngine.execute_plan (rejected
    # or handled earlier, so no desktop action was dispatched); None for engine traces.
    dispatched: Optional[bool] = None
    outcome_message: Optional[str] = None
    # M8: set only on chain summary traces: one dict per planned step (index, command, status, category,
    # dispatched, trace_ids); steps that never ran have status None and dispatched False.
    chain_steps: Optional[List[Dict[str, Any]]] = None


@dataclass
class Intent:
    """Structured representation of parsed user intent"""
    goal: str                                               # e.g., 'open_app', 'open_file', 'create_new_file', 'open_website', 'close_app', 'activate', 'exit', 'open_target'
    entities: Dict[str, Any] = field(default_factory=dict)  # Extracted entities (target, target_app, browser, etc.)
    constraints: Dict[str, Any] = field(default_factory=dict)# Constraints (e.g. {'browser_target': False})
    context: Dict[str, Any] = field(default_factory=dict)    # Context (e.g. {'app': 'word'})
    confidence: float = 1.0                                 # Confidence score (0.0 to 1.0)
    required_actions: List[str] = field(default_factory=list)# List of required action type strings
    raw_command: str = ""                                   # Raw original user command
    match_mode: str = "process"                             # Window target matching mode ('process' or explicit 'title')
    _foreground_binding: InitVar[Optional["EphemeralForegroundIdentity"]] = None

    def __post_init__(self, _foreground_binding: Optional["EphemeralForegroundIdentity"] = None):
        self._foreground_binding: Optional[EphemeralForegroundIdentity] = _foreground_binding

    def __getstate__(self) -> Dict[str, Any]:
        state = dict(self.__dict__)
        state.pop("_foreground_binding", None)
        return state

    def __setstate__(self, state: Dict[str, Any]) -> None:
        self.__dict__.update(state)
        self.__dict__.setdefault("_foreground_binding", None)

    def to_public_dict(self) -> Dict[str, Any]:
        """Serialize public Intent fields, strictly excluding ephemeral OS identity bindings."""
        return {
            "goal": self.goal,
            "entities": dict(self.entities),
            "constraints": dict(self.constraints),
            "context": dict(self.context),
            "confidence": self.confidence,
            "required_actions": list(self.required_actions),
            "raw_command": self.raw_command,
        }

    @property
    def legacy_tuple(self) -> tuple:
        """Backward compatibility tuple (intent_type, entity)"""
        entity = self.entities.get('target') or self.entities.get('target_app') or self.entities.get('browser')
        return (self.goal, entity)

    def __iter__(self):
        """Allow tuple unpacking (goal, entity) for backward compatibility"""
        return iter(self.legacy_tuple)


@dataclass
class Plan:
    """Structured sequence of Actions generated by Planner"""
    intent: Intent
    actions: List[Any] = field(default_factory=list)        # List of Action instances
    is_valid: bool = True
    validation_error: Optional[str] = None


@dataclass
class ExecutionResult:
    """Structured outcome returned by ExecutionEngine"""
    status: ExecutionStatus
    message: str
    failure_category: Optional[FailureCategory] = None
    action_results: List[Dict[str, Any]] = field(default_factory=list)
    observations: List[Dict[str, Any]] = field(default_factory=list)
    verification_results: List[VerificationResult] = field(default_factory=list)
    error: Optional[str] = None
    trace_id: Optional[str] = None

    @property
    def success(self) -> bool:
        """Canonical success boolean: True ONLY when status == ExecutionStatus.SUCCESS"""
        return self.status == ExecutionStatus.SUCCESS


@dataclass
class StepExecutionResult:
    """Structured outcome of a single action step in ARC Engine execution"""
    message: str
    success: bool
    execution_status: Optional[ExecutionStatus] = None
    failure_category: Optional[FailureCategory] = None
    resolution_status: Optional[ResolutionStatus] = None
    proposal_status: Optional[ProposalStatus] = None
    execution_result: Optional["ExecutionResult"] = None  # everything the ExecutionEngine reported, if it ran


# ============================================================================
# Gate 5D: Observable Window & Desktop State Architecture Models (Milestone M5D.1)
# ============================================================================


class AmbiguousWindowError(Exception):
    """
    Raised when multiple desktop windows match a query that requires a unique target.
    Prevents silent first-match selection (Fail-Closed Safety Invariant).
    """
    pass


class WindowDisplayState(Enum):
    """Display and visibility state of a desktop window"""
    NORMAL = "NORMAL"
    MINIMIZED = "MINIMIZED"
    MAXIMIZED = "MAXIMIZED"
    HIDDEN = "HIDDEN"
    UNKNOWN = "UNKNOWN"


DEFAULT_FOREGROUND_OBSERVATION_TTL_SECONDS = 5.0


@dataclass(frozen=True)
class EphemeralForegroundIdentity:
    """
    Single-command ephemeral snapshot of the current desktop foreground window.

    DISTINCT IDENTITY LAYERS:
    - HWND identity (`hwnd`): Transient Win32 window handle; may be destroyed or recycled.
    - PID identity (`pid`): Process ID owning `hwnd` at observation time.
    - Process executable identity (`process_name`): Normalized process basename populated ONLY
      when the resolver supplies trustworthy process-image evidence (never guessed from title).
    - Window title identity (`title`): Caption text at observation time; never equated with process identity.
    - Foreground continuity (`require_still_foreground`): Verifies live foreground matches `(hwnd, pid)`.
    - Observation freshness (`observed_at_monotonic` + `ttl_seconds`): Enforces 5.0s bounded validity.

    SECURITY & FRESHNESS INVARIANTS:
    - Created ONLY from a live read-only query: IWindowResolver.get_foreground_window(), or the one window that
      ContextResolver found again for ARC's last step (then ``require_still_foreground`` is False).
    - NEVER persisted in ContextStore across user turns and NEVER accepted from user/Gemini inputs.
    - Must be revalidated against live IWindowResolver state within ttl_seconds before mutation.
    - Does not provide OS-level atomicity between observation and Win32 dispatch.
    """
    hwnd: int
    pid: int
    title: str
    observed_at_monotonic: float
    process_name: Optional[str] = None
    require_still_foreground: bool = True
    require_process_identity: bool = False
    ttl_seconds: float = DEFAULT_FOREGROUND_OBSERVATION_TTL_SECONDS

    def __post_init__(self):
        if isinstance(self.hwnd, bool) or not isinstance(self.hwnd, int) or self.hwnd <= 0:
            raise ValueError(f"hwnd must be a positive integer, got {self.hwnd!r}")
        if isinstance(self.pid, bool) or not isinstance(self.pid, int) or self.pid <= 0:
            raise ValueError(f"pid must be a positive integer, got {self.pid!r}")
        if not isinstance(self.title, str) or not self.title.strip():
            raise ValueError("title must be a non-empty string")
        if (
            isinstance(self.observed_at_monotonic, bool)
            or not isinstance(self.observed_at_monotonic, (int, float))
            or math.isnan(self.observed_at_monotonic)
            or math.isinf(self.observed_at_monotonic)
            or self.observed_at_monotonic < 0.0
        ):
            raise ValueError(f"observed_at_monotonic must be a non-negative finite number, got {self.observed_at_monotonic!r}")
        if (
            isinstance(self.ttl_seconds, bool)
            or not isinstance(self.ttl_seconds, (int, float))
            or math.isnan(self.ttl_seconds)
            or math.isinf(self.ttl_seconds)
            or self.ttl_seconds <= 0.0
            or self.ttl_seconds > 30.0
        ):
            raise ValueError(f"ttl_seconds must be a finite number in (0, 30.0], got {self.ttl_seconds!r}")
        if self.process_name is not None and (not isinstance(self.process_name, str) or not self.process_name.strip()):
            raise ValueError(f"process_name must be a non-empty str or None, got {self.process_name!r}")
        if not isinstance(self.require_still_foreground, bool):
            raise ValueError(f"require_still_foreground must be bool, got {type(self.require_still_foreground)}")
        if not isinstance(self.require_process_identity, bool):
            raise ValueError(f"require_process_identity must be bool, got {type(self.require_process_identity)}")


def validate_foreground_identity_object(obj: Any) -> Tuple[bool, str]:
    """
    Strictly verify that `obj` is an authentic, structurally complete EphemeralForegroundIdentity instance.

    Rejects SimpleNamespace, dicts, subclasses, partial objects created via __new__,
    bool values in integer slots, non-finite timestamps, and out-of-range TTLs.
    """
    if type(obj) is not EphemeralForegroundIdentity:
        return (
            False,
            f"Foreground identity must be a concrete EphemeralForegroundIdentity instance, got {type(obj).__name__}.",
        )
    sentinel = object()
    required_attrs = (
        "hwnd",
        "pid",
        "title",
        "observed_at_monotonic",
        "process_name",
        "require_still_foreground",
        "require_process_identity",
        "ttl_seconds",
    )
    vals: Dict[str, Any] = {}
    for attr in required_attrs:
        try:
            val = object.__getattribute__(obj, attr)
        except AttributeError:
            val = sentinel
        if val is sentinel:
            return False, f"Malformed EphemeralForegroundIdentity: missing attribute '{attr}'."
        vals[attr] = val

    hwnd = vals["hwnd"]
    pid = vals["pid"]
    title = vals["title"]
    observed = vals["observed_at_monotonic"]
    proc_name = vals["process_name"]
    req_fg = vals["require_still_foreground"]
    req_proc = vals["require_process_identity"]
    ttl = vals["ttl_seconds"]

    if isinstance(hwnd, bool) or not isinstance(hwnd, int) or hwnd <= 0:
        return False, f"Invalid EphemeralForegroundIdentity.hwnd: {hwnd!r}."
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False, f"Invalid EphemeralForegroundIdentity.pid: {pid!r}."
    if not isinstance(title, str) or not title.strip():
        return False, "Invalid EphemeralForegroundIdentity.title: must be a non-empty string."
    if proc_name is not None and (not isinstance(proc_name, str) or not proc_name.strip()):
        return False, f"Invalid EphemeralForegroundIdentity.process_name: {proc_name!r}."
    if (
        isinstance(observed, bool)
        or not isinstance(observed, (int, float))
        or math.isnan(observed)
        or math.isinf(observed)
        or observed < 0.0
    ):
        return False, f"Invalid EphemeralForegroundIdentity.observed_at_monotonic: {observed!r}."
    if (
        isinstance(ttl, bool)
        or not isinstance(ttl, (int, float))
        or math.isnan(ttl)
        or math.isinf(ttl)
        or ttl <= 0.0
        or ttl > 30.0
    ):
        return False, f"Invalid EphemeralForegroundIdentity.ttl_seconds: {ttl!r}."
    if not isinstance(req_fg, bool):
        return False, f"Invalid EphemeralForegroundIdentity.require_still_foreground: {req_fg!r}."
    if not isinstance(req_proc, bool):
        return False, f"Invalid EphemeralForegroundIdentity.require_process_identity: {req_proc!r}."
    return True, "Valid EphemeralForegroundIdentity."


@dataclass(frozen=True)
class WindowInfo:
    """
    Immutable observational snapshot of a desktop window at inspection time.

    IMPORTANT SAFETY & TRANSIENCE INVARIANTS:
    - HWND values are transient OS handles and may become invalid at any moment if the window closes.
    - HWND values may be reused by the OS for new, completely unrelated windows after closure.
    - PID values may also be recycled by the operating system after process termination.
    - WindowInfo represents observational state only, not an active or persistent handle.
    - Window identity must be explicitly revalidated before any future state transition.
    - Ambiguous window matching must never silently select the first match.
    """
    hwnd: int
    pid: int
    title: str
    class_name: str
    is_visible: bool
    is_responsive: bool
    display_state: WindowDisplayState
    is_foreground: bool
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    process_name: Optional[str] = None

    def __post_init__(self):
        if not isinstance(self.hwnd, int) or self.hwnd <= 0:
            raise ValueError(f"hwnd must be a positive integer, got {self.hwnd!r}")
        if not isinstance(self.pid, int) or self.pid < 0:
            raise ValueError(f"pid must be a non-negative integer, got {self.pid!r}")
        if not isinstance(self.title, str):
            raise ValueError(f"title must be a str, got {type(self.title)}")
        if not isinstance(self.class_name, str):
            raise ValueError(f"class_name must be a str, got {type(self.class_name)}")
        if self.process_name is not None and not isinstance(self.process_name, str):
            raise ValueError(f"process_name must be a str or None, got {type(self.process_name)}")
        if not isinstance(self.is_visible, bool):
            raise ValueError(f"is_visible must be a bool, got {type(self.is_visible)}")
        if not isinstance(self.is_responsive, bool):
            raise ValueError(f"is_responsive must be a bool, got {type(self.is_responsive)}")
        if not isinstance(self.display_state, WindowDisplayState):
            raise ValueError(f"display_state must be a WindowDisplayState enum, got {self.display_state!r}")
        if not isinstance(self.is_foreground, bool):
            raise ValueError(f"is_foreground must be a bool, got {type(self.is_foreground)}")
        if self.x is not None and (not isinstance(self.x, int) or isinstance(self.x, bool)):
            raise ValueError(f"x must be an integer or None, got {type(self.x)}")
        if self.y is not None and (not isinstance(self.y, int) or isinstance(self.y, bool)):
            raise ValueError(f"y must be an integer or None, got {type(self.y)}")
        if self.width is not None:
            if not isinstance(self.width, int) or isinstance(self.width, bool) or self.width <= 0:
                raise ValueError(f"width must be a positive integer, got {self.width!r}")
            if self.width > 50_000:
                raise ValueError(f"width exceeds maximum supported dimension (50000), got {self.width}")
        if self.height is not None:
            if not isinstance(self.height, int) or isinstance(self.height, bool) or self.height <= 0:
                raise ValueError(f"height must be a positive integer, got {self.height!r}")
            if self.height > 50_000:
                raise ValueError(f"height exceeds maximum supported dimension (50000), got {self.height}")

        # Cross-field semantic validation (R-2)
        if self.display_state == WindowDisplayState.HIDDEN and self.is_visible:
            raise ValueError("display_state HIDDEN is incompatible with is_visible=True")
        if not self.is_visible and self.is_foreground:
            raise ValueError("Invisible window (is_visible=False) cannot hold foreground focus (is_foreground=True)")
        if self.display_state == WindowDisplayState.MINIMIZED and self.is_foreground:
            raise ValueError("Minimized window (display_state=MINIMIZED) cannot hold foreground focus (is_foreground=True)")


@dataclass
class WindowState:
    """
    Observational snapshot of windows associated with an application or process.

    Represents transient desktop observation at a specific point in time.
    Cached WindowState is observational only and must not be used as execution authority.
    """
    process_name: Optional[str] = None
    pid: Optional[int] = None
    windows: List[WindowInfo] = field(default_factory=list)
    active_window: Optional[WindowInfo] = None

    def __post_init__(self):
        if self.process_name is not None and not isinstance(self.process_name, str):
            raise ValueError(f"process_name must be a string or None, got {type(self.process_name)}")
        if self.pid is not None and (not isinstance(self.pid, int) or self.pid < 0):
            raise ValueError(f"pid must be a non-negative int or None, got {self.pid!r}")
        if not isinstance(self.windows, list):
            raise ValueError(f"windows must be a list, got {type(self.windows)}")
        for idx, w in enumerate(self.windows):
            if not isinstance(w, WindowInfo):
                raise ValueError(f"windows[{idx}] must be a WindowInfo instance, got {type(w)}")
        if self.active_window is not None and not isinstance(self.active_window, WindowInfo):
            raise ValueError(f"active_window must be a WindowInfo instance or None, got {type(self.active_window)}")

    @property
    def window_count(self) -> int:
        """Total number of observed windows."""
        return len(self.windows)

    @property
    def visible_windows(self) -> List[WindowInfo]:
        """Subset of observed windows that are currently visible."""
        return [w for w in self.windows if w.is_visible]

    @property
    def responsive_windows(self) -> List[WindowInfo]:
        """Subset of observed windows whose message queue is responsive."""
        return [w for w in self.windows if w.is_responsive]

    def find_windows_by_title_substring(self, substring: str, case_sensitive: bool = False) -> List[WindowInfo]:
        """
        Find all observed windows whose title contains substring.
        """
        if not isinstance(substring, str):
            raise ValueError(f"substring must be a str, got {type(substring)}")
        if not substring.strip():
            raise ValueError("substring must be a non-empty string")
        target = substring if case_sensitive else substring.lower()
        results = []
        for w in self.windows:
            title = w.title if case_sensitive else w.title.lower()
            if target in title:
                results.append(w)
        return results

    def get_unique_window_by_title(self, substring: str, case_sensitive: bool = False) -> Optional[WindowInfo]:
        """
        Return exactly one window matching title substring.
        Raises AmbiguousWindowError if multiple windows match (fail-closed; never pick first match).
        Returns None if zero windows match.
        """
        matches = self.find_windows_by_title_substring(substring, case_sensitive=case_sensitive)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            hwnds = [m.hwnd for m in matches]
            raise AmbiguousWindowError(
                f"Ambiguous window resolution: {len(matches)} windows match '{substring}'. "
                f"Matching HWNDs: {hwnds}"
            )
        return None


@dataclass
class ExpectedWindowState:
    """
    Declarative verification criteria for observing expected window convergence.

    Validates that:
    - At least one of target_app, expected_title_contains, or target_hwnd is specified.
    - timeout_seconds is non-negative, finite, and bounded (<= 60.0s).
    """
    target_app: Optional[str] = None
    expected_title_contains: Optional[str] = None
    target_hwnd: Optional[int] = None
    require_visible: bool = True
    require_responsive: bool = True
    require_foreground: bool = False
    expected_display_state: Optional[WindowDisplayState] = None
    expect_closed: bool = False
    expected_x: Optional[int] = None
    expected_y: Optional[int] = None
    expected_width: Optional[int] = None
    expected_height: Optional[int] = None
    timeout_seconds: float = 3.0

    def __post_init__(self):
        if not self.target_app and not self.expected_title_contains and self.target_hwnd is None:
            raise ValueError(
                "ExpectedWindowState requires at least one of target_app, expected_title_contains, or target_hwnd"
            )

        if self.target_hwnd is not None:
            if not isinstance(self.target_hwnd, int) or self.target_hwnd <= 0:
                raise ValueError(f"target_hwnd must be a positive integer, got {self.target_hwnd!r}")

        if self.target_app is not None:
            if not isinstance(self.target_app, str) or not self.target_app.strip():
                raise ValueError("target_app must be a non-empty string if provided")
            self.target_app = self.target_app.strip()

        if self.expected_title_contains is not None:
            if not isinstance(self.expected_title_contains, str) or not self.expected_title_contains.strip():
                raise ValueError("expected_title_contains must be a non-empty string if provided")
            self.expected_title_contains = self.expected_title_contains.strip()

        if not isinstance(self.require_visible, bool):
            raise ValueError(f"require_visible must be a bool, got {type(self.require_visible)}")
        if not isinstance(self.require_responsive, bool):
            raise ValueError(f"require_responsive must be a bool, got {type(self.require_responsive)}")
        if not isinstance(self.require_foreground, bool):
            raise ValueError(f"require_foreground must be a bool, got {type(self.require_foreground)}")
        if not isinstance(self.expect_closed, bool):
            raise ValueError(f"expect_closed must be a bool, got {type(self.expect_closed)}")

        if (self.expected_x is not None and self.expected_y is None) or (self.expected_x is None and self.expected_y is not None):
            raise ValueError("Both expected_x and expected_y must be specified together for position verification")

        if self.expected_x is not None:
            if not isinstance(self.expected_x, int) or isinstance(self.expected_x, bool):
                raise ValueError(f"expected_x must be an integer, got {type(self.expected_x)}")
            if abs(self.expected_x) > 100_000:
                raise ValueError(f"expected_x must be within bounded virtual desktop coordinates (|x| <= 100000), got {self.expected_x}")

        if self.expected_y is not None:
            if not isinstance(self.expected_y, int) or isinstance(self.expected_y, bool):
                raise ValueError(f"expected_y must be an integer, got {type(self.expected_y)}")
            if abs(self.expected_y) > 100_000:
                raise ValueError(f"expected_y must be within bounded virtual desktop coordinates (|y| <= 100000), got {self.expected_y}")

        if (self.expected_width is not None and self.expected_height is None) or (self.expected_width is None and self.expected_height is not None):
            raise ValueError("Both expected_width and expected_height must be specified together for dimension verification")

        if self.expected_width is not None:
            if not isinstance(self.expected_width, int) or isinstance(self.expected_width, bool):
                raise ValueError(f"expected_width must be an integer, got {type(self.expected_width)}")
            if self.expected_width <= 0:
                raise ValueError(f"expected_width must be a positive integer, got {self.expected_width}")
            if self.expected_width > 50_000:
                raise ValueError(f"expected_width exceeds maximum supported dimension (50000), got {self.expected_width}")

        if self.expected_height is not None:
            if not isinstance(self.expected_height, int) or isinstance(self.expected_height, bool):
                raise ValueError(f"expected_height must be an integer, got {type(self.expected_height)}")
            if self.expected_height <= 0:
                raise ValueError(f"expected_height must be a positive integer, got {self.expected_height}")
            if self.expected_height > 50_000:
                raise ValueError(f"expected_height exceeds maximum supported dimension (50000), got {self.expected_height}")

        if self.expected_display_state is not None and not isinstance(self.expected_display_state, WindowDisplayState):
            raise ValueError(
                f"expected_display_state must be a WindowDisplayState, got {self.expected_display_state!r}"
            )

        # Timeout validation: strictly non-negative, finite, and bounded
        if not isinstance(self.timeout_seconds, (int, float)):
            raise ValueError(f"timeout_seconds must be a numeric value, got {type(self.timeout_seconds)}")
        if math.isnan(self.timeout_seconds) or math.isinf(self.timeout_seconds):
            raise ValueError("timeout_seconds must be a finite number")
        if self.timeout_seconds < 0.0:
            raise ValueError(f"timeout_seconds must be non-negative, got {self.timeout_seconds}")
        if self.timeout_seconds > 60.0:
            raise ValueError(f"timeout_seconds must be bounded (<= 60.0s), got {self.timeout_seconds}")
        self.timeout_seconds = float(self.timeout_seconds)


# ---------------------------------------------------------------------------
# M6.3.17 (HIGH 1 & MEDIUM 2): Immutable Semantic Snapshots & Executable Identity
# ---------------------------------------------------------------------------

def freeze_semantic_value(value: Any, _depth: int = 0) -> Any:
    """
    Recursively convert supported semantic values into immutable, hashable structures.
    Rejects arbitrary mutable custom objects and excessive nesting rather than relying
    on mutable object repr().
    """
    if _depth > 32:
        raise ValueError("Semantic value nesting exceeds maximum snapshot depth (32).")
    if value is None or isinstance(value, (bool, int, str, bytes)):
        return (type(value).__name__, value)
    if isinstance(value, float):
        if math.isnan(value):
            return ("float_nan",)
        return ("float", value)
    if isinstance(value, Enum):
        return ("__enum__", type(value).__qualname__, freeze_semantic_value(value.value, _depth + 1))
    if isinstance(value, ExecutableIdentity):
        return (
            "__exec_identity__",
            value.canonical_path,
            value.exists_on_disk,
            value.st_dev,
            value.st_ino,
            value.st_size,
            value.st_mtime_ns,
            value.sha256,
        )
    if isinstance(value, EphemeralForegroundIdentity):
        sentinel = object()
        fg_tuple = []
        for attr in (
            "hwnd",
            "pid",
            "title",
            "process_name",
            "observed_at_monotonic",
            "ttl_seconds",
            "require_still_foreground",
            "require_process_identity",
        ):
            try:
                raw_field = getattr(value, attr, sentinel)
            except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
                fg_tuple.append((attr, f"__err__:{type(exc).__name__}"))
            else:
                if raw_field is sentinel:
                    fg_tuple.append((attr, "__missing__"))
                elif raw_field is None or isinstance(raw_field, (bool, int, float, str)):
                    fg_tuple.append((attr, freeze_semantic_value(raw_field, _depth + 1)))
                else:
                    raise TypeError(
                        f"Unsupported nested object '{type(raw_field).__qualname__}' in EphemeralForegroundIdentity.{attr}."
                    )
        return ("__fg_identity__", type(value).__qualname__, id(value), tuple(fg_tuple))
    if isinstance(value, Mapping):
        items = tuple(
            sorted(
                (
                    (freeze_semantic_value(k, _depth + 1), freeze_semantic_value(v, _depth + 1))
                    for k, v in value.items()
                ),
                key=lambda item: repr(item[0]),
            )
        )
        return ("__mapping__", items)
    if isinstance(value, list):
        return ("__list__", tuple(freeze_semantic_value(x, _depth + 1) for x in value))
    if isinstance(value, tuple):
        return ("__tuple__", tuple(freeze_semantic_value(x, _depth + 1) for x in value))
    if isinstance(value, (set, frozenset)):
        return (
            "__set__",
            tuple(sorted((freeze_semantic_value(x, _depth + 1) for x in value), key=repr)),
        )
    raise TypeError(
        f"Unsupported non-semantic object type '{type(value).__qualname__}' in immutable snapshot."
    )


@dataclass(frozen=True)
class ExecutableIdentity:
    """
    M6.3.17 (MEDIUM 2): Immutable on-disk executable identity binding.
    Binds a canonicalized executable path to its filesystem metadata and SHA-256 digest
    whenever the resolved executable is present on disk.
    """
    canonical_path: str
    exists_on_disk: bool = False
    st_dev: Optional[int] = None
    st_ino: Optional[int] = None
    st_size: Optional[int] = None
    st_mtime_ns: Optional[int] = None
    sha256: Optional[str] = None

    def matches(self, other: "ExecutableIdentity") -> bool:
        if not isinstance(other, ExecutableIdentity):
            return False
        if self.canonical_path != other.canonical_path:
            return False
        if self.exists_on_disk != other.exists_on_disk:
            return False
        if not self.exists_on_disk:
            return True
        return (
            self.st_dev == other.st_dev
            and self.st_ino == other.st_ino
            and self.st_size == other.st_size
            and self.st_mtime_ns == other.st_mtime_ns
            and self.sha256 == other.sha256
        )


def compute_executable_identity(path: str) -> ExecutableIdentity:
    """Compute canonical path and on-disk file identity (dev/inode/size/mtime_ns/sha256)."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Executable path must be a non-empty string.")
    real_path = os.path.realpath(os.path.abspath(path.strip()))
    canonical = os.path.normcase(real_path)
    if not os.path.isfile(real_path):
        return ExecutableIdentity(canonical_path=canonical, exists_on_disk=False)

    stat_res = os.stat(real_path)
    hasher = hashlib.sha256()
    with open(real_path, "rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return ExecutableIdentity(
        canonical_path=canonical,
        exists_on_disk=True,
        st_dev=int(stat_res.st_dev),
        st_ino=int(stat_res.st_ino),
        st_size=int(stat_res.st_size),
        st_mtime_ns=int(stat_res.st_mtime_ns),
        sha256=hasher.hexdigest(),
    )


@dataclass(frozen=True)
class SemanticIntentSnapshot:
    """M6.3.17 (HIGH 1): Immutable deep snapshot of Intent semantic state."""
    intent_id: int
    intent_type: str
    goal: str
    entities: Any
    constraints: Any
    context: Any
    required_actions: Tuple[str, ...]
    raw_command: str
    foreground_binding_snapshot: Any
    match_mode: str = "process"

    @classmethod
    def from_intent(cls, intent: "Intent") -> "SemanticIntentSnapshot":
        fg_binding = getattr(intent, "_foreground_binding", None)
        return cls(
            intent_id=id(intent),
            intent_type=type(intent).__qualname__,
            goal=getattr(intent, "goal", ""),
            entities=freeze_semantic_value(getattr(intent, "entities", {})),
            constraints=freeze_semantic_value(getattr(intent, "constraints", {})),
            context=freeze_semantic_value(getattr(intent, "context", {})),
            required_actions=tuple(str(x) for x in (getattr(intent, "required_actions", None) or ())),
            raw_command=str(getattr(intent, "raw_command", "") or ""),
            foreground_binding_snapshot=freeze_semantic_value(fg_binding),
            match_mode=str(getattr(intent, "match_mode", "process") or "process"),
        )


_ACTION_SEMANTIC_FIELDS: Tuple[str, ...] = (
    "app_name",
    "target_app",
    "target",
    "path_ref",
    "resolved_path",
    "website_ref",
    "browser_name",
    "url",
    "browser_path",
    "x",
    "y",
    "width",
    "height",
    "resolved_hwnd",
    "validated_pid",
    "validated_title",
    "validated_process_name",
    "foreground_identity",
    "_initial_foreground_identity",
    "_match_mode",
    "_constructed_match_mode",
    "_constructed_app_name",
    "_constructed_resolved_path",
    "_constructed_exec_identity",
    "_constructed_path_ref",
    "_constructed_website_ref",
    "_constructed_browser_name",
    "_constructed_url",
    "_constructed_browser_path",
    "_constructed_target_app",
    "_constructed_target",
    "_constructed_x",
    "_constructed_y",
    "_constructed_width",
    "_constructed_height",
    "source_path",
    "destination_path",
    "_source_identity",
    "_parent_identity",
    "_constructed_params",
    "_validation_seal",
)

_ACTION_DEPENDENCY_FIELDS: Tuple[str, ...] = (
    "executor",
    "app_closer",
    "window_resolver",
    "app_resolver",
    "file_resolver",
    "web_resolver",
    "approved_folders",
)


def _freeze_dependency_binding(dep: Any) -> Tuple[Optional[int], Optional[str], Any]:
    """Capture dependency identity, exact class, and trusted-root configuration without invoking properties."""
    if dep is None:
        return (None, None, None)
    dep_type = type(dep).__qualname__
    roots_snapshot: Any = None
    try:
        dep_dict = object.__getattribute__(dep, "__dict__")
    except AttributeError:
        dep_dict = None
    if isinstance(dep_dict, dict) and "_trusted_roots" in dep_dict:
        raw_roots = dep_dict.get("_trusted_roots")
        if raw_roots is None:
            roots_snapshot = None
        elif isinstance(raw_roots, (tuple, list)):
            roots_snapshot = tuple(str(r) for r in raw_roots)
        else:
            roots_snapshot = ("__invalid_roots__", type(raw_roots).__qualname__)
    return (id(dep), dep_type, roots_snapshot)


@dataclass(frozen=True)
class SemanticActionSnapshot:
    """M6.3.17 / M6.3.18: Immutable deep snapshot of Action parameters, semantic fields, risk, and dependencies."""
    action_id: int
    action_type: str
    action_name: str
    risk_level: Any
    parameters: Any
    semantic_fields: Tuple[Tuple[str, Any], ...]
    dependency_bindings: Tuple[Tuple[str, Tuple[Optional[int], Optional[str], Any]], ...]

    @classmethod
    def from_action(cls, action: Any) -> "SemanticActionSnapshot":
        extracted: List[Tuple[str, Any]] = []
        sentinel = object()
        is_mock_action = isinstance(action, _MockBase)
        act_dict = object.__getattribute__(action, "__dict__") if is_mock_action else None
        for attr in _ACTION_SEMANTIC_FIELDS:
            if is_mock_action:
                val = act_dict.get(attr, sentinel) if isinstance(act_dict, dict) else sentinel
            else:
                val = getattr(action, attr, sentinel)
            if val is not sentinel:
                extracted.append((attr, freeze_semantic_value(val)))
        dep_bindings: List[Tuple[str, Tuple[Optional[int], Optional[str], Any]]] = []
        for dep_attr in _ACTION_DEPENDENCY_FIELDS:
            if is_mock_action:
                dep_val = act_dict.get(dep_attr, sentinel) if isinstance(act_dict, dict) else sentinel
            else:
                dep_val = getattr(action, dep_attr, sentinel)
            if dep_val is not sentinel:
                dep_bindings.append((dep_attr, _freeze_dependency_binding(dep_val)))
        raw_risk = getattr(action, "risk_level", sentinel)
        if raw_risk is sentinel:
            frozen_risk: Any = ("__missing__",)
        elif is_mock_action and isinstance(raw_risk, _MockBase):
            frozen_risk = ("__mock_risk__", id(raw_risk), type(raw_risk).__qualname__)
        else:
            frozen_risk = freeze_semantic_value(raw_risk)
        return cls(
            action_id=id(action),
            action_type=type(action).__qualname__,
            action_name=str(getattr(action, "name", "") or ""),
            risk_level=frozen_risk,
            parameters=freeze_semantic_value(getattr(action, "parameters", None)),
            semantic_fields=tuple(extracted),
            dependency_bindings=tuple(dep_bindings),
        )

