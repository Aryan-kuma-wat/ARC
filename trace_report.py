"""
ARC Trace Report - Milestone M7

Turns in-memory ``ExecutionTrace`` objects into a human-readable report and a JSON-safe export.

Design rules:
  - Read-only: rendering never mutates a trace and performs no I/O.
  - Honest wording: only ``SUCCESS`` is ever shown as verified. ``NOT_VERIFIED`` reads as
    "attempted, not verified", never as success. "Rejected before execution" is shown only on a
    positive pre-dispatch signal (no step recorded and a Phase-1 failure category); a dispatched
    step that failed reads "EXECUTION FAILED (attempted)", and planned steps after a failure read
    "NOT RUN".
  - Terminal safety: every rendered string has control characters escaped, so untrusted text
    (window titles, paths) cannot inject ANSI/OSC sequences or fake report lines.
  - Export is allowlist-based: only known trace fields are emitted, and step data is reduced to
    JSON primitives (str, int, float, bool, None, and lists/dicts of them). Anything else becomes
    a ``"<TypeName>"`` placeholder, so live objects (resolvers, handles, identities) never leak
    into an export. This is not a secrets scrubber: step data can still contain local paths and
    the command text the user typed.
"""

import math
import time
from typing import Any, Dict, Iterable, List, Optional

from models import ExecutionStatus, ExecutionTrace, FailureCategory, VerificationResult

