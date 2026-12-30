"""
ARC Activity Report - Milestone M13

The short "What I did" answer after each command, in plain language. ``trace`` still shows the technical report.

Design rules:
  - Read-only. It never changes a trace, an approval or a result, and it decides nothing.
  - What a step was comes from the plan the user approved (``ApprovalMemory``), so it names the real program,
    file, site or window. How it went comes only from the execution trace, never from the engine's wording.
  - Only a dispatched step with status SUCCESS is called done. "Nothing was changed" is added only when the
    trace shows that nothing was dispatched. Anything missing or unknown is reported as unknown.
  - Text ARC did not write is escaped with the same rules as the permission prompt, one line per value.
"""

import re
from dataclasses import replace
from typing import Any, List, Optional, Sequence, Tuple

from models import ExecutionStatus, ExecutionTrace
from app_closer import NOTHING_TO_CLOSE
from permission import (
    DENIED_MESSAGE, ApprovalDecision, PermissionRequest, PlanApprover, PlanStep, UnshowablePlanError, show_text,
)
from trace_report import _chain_steps, _not_dispatched, _rejected_before_execution
from verifier import PAGE_NOT_SEEN

_MAX_REASON = 500
_UNKNOWN = "ARC does not know whether this happened. Please check."
_NOTHING_CHANGED = "Nothing was changed."
# Replies to "start" and "exit", which are not about the desktop at all.
_ARC_STATE_REPLIES = ("Shutting down. Goodbye.", "ARC online. Awaiting commands.", "ARC is already active.")

# The two shapes ArcEngine gives a stopped chain. If they ever change, the message is shown as it is.
_STOPPED_CHAIN_RE = re.compile(
    r"\A\s*\[WARNING\] Chain stopped (?:at|before) step (?P<step>\d+) of \d+\n"
    r"Completed: \d+ actions?\n(?:Failed|Held): (?P<command>.*?)\nReason: (?P<reason>.*?)"
    r"(?=\nAlready done \(|\nNot run: |\Z)",
    re.DOTALL,
)


class ApprovalMemory(PlanApprover):
    """
    Passes every question to the real approver, returns its answer untouched, and remembers approved plans.
    While ``always_ask`` is set, no plan counts as an app or website that the user named exactly.
    """

    def __init__(self, approver: PlanApprover):
        self._approver = approver
        self.always_ask = False
        self.approved: List[PermissionRequest] = []

    def forget(self) -> None:
        """Call before each command, so a report never describes an earlier plan."""
        self.approved = []

    def decide(self, request: PermissionRequest) -> ApprovalDecision:
        if self.always_ask:
            request = replace(request, exact_open=False)
        decision = self._approver.decide(request)
        if decision is ApprovalDecision.APPROVED:
            self.approved.append(request)
        return decision


# ---- wording -------------------------------------------------------------------------------------------


def plain_line(text: Any) -> str:
    """One safe line of a message ARC wrote around text it did not write."""
    line = (text if isinstance(text, str) else str(text)).replace('"', "'")
    if len(line) > _MAX_REASON:
        line = line[:_MAX_REASON] + "..."
    return show_text(line)[1:-1]


def _quote(value: Any) -> str:
    try:
        return show_text(value)
    except UnshowablePlanError:
        return "(text too long to show)"


def _describe(step: PlanStep) -> str:
    """The approved step in a few words. The prompt already showed every detail."""
    if not step.details or step.title.startswith("Do "):
        return step.title
    if [label for label, _ in step.details] == ["From", "To"]:
        return f"{step.title} from {_quote(step.details[0][1])} to {_quote(step.details[1][1])}"
    return f"{step.title} {_quote(step.details[0][1])}"


# Every web step ends like this at best, so it must not read like a problem, and must not claim that the page is there.
PAGE_SENT = "sent to the browser. ARC can't see whether the page opened."


def _outcome(status: Any, dispatched: bool) -> str:
    if not dispatched:
        if status is None:
            return "not run."
        return "no desktop action was needed." if status is ExecutionStatus.SUCCESS else "not done."
    return {
        ExecutionStatus.SUCCESS: "done, and ARC checked that it worked.",
        ExecutionStatus.PARTIAL: "started, but ARC could confirm only part of it.",
        ExecutionStatus.NOT_VERIFIED: "tried, but ARC could not confirm that it worked. Please check.",
        ExecutionStatus.FAILED: "tried, but ARC did not see it work. Please check before trying again.",
        ExecutionStatus.BLOCKED: "stopped while it was being tried. Please check before trying again.",
    }.get(status, _UNKNOWN)


def _recorded_reason(trace: Optional[ExecutionTrace], index: int) -> Optional[str]:
    """Why step ``index`` of an engine trace ended as it did, if the trace says."""
    if trace is None or index >= len(trace.action_traces):
        return None
    if index < len(trace.verification_results):
        result = trace.verification_results[index]
        # From the verifier's own field: the details can quote a window title, which another program chooses.
        sent = result.status is ExecutionStatus.PARTIAL and result.unmatched_conditions == [PAGE_NOT_SEEN]
        return PAGE_SENT if sent else result.details or None
    data = trace.action_traces[index].get("data")
    return (data.get("message") or data.get("diagnostic")) if isinstance(data, dict) else None


# ---- one row per step: (what, status, dispatched, why) -------------------------------------------------

_Row = Tuple[str, Any, bool, Optional[str]]


