"""
ARC Trace Report - Milestone M7

Turns in-memory ``ExecutionTrace`` objects into a human-readable report and a JSON-safe export.

Design rules:
  - Read-only: rendering never mutates a trace and performs no I/O.
  - Honest wording: only ``SUCCESS`` is ever shown as verified. ``NOT_VERIFIED`` reads as
    "attempted, not verified", never as success. A trace with no recorded steps that ended in
    FAILED/BLOCKED reads as rejected before execution (no action ran).
  - Export is allowlist-based: only known trace fields are emitted, and step data is reduced to
    JSON primitives (str, int, float, bool, None, and lists/dicts of them). Anything else becomes
    a ``"<TypeName>"`` placeholder, so live objects (resolvers, handles, identities) never leak
    into an export. This is not a secrets scrubber: step data can still contain local paths and
    the command text the user typed.
"""

import math
import time
from typing import Any, Dict, Iterable, List, Optional

from models import ExecutionStatus, ExecutionTrace, VerificationResult

TRACE_SCHEMA_VERSION = 1
NO_TRACE_MESSAGE = (
    "No execution trace was recorded for the last command: it did not reach the execution engine "
    "(it was rejected or handled before planning finished)."
)
_MAX_DEPTH = 4
_MAX_ITEMS = 50
_MAX_STR = 500

STATUS_LABELS = {
    ExecutionStatus.SUCCESS: "VERIFIED",
    ExecutionStatus.NOT_VERIFIED: "ATTEMPTED, NOT VERIFIED",
    ExecutionStatus.PARTIAL: "PARTIAL",
    ExecutionStatus.FAILED: "FAILED",
    ExecutionStatus.BLOCKED: "BLOCKED",
}


def status_label(status: Any) -> str:
    """User-facing label for a status. Unknown values are reported as UNKNOWN, never as success."""
    if isinstance(status, ExecutionStatus):
        return STATUS_LABELS.get(status, "UNKNOWN")
    return "UNKNOWN"


def _enum_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    return getattr(value, "value", None) if hasattr(value, "value") else str(value)


def _json_safe(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value if len(value) <= _MAX_STR else value[:_MAX_STR] + "...[truncated]"
    if depth >= _MAX_DEPTH:
        return f"<{type(value).__name__}>"
    if isinstance(value, (list, tuple)):
        items = [_json_safe(v, depth + 1) for v in list(value)[:_MAX_ITEMS]]
        if len(value) > _MAX_ITEMS:
            items.append(f"...[{len(value) - _MAX_ITEMS} more]")
        return items
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= _MAX_ITEMS:
                out["..."] = f"[{len(value) - _MAX_ITEMS} more]"
                break
            if isinstance(k, str):
                out[k] = _json_safe(v, depth + 1)
        return out
    return f"<{type(value).__name__}>"


def _verification_to_dict(v: VerificationResult) -> Dict[str, Any]:
    return {
        "verified": bool(v.verified) and v.status == ExecutionStatus.SUCCESS,
        "status": _enum_value(v.status),
        "category": _enum_value(v.category),
        "details": _json_safe(v.details),
        "telemetry_available": bool(v.telemetry_available),
        "matched_conditions": _json_safe(list(v.matched_conditions)),
        "unmatched_conditions": _json_safe(list(v.unmatched_conditions)),
    }


def _duration(trace: ExecutionTrace) -> Optional[float]:
    if trace.end_time and trace.start_time and trace.end_time >= trace.start_time:
        return round(trace.end_time - trace.start_time, 3)
    return None


def _rejected_before_execution(trace: ExecutionTrace) -> bool:
    return not trace.action_traces and trace.status in (ExecutionStatus.FAILED, ExecutionStatus.BLOCKED)


def trace_to_dict(trace: ExecutionTrace) -> Dict[str, Any]:
    """JSON-safe export of one trace (allowlisted fields only)."""
    steps: List[Dict[str, Any]] = []
    for i, step in enumerate(trace.action_traces):
        verification = trace.verification_results[i] if i < len(trace.verification_results) else None
        steps.append({
            "index": i + 1,
            "action": _json_safe(step.get("action")),
            "timestamp": _json_safe(step.get("timestamp")),
            "data": _json_safe(step.get("data")),
            "verification": _verification_to_dict(verification) if verification is not None else None,
        })
    return {
        "schema_version": TRACE_SCHEMA_VERSION,
        "execution_id": _json_safe(trace.execution_id),
        "raw_command": _json_safe(trace.raw_command),
        "intent_goal": _json_safe(trace.intent_goal),
        "planned_actions": _json_safe(list(trace.plan_action_names)),
        "status": _enum_value(trace.status),
        "status_label": status_label(trace.status),
        "failure_category": _enum_value(trace.failure_category),
        "rejected_before_execution": _rejected_before_execution(trace),
        "start_time": _json_safe(trace.start_time),
        "end_time": _json_safe(trace.end_time) if trace.end_time else None,
        "duration_seconds": _duration(trace),
        "steps": steps,
    }


def traces_to_export(traces: Iterable[ExecutionTrace]) -> Dict[str, Any]:
    """Envelope for exporting several traces (e.g. every trace a chained command produced)."""
    items = [trace_to_dict(t) for t in traces]
    return {"schema_version": TRACE_SCHEMA_VERSION, "exported_at": time.time(), "traces": items}


def render_trace(trace: ExecutionTrace) -> str:
    """Human-readable, read-only report of one trace."""
    lines = [f"Trace {trace.execution_id}"]
    if trace.raw_command:
        lines.append(f"  Command : {trace.raw_command}")
    if trace.intent_goal:
        lines.append(f"  Intent  : {trace.intent_goal}")
    if trace.plan_action_names:
        lines.append(f"  Plan    : {' -> '.join(str(a) for a in trace.plan_action_names)}")
    outcome = status_label(trace.status)
    if trace.failure_category is not None:
        outcome += f" ({_enum_value(trace.failure_category)})"
    lines.append(f"  Outcome : {outcome}")
    duration = _duration(trace)
    if duration is not None:
        lines.append(f"  Duration: {duration:.3f}s")
    if _rejected_before_execution(trace):
        lines.append("  Rejected before execution: no action ran.")
        return "\n".join(lines)
    if not trace.action_traces:
        lines.append("  No steps recorded.")
        return "\n".join(lines)
    lines.append("  Steps:")
    for i, step in enumerate(trace.action_traces):
        verification = trace.verification_results[i] if i < len(trace.verification_results) else None
        label = status_label(verification.status) if verification is not None else "NO VERIFICATION RECORDED"
        lines.append(f"    {i + 1}. {step.get('action')} : {label}")
        if verification is not None:
            if verification.details:
                lines.append(f"       {verification.details}")
            if not verification.telemetry_available:
                lines.append("       OS telemetry was unavailable.")
            for cond in verification.matched_conditions:
                lines.append(f"       + {cond}")
            for cond in verification.unmatched_conditions:
                lines.append(f"       - {cond}")
    return "\n".join(lines)


def render_traces(traces: Iterable[ExecutionTrace]) -> str:
    items = list(traces)
    if not items:
        return NO_TRACE_MESSAGE
    return "\n\n".join(render_trace(t) for t in items)
