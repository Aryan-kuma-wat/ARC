"""
ARC Data Models Layer - Milestone 1C
Pure typed data classes and enums with zero behavioral logic.
"""

from __future__ import annotations
from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional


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


@dataclass
class ActionSpec:
    """Capability specification for registered ARC actions"""
    name: str
    action_class: type
    param_schema: Dict[str, type]
    risk_level: RiskLevel


@dataclass
class ContextResolutionResult:
    """Outcome of resolving contextual references"""
    status: ResolutionStatus
    resolved_entity: Optional[str] = None
    clarification_message: Optional[str] = None
    candidates: List[str] = field(default_factory=list)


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