TRACE_SCHEMA_VERSION = 1
NO_TRACE_MESSAGE = (
    "No execution trace was recorded for the last command (it may have stopped with an error)."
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


# Categories the engine only uses for a plan's first step BEFORE any dispatch (Phase 1 / revalidation).
_PRE_DISPATCH_CATEGORIES = (
    FailureCategory.ACTION_VALIDATION_FAILED, FailureCategory.SAFETY_BLOCKED, FailureCategory.PERMISSION_DENIED,
)


def _clean(value: Any) -> str:
    """Escape control characters (ANSI/OSC sequences, CR, newlines) so untrusted text such as a window
    title cannot rewrite or spoof report lines in a terminal (audit J2)."""
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:  # hostile __str__/__repr__ must not break a report
        text = f"<{type(value).__name__}>"
    out = []
    for ch in text:
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F or code in (0x2028, 0x2029):
            out.append(f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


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


def _not_dispatched(trace: ExecutionTrace) -> bool:
    return getattr(trace, "dispatched", None) is False


def _rejected_before_execution(trace: ExecutionTrace) -> bool:
    """True only on a positive pre-dispatch signal: no step recorded AND a pre-dispatch failure category.
    Every dispatched step is recorded by the engine (audit J1), so any other step-less failure is reported
    as unconfirmed, never as "no action ran"."""
    if _not_dispatched(trace):
        return not trace.action_traces and trace.status in (ExecutionStatus.FAILED, ExecutionStatus.BLOCKED)
    return (
        not trace.action_traces
        and trace.status in (ExecutionStatus.FAILED, ExecutionStatus.BLOCKED)
        and trace.failure_category in _PRE_DISPATCH_CATEGORIES
    )


def _step_label(trace: ExecutionTrace, index: int, verification: Optional[VerificationResult]) -> str:
    if verification is not None:
        return status_label(verification.status)
    is_last = index == len(trace.action_traces) - 1
    if is_last and trace.status == ExecutionStatus.BLOCKED:
        return "BLOCKED (attempted)"
    if is_last and trace.status == ExecutionStatus.FAILED:
        return "EXECUTION FAILED (attempted)"
    return "NO VERIFICATION RECORDED"


def _not_run_actions(trace: ExecutionTrace) -> List[str]:
    """Planned actions after the last recorded step of a trace that did not succeed. The engine stops at
    the first failure, so these never ran."""
    if trace.status == ExecutionStatus.SUCCESS or not trace.action_traces:
        return []
    return [str(a) for a in trace.plan_action_names[len(trace.action_traces):]]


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
            "label": _step_label(trace, i, verification),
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
        "dispatched": False if _not_dispatched(trace) else None,
        "outcome_message": _json_safe(getattr(trace, "outcome_message", None)),
        "rejected_before_execution": _rejected_before_execution(trace),
        "chain_steps": None if _chain_steps(trace) is None else [
            {
                "index": _json_safe(st.get("index")),
                "command": _json_safe(st.get("command")),
                "status": _enum_value(st.get("status")),
                "category": _enum_value(st.get("category")),
                "dispatched": bool(st.get("dispatched")),
                "trace_ids": _json_safe(list(st.get("trace_ids") or [])),
                "label": _chain_step_label(st),
            }
            for st in _chain_steps(trace) if isinstance(st, dict)
        ],
        "not_run_actions": _json_safe(_not_run_actions(trace)),
        "start_time": _json_safe(trace.start_time),
        "end_time": _json_safe(trace.end_time) if trace.end_time else None,
        "duration_seconds": _duration(trace),
        "steps": steps,
    }


def traces_to_export(traces: Iterable[ExecutionTrace]) -> Dict[str, Any]:
    """Envelope for exporting several traces (e.g. every trace a chained command produced)."""
    items = [trace_to_dict(t) for t in traces]
    return {"schema_version": TRACE_SCHEMA_VERSION, "exported_at": time.time(), "traces": items}


def _chain_steps(trace: ExecutionTrace) -> Optional[List[Dict[str, Any]]]:
    steps = getattr(trace, "chain_steps", None)
    return steps if isinstance(steps, list) else None


def _chain_step_label(step: Dict[str, Any]) -> str:
    status = step.get("status")
    if status is None and not step.get("dispatched") and not step.get("trace_ids"):
        return "NOT RUN"
    label = status_label(status)
    if step.get("category") is not None:
        label += f" ({_enum_value(step.get('category'))})"
    if not step.get("dispatched") and status == ExecutionStatus.SUCCESS:
        label = "DONE (ARC state change, no desktop action)"
    return label


def render_chain_trace(trace: ExecutionTrace) -> str:
    steps = _chain_steps(trace) or []
    lines = [f"Chain {_clean(trace.execution_id)} ({len(steps)} steps)"]
    if trace.raw_command:
        lines.append(f"  Command : {_clean(trace.raw_command)}")
    outcome = status_label(trace.status)
    if trace.failure_category is not None:
        outcome += f" ({_enum_value(trace.failure_category)})"
    lines.append(f"  Outcome : {outcome}")
    for step in steps:
        ids = step.get("trace_ids") or []
        ref = f"  [{', '.join(_clean(t) for t in ids)}]" if ids else ""
        lines.append(f"    {step.get('index')}. {_clean(step.get('command'))} : {_chain_step_label(step)}{ref}")
    return "\n".join(lines)


def render_trace(trace: ExecutionTrace) -> str:
    """Human-readable, read-only report of one trace."""
    if _chain_steps(trace) is not None:
        return render_chain_trace(trace)
    lines = [f"Trace {_clean(trace.execution_id)}"]
    if trace.raw_command:
        lines.append(f"  Command : {_clean(trace.raw_command)}")
    if trace.intent_goal:
        lines.append(f"  Intent  : {_clean(trace.intent_goal)}")
    if trace.plan_action_names:
        lines.append(f"  Plan    : {' -> '.join(_clean(a) for a in trace.plan_action_names)}")
    if _not_dispatched(trace):
        outcome = "NOT DISPATCHED"
        if isinstance(trace.status, ExecutionStatus):
            reported = _enum_value(trace.status)
            if trace.failure_category is not None:
                reported += f", {_enum_value(trace.failure_category)}"
            outcome += f" (reported {reported})"
        lines.append(f"  Outcome : {outcome}")
        lines.append("  No desktop action ran: the command never reached the execution engine.")
        message = getattr(trace, "outcome_message", None)
        if message:
            lines.append(f"  ARC said: {_clean(message.strip())[:_MAX_STR]}")
        return "\n".join(lines)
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
        if trace.status == ExecutionStatus.SUCCESS:
            lines.append("  No steps recorded.")
        else:
            lines.append("  No step was recorded; ARC cannot confirm whether any action ran.")
        return "\n".join(lines)
    lines.append("  Steps:")
    for i, step in enumerate(trace.action_traces):
        verification = trace.verification_results[i] if i < len(trace.verification_results) else None
        label = _step_label(trace, i, verification)
        lines.append(f"    {i + 1}. {_clean(step.get('action'))} : {label}")
        if verification is not None:
            if verification.details:
                lines.append(f"       {_clean(verification.details)}")
            if not verification.telemetry_available:
                lines.append("       OS telemetry was unavailable.")
            for cond in verification.matched_conditions:
                lines.append(f"       + {_clean(cond)}")
            for cond in verification.unmatched_conditions:
                lines.append(f"       - {_clean(cond)}")
        else:
            data = step.get("data")
            message = data.get("diagnostic") or data.get("message") if isinstance(data, dict) else None
            if message:
                lines.append(f"       {_clean(message)}")
    for name in _not_run_actions(trace):
        lines.append(f"    -  {_clean(name)} : NOT RUN")
    return "\n".join(lines)


def render_traces(traces: Iterable[ExecutionTrace]) -> str:
    items = list(traces)
    if not items:
        return NO_TRACE_MESSAGE
    return "\n\n".join(render_trace(t) for t in items)
