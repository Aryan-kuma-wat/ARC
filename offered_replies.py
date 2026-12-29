"""
ARC Offered Replies - Milestone M39

What the user's next line may stand for after ARC refused a command and nothing ran: "y" to "Did you mean ...?", or the
number of one window when several fit.

Rules:
  - Only the interactive session reads an offer, only for the very next line, and only an exact reply counts.
  - A reply only picks a command, or a window for an app the user named. The command then gets every check, and ARC
    always shows its plan and asks first.
  - Closing is never offered by number, because "close <app>" means every window of the app.
"""

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence, Tuple

from models import LastUsedWindow, WindowDisplayState
from permission import show_text

MOST_WINDOWS = 9


@dataclass(frozen=True)
class Reply:
    """The command that one reply stands for."""
    command: str
    windows: Mapping[str, LastUsedWindow] = field(default_factory=dict)  # app name in the command -> the chosen window
    notes: Optional[Tuple[str, ...]] = None  # for a goal: what its plan leaves out (goal_planner.GoalPlan)


@dataclass(frozen=True)
class Offer:
    """The replies ARC understands to its last answer, and the lines that say so."""
    replies: Mapping[str, Reply]
    text: str
    replaces_report: bool = False

    def reply_to(self, line: str) -> Optional[Reply]:
        return self.replies.get(line.strip().lower())


def yes_offer(meant: str) -> Offer:
    reply = Reply(meant)
    return Offer({"y": reply, "yes": reply}, "Type y for yes. ARC then shows you the plan before it does anything.")


def window_offer(app: str, windows: Sequence[Any], replies: Sequence[Reply]) -> Offer:
    lines = [f"{len(windows)} windows fit {show_text(app)}:"]
    lines += [f"  {number}. {show_text(window.title)}, {_where(window)}" for number, window in enumerate(windows, 1)]
    numbers = [str(number) for number in range(1, len(windows) + 1)]
    lines.append(f"Type {', '.join(numbers[:-1])} or {numbers[-1]} to choose one. "
                 "ARC then shows you the plan before it does anything.\nNothing was changed.")
    return Offer(dict(zip(numbers, replies)), "\n".join(lines), replaces_report=True)


def _where(window: Any) -> str:
    if window.display_state is WindowDisplayState.MINIMIZED:
        return "minimized"
    if window.display_state is WindowDisplayState.MAXIMIZED:
        return "maximized"
    if None in (window.x, window.y, window.width, window.height):
        return "open"
    return f"at {window.x}, {window.y}, {window.width} x {window.height}"
