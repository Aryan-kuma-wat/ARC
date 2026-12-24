"""
ARC recovery - Milestone M16

When a command of several steps stops partway, this works out which steps are left and can safely be offered again.
arc.py then says so, and the user can type "continue".

Design rules:
  - It only builds a command. That command takes the usual path: every step is planned and checked again, and ARC
    always shows the plan and asks. Nothing continues by itself.
  - A step that may have done something is never offered again, because doing it twice could be harmful. A step that
    ARC refused before it did anything is.
  - No offer if the user said no, if a safety rule stopped the command, or if ARC cannot tell what happened.
  - Only steps that name what they act on are offered. "close it" would lose the step it referred to. Closing is
    never offered, because it can lose work and the step before it did not go as planned.
"""

import re
from dataclasses import dataclass
from typing import Any, Optional, Sequence, Tuple

from chain_parser import ChainParser
from context_resolver import ContextResolver
from models import ExecutionStatus, ExecutionTrace, FailureCategory

_GOALS = frozenset({
    "OPEN_APP", "OPEN_TARGET", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER", "WEB_SEARCH", "CREATE_FOLDER",
    "MOVE_FILE", "COPY_FILE", "RENAME_FILE", "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW", "RESTORE_WINDOW",
    "MOVE_WINDOW", "RESIZE_WINDOW",
})
# Anything that can point back at an earlier step: every word and phrase that ContextResolver reads that way, anywhere
# in the step, and more. They also occur in names, and then ARC just makes no offer.
_POINTS_BACK = re.compile(
    r"\b(?:" + "|".join(re.escape(p) for p in ContextResolver.PRONOUNS + ContextResolver.CONTEXTUAL_PHRASES) + r"|"
    r"the(?!\s+(?:web|internet)\b)|my|i|its|these|those|they|one|ones|same|again|there|here|last|latest|previous|"
    r"previously|recent|recently|earlier|current|active|other|another|first|second|yesterday|today|doc|page|tool|"
    r"folder(?!\s+(?:called|named)\b)|directory(?!\s+(?:called|named)\b))\b", re.IGNORECASE)
_WENT_ON = (ExecutionStatus.SUCCESS, ExecutionStatus.PARTIAL)
_NO_OFFER = (FailureCategory.PERMISSION_DENIED, FailureCategory.SAFETY_BLOCKED)


@dataclass(frozen=True)
class StepsLeft:
    command: str       # the steps that are left, as one command
    count: int
    stopped_at: int    # number of the step that did not work, counted from 1
    left_out: bool     # that step may have done something, so it is not in ``command``


def steps_left(traces: Sequence[ExecutionTrace], intent_parser: Any) -> Optional[StepsLeft]:
    """What "continue" may offer after a command with these traces, or None."""
    chains = [t for t in traces if isinstance(t.chain_steps, list)]
    if len(chains) != 1:
        return None
    entries = chains[0].chain_steps
    stop = next((i for i, e in enumerate(entries) if e["status"] not in _WENT_ON), None)
    if stop is None:
        return None
    stopped = entries[stop]
    # Status None: ARC held the step on purpose, or was told to exit.
    if stopped["status"] not in (ExecutionStatus.FAILED, ExecutionStatus.NOT_VERIFIED) or stopped["category"] in _NO_OFFER:
        return None
    if any(e["status"] is not None or e["dispatched"] for e in entries[stop + 1:]):
        return None
    left_out = bool(stopped["dispatched"]) or stopped["status"] is ExecutionStatus.NOT_VERIFIED
    steps: Tuple[str, ...] = tuple(e["command"] for e in entries[stop + left_out:])
    if not steps or any(_POINTS_BACK.search(s) or intent_parser.parse(s).goal not in _GOALS for s in steps):
        return None
    command = " then ".join(steps)
    if ChainParser.parse_chain(command) != list(steps):
        return None
    return StepsLeft(command, len(steps), stop + 1, left_out)