def _single_plan_rows(trace: ExecutionTrace, approved: Sequence[PermissionRequest], message: str) -> List[_Row]:
    names = trace.plan_action_names
    steps = approved[0].steps if len(approved) == 1 and len(approved[0].steps) == len(names) else None
    rows: List[_Row] = []
    for i, name in enumerate(names):
        what = _describe(steps[i]) if steps else _quote(trace.raw_command) if len(names) == 1 else _quote(name)
        if i >= len(trace.action_traces):
            rows.append((what, None, False, None))
            continue
        last = i == len(trace.action_traces) - 1
        if i < len(trace.verification_results):
            status = trace.verification_results[i].status
        else:  # dispatched, but it failed before ARC could check it
            status = trace.status if last and trace.status is not ExecutionStatus.SUCCESS else "unknown"
        rows.append((what, status, True, _recorded_reason(trace, i) or (message if last else None)))
    return rows


def _chain_rows(chain: ExecutionTrace, traces: Sequence[ExecutionTrace], approved: Sequence[PermissionRequest],
                message: str) -> List[_Row]:
    entries = _chain_steps(chain) or []
    by_id = {t.execution_id: t for t in traces}
    plan = approved[0].steps if approved and len(approved[0].steps) == len(entries) else None
    asked_later = list(approved[1:])
    stopped = _STOPPED_CHAIN_RE.match(message)
    rows: List[_Row] = []
    for number, entry in enumerate(entries, 1):
        step = plan[number - 1] if plan else None
        if step is not None and step.title.startswith("Decided later"):
            # ARC asked again when the chain reached this step. Use that answer only if it is for this step.
            again = next((r for r in asked_later if r.command == entry.get("command")), None)
            if again is not None:
                asked_later.remove(again)
            step = again.steps[0] if again is not None and len(again.steps) == 1 else None
        what = _describe(step) if step is not None else _quote(entry.get("command"))
        own = [by_id[i] for i in entry.get("trace_ids") or [] if i in by_id]
        why = _recorded_reason(own[-1], len(own[-1].action_traces) - 1) if own and own[-1].action_traces else None
        if why is None and stopped and int(stopped["step"]) == number:
            why = stopped["reason"]
        status, dispatched = entry.get("status"), bool(entry.get("dispatched"))
        if not dispatched and status in (ExecutionStatus.PARTIAL, ExecutionStatus.NOT_VERIFIED):
            dispatched = True  # these outcomes exist only after an attempt
        elif not dispatched and status is ExecutionStatus.SUCCESS and any(t.plan_action_names for t in own):
            status, dispatched = "unknown", True  # a planned action with no record of it running
        rows.append((what, status, dispatched, why))
    return rows


def _render(rows: Sequence[_Row]) -> str:
    lines = ["What I did:"]
    rows = [(what, status, dispatched and not (status is ExecutionStatus.FAILED and (why or "").endswith(NOTHING_TO_CLOSE)),
             why) for what, status, dispatched, why in rows]
    for number, (what, status, dispatched, why) in enumerate(rows, 1):
        # The engine's words are about one step. Whether the whole command changed anything is said below.
        if status is ExecutionStatus.PARTIAL and dispatched and why == PAGE_SENT:
            lines.append(f"  {number}. {what}: {PAGE_SENT}")
            continue
        lines.append(f"  {number}. {what}: {_outcome(status, dispatched)}")
        why = "you did not approve this step." if why == DENIED_MESSAGE else (why or "").replace(_NOTHING_CHANGED, "")
        if why.strip() and status is not ExecutionStatus.SUCCESS:
            lines.append(f"       Why: {plain_line(' '.join(why.split()))}")
    if not any(dispatched for _, _, dispatched, _ in rows):
        lines.append(_NOTHING_CHANGED)
    return "\n".join(lines)


def _plain_message(message: str) -> str:
    stopped = _STOPPED_CHAIN_RE.match(message)
    if stopped:
        message = f"Step {stopped['step']}, '{stopped['command']}', cannot run. {stopped['reason']}"
    return "\n".join(plain_line(line) for line in message.strip().splitlines())


def step_rows(traces: Sequence[ExecutionTrace], approved: Sequence[PermissionRequest],
              message: str = "") -> Optional[List[_Row]]:
    """One row per step of a command that reached execution. None if the traces hold no such command."""
    chain = next((t for t in reversed(traces) if _chain_steps(t) is not None), None)
    if chain is not None:
        return _chain_rows(chain, traces, approved, message)
    if len(traces) == 1 and traces[0].action_traces:
        return _single_plan_rows(traces[0], approved, message)
    return None


def what_i_did(traces: Sequence[ExecutionTrace], approved: Sequence[PermissionRequest], message: Any) -> str:
    """The report for one command: its traces, the plans approved for it, and the engine's reply."""
    message = message if isinstance(message, str) else ""
    rows = step_rows(traces, approved, message)
    if rows is not None:
        return _render(rows)
    if len(traces) != 1:
        return f"{_plain_message(message)}\nARC has no complete record of this command, so please check what changed."
    trace = traces[0]
    said = _plain_message(message)
    if _not_dispatched(trace) or _rejected_before_execution(trace) or not trace.plan_action_names:
        return said if _NOTHING_CHANGED in said or said in _ARC_STATE_REPLIES else f"{said}\n{_NOTHING_CHANGED}".lstrip()
    return f"{said}\n{_UNKNOWN}".lstrip()
