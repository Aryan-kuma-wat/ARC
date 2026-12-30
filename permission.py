"""
ARC Permission Prompt - Milestone M10

Before anything touches the desktop, the user sees the full validated plan and approves or denies it.

Design rules:
  - Deny by default. No approver, no interactive terminal, an approver that raises, or any answer other than
    an explicit yes means nothing runs. Only ``ApprovalDecision.APPROVED`` itself counts as approval.
  - The plan shown is built from the validated actions (resolved path, URL, window), never from the words the
    user or the model used. ExecutionEngine then runs only actions whose semantic snapshot equals the one
    that was shown, and validates them again after the answer (see ExecutionEngine._approve_locked_plan).
  - Text ARC did not write (names, paths, titles, URLs) is always quoted on one line, with control, bidi,
    zero-width and look-alike blank characters escaped, so it cannot add, hide or reorder plan lines. Text
    too long to show in full is refused, never shortened.

One exception, chosen by the owner on 2026-12-24: arc.py's approver does not ask about one app or website that the
user named exactly ("open notepad", "open github.com"). ``is_exact_open`` decides, by comparing the typed words with
the validated action. When it is not sure, ARC asks. Only the question is skipped: every check still runs, someone
must still be at a terminal, and the real program or address is printed before it opens.

Limits: this is a prompt, not isolation. Code running in the same Python process can call the engine with its
own approver. A file's contents can change after approval; ARC binds the path, not the contents. ARC cannot tell a
pasted line from a typed one, so pasting "open <address>" and a line break opens that address without a question.
"""

import os
import re
import sys
import unicodedata
import urllib.parse
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional, Sequence, Set, Tuple

from actions import (
    AppCloseAction, AppLaunchAction, BaseWindowAction, CreateFilePrepareAction, FileOpenAction,
    WebOpenAction, WebSearchAction, WindowMoveAction, WindowResizeAction,
)

from file_actions import FileCopyAction, FileMoveAction, FileRenameAction, FolderCreateAction
from saved_sites import SavedSites

MAX_VALUE_CHARS = 2000

DENIED_MESSAGE = "Not run: you did not approve the plan. Nothing was changed."
NO_USER_MESSAGE = (
    "Not run: ARC needs your approval, but there is no interactive terminal to ask in. Nothing was changed."
)
PROMPT_FAILED_MESSAGE = "Not run: the plan could not be shown for approval ({reason}). Nothing was changed."


class ApprovalDecision(Enum):
    APPROVED = "APPROVED"
    DENIED = "DENIED"
    NO_USER = "NO_USER"  # nobody could be asked (non-interactive run)


class UnshowablePlanError(ValueError):
    """The plan contains something that cannot be shown to the user in full."""


@dataclass(frozen=True)
class PlanStep:
    """One step as the user sees it. ``title`` and ``warning`` are ARC's own words; detail values are not."""
    title: str
    details: Tuple[Tuple[str, Any], ...] = ()
    warning: Optional[str] = None


@dataclass(frozen=True)
class PermissionRequest:
    command: str
    steps: Tuple[PlanStep, ...]
    exact_open: bool = False  # set only by ExecutionEngine, see is_exact_open


# ---- text safety ---------------------------------------------------------------------------------------

_ESCAPED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# Render as blank space although Unicode does not class them as separators.
_BLANK_LOOKALIKES = frozenset("\u115f\u1160\u2800\u3164\uffa0")
# Combining marks with no visible shape of their own (joiner, Khmer/Mongolian fillers, variation selectors).
_INVISIBLE_MARKS = frozenset(
    [0x034F, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D, *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)]
)
_LONG_SPACE_RUN = 4  # enough spaces could wrap the terminal line and fake a new plan line


def show_text(value: Any, keep_quotes: bool = False) -> str:
    """
    Quote untrusted text on one line, with every invisible or reordering character made visible. A quote in
    the text becomes \\u0022, so the only quotes on screen are ARC's own. Backslashes stay as they are, to
    keep Windows paths readable. ``keep_quotes`` is only for a command, which often has quotes around a path and is
    the last thing on its line. The fields of a step say what ARC will really do, and they never use it.
    """
    text = value if isinstance(value, str) else str(value)
    if len(text) > MAX_VALUE_CHARS:
        raise UnshowablePlanError(f"a value is {len(text)} characters long")
    out = []
    spaces = 0
    for ch in text + "\0":  # the sentinel flushes a trailing run of spaces
        if ch == " ":
            spaces += 1
            continue
        out.append(f"[{spaces} spaces]" if spaces >= _LONG_SPACE_RUN else " " * spaces)
        spaces = 0
        category = unicodedata.category(ch)
        if category in _ESCAPED_CATEGORIES or category == "Zs" or ch in _BLANK_LOOKALIKES \
                or ord(ch) in _INVISIBLE_MARKS or (ch == '"' and not keep_quotes):  # a raw quote never appears inside a value
            out.append(f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\U{ord(ch):08x}")
        else:
            out.append(ch)
    return '"' + "".join(out)[: -len("\\u0000")] + '"'


def _site(url: Any) -> str:
    """The host a URL really goes to, in ASCII, so 'google.com@evil.example' and look-alike letters show."""
    if "\\" in url:
        raise UnshowablePlanError("the address contains a backslash, so its real site is unclear")
    host = urllib.parse.urlparse(url).hostname or ""
    try:
        ascii_host = host.encode("idna")
        if ascii_host.decode("idna") == host:
            return ascii_host.decode("ascii")
        # Python's IDNA rewrites some letters browsers keep (sharp s becomes "ss"): show the letter instead.
        return host.encode("ascii", "backslashreplace").decode("ascii")
    except UnicodeError:
        return host.encode("ascii", "backslashreplace").decode("ascii")


# ---- describing validated actions ----------------------------------------------------------------------

WINDOW_VERBS = {
    "WindowFocus": "Focus",
    "WindowMinimize": "Minimize",
    "WindowMaximize": "Maximize",
    "WindowRestore": "Restore",
    "WindowClose": "Close",
    "WindowMove": "Move",
    "WindowResize": "Resize",
}
_CLOSE_WARNING = "Unsaved work in it could be lost."


def _window_process(action: BaseWindowAction) -> str:
    """Process behind the validated window (read-only). Titles are chosen by the app or web page."""
    try:
        info = action.window_resolver.get_window_by_hwnd(action.resolved_hwnd)
        name = action.window_resolver.get_process_name(info) if info is not None else None
    except Exception:
        name = None
    return name if isinstance(name, str) and name.strip() else "unknown"


def _left_out(action: BaseWindowAction) -> Tuple[Tuple[str, Any], ...]:
    """The app's hidden windows that also matched. The user may mean one of them, for example one in the tray."""
    titles = getattr(action, "hidden_titles_left_out", ())
    shown = tuple(("Hidden, not included", title[:80]) for title in titles[:3])
    untitled = getattr(action, "untitled_left_out", 0)
    if untitled:
        shown += (("Not included", f"{untitled} without a title"),)
    return shown + ((("Also hidden", f"{len(titles) - 3} more"),) if len(titles) > 3 else ())


def _geometry(params: Dict[str, Any]) -> Tuple[Tuple[str, Any], ...]:
    if "x" in params or "y" in params:
        return (("Position", f"{params.get('x')}, {params.get('y')}"),)
    if "width" in params or "height" in params:
        return (("Size", f"{params.get('width')} x {params.get('height')}"),)
    return ()


def describe_action(action: Any) -> PlanStep:
    """What a validated action will do, from the fields it will actually use at dispatch."""
    if isinstance(action, AppLaunchAction):
        folder = action.resolved_folder
        return PlanStep("Open folder in an app" if folder else "Open app",
                        ((("Folder", folder),) if folder else ())
                        + (("App", action.parameters["app_name"]), ("Program", action.resolved_path)))
    if isinstance(action, CreateFilePrepareAction):
        return PlanStep("Open app to start a new file",
                        (("App", action.parameters["target_app"]), ("Program", action.resolved_path)))
    if isinstance(action, FileOpenAction):
        path = action.resolved_path
        return PlanStep("Open folder" if os.path.isdir(path) else "Open file", (("Path", path),))
    if isinstance(action, FolderCreateAction):
        return PlanStep("Create folder", (("Folder", action.destination_path),))
    if isinstance(action, (FileMoveAction, FileCopyAction, FileRenameAction)):
        verb = {FileMoveAction: "Move", FileCopyAction: "Copy", FileRenameAction: "Rename"}[type(action)]
        is_file = action._source_identity[0] == "file"
        retyped = is_file and FileRenameAction.changes_extension(action.source_path, action.destination_path)
        return PlanStep(f"{verb} {'file' if is_file else 'folder and everything in it'}",
                        (("From", action.source_path), ("To", action.destination_path)),
                        "This changes the file's type, so it may open in another app." if retyped else None)
    if isinstance(action, WebOpenAction):
        saved = getattr(action.web_resolver, "saved_sites", None)
        names = saved.names_of(action.url) if isinstance(saved, SavedSites) else ()
        return PlanStep("Open website", (("Site", _site(action.url)), ("Address", action.url),
                                         ("Browser", action.browser_path),
                                         *((("You saved it as", ", ".join(names)),) if names else ())))
    if isinstance(action, WebSearchAction):
        engine, _prefix = action.web_resolver.search_engine(action.parameters["engine"])
        return PlanStep(f"Search the web with {engine}",
                        (("Search text", action.parameters["query"]), ("Site", _site(action.url)),
                         ("Address", action.url), ("Browser", action.browser_path)))
    if isinstance(action, AppCloseAction):
        details = [("App", action.parameters["app_name"])]
        resolve = getattr(action.app_closer, "resolve_app_name_to_process", None)
        process = resolve(action.parameters["app_name"]) if callable(resolve) else None
        if isinstance(process, str):
            details.append(("Process", process))
        return PlanStep("Close EVERY window of an app", tuple(details), "Unsaved work in any of them could be lost.")
    if isinstance(action, BaseWindowAction):
        details = (("Title", action.validated_title or ""), ("App", _window_process(action)),
                   ("Process ID", action.validated_pid))
        if isinstance(action, (WindowMoveAction, WindowResizeAction)):
            details += _geometry(action.parameters)
        details += _left_out(action)
        return PlanStep(f"{WINDOW_VERBS[action.name]} window", details,
                        _CLOSE_WARNING if action.name == "WindowClose" else None)
    # Custom registered capability: ARC has no wording for it, so show its raw name and parameters.
    return PlanStep("Run custom action", (("Action", action.name), ("Parameters", action.parameters)))


def describe_bound_step(capability: str, antecedent: int, params: Dict[str, Any]) -> PlanStep:
    """A step such as "close it", whose window exists only once an earlier step has run."""
    return PlanStep(f"{WINDOW_VERBS[capability]} the window that step {antecedent} opens or uses",
                    _geometry(params), _CLOSE_WARNING if capability == "WindowClose" else None)


def describe_ask_again_step(command: str) -> PlanStep:
    return PlanStep("Decided later: ARC will show the exact target and ask you again before this step",
                    (("You typed", command),))


# ---- the one thing that needs no question ---------------------------------------------------------------

_APP_VERBS = ("open", "launch", "start", "run")
_SITE_VERBS = ("open", "go to", "goto", "visit")
_TYPED_OPEN = re.compile(r"(?P<verb>open|launch|start|run|go to|goto|visit) (?P<target>.+?)[.!]?", re.IGNORECASE)


def typed_open(typed: Any) -> Optional[Tuple[str, str]]:
    """
    (verb, target) when the whole typed line is an open verb and a name, else None. Characters outside ASCII are
    not accepted, because look-alike letters can name another site.
    """
    if not isinstance(typed, str) or not (typed.isascii() and typed.isprintable()):
        return None
    match = _TYPED_OPEN.fullmatch(" ".join(typed.split()))
    return (match["verb"].lower(), match["target"]) if match else None


def is_exact_open(typed: Any, actions: Sequence[Any]) -> bool:
    """
    True only if ``typed``, the line exactly as the user entered it, names the app or website that the single
    validated action opens. The caller must make sure that ARC's own parser, not a model, produced the action.
    """
    request = typed_open(typed)
    if request is None or len(actions) != 1:
        return False
    verb, target = request
    action = actions[0]
    if type(action) is AppLaunchAction:
        return (verb in _APP_VERBS and not action.resolved_folder and target.lower() == action.parameters["app_name"].strip().lower()
                and action.app_resolver.resolves_exactly(target) is True)
    if type(action) is WebOpenAction and verb in _SITE_VERBS:
        browser = action.parameters["browser_name"]
        if browser:
            ending = f" in {browser}".lower()
            if not target.lower().endswith(ending) or action.app_resolver.resolves_exactly(browser) is not True:
                return False
            target = target[:-len(ending)]
        return bool(action.url) and action.web_resolver.exact_address(target) == action.url
    return False


def render_request(request: PermissionRequest) -> str:
    count = len(request.steps)
    lines = [f"Command: {show_text(request.command, keep_quotes=True)}",
             f"ARC will do {'this' if count == 1 else f'these {count} things, in order'}:"]
    for number, step in enumerate(request.steps, 1):
        lines.append(f"  {number}. {step.title}")
        lines.extend(f"       {label}: {show_text(value)}" for label, value in step.details)
        if step.warning:
            lines.append(f"       Warning: {step.warning}")
    return "\n".join(lines)


def announce_exact_open(request: PermissionRequest) -> Optional[str]:
    """The line that replaces the question for an app or website the user named exactly, else None."""
    if request.exact_open is not True or len(request.steps) != 1:
        return None
    step = request.steps[0]
    return f"{step.title}: " + ", ".join(show_text(value) for _label, value in step.details)


# ---- approvers -----------------------------------------------------------------------------------------


class PlanApprover(ABC):
    """Asks someone whether a plan may run."""

    @abstractmethod
    def decide(self, request: PermissionRequest) -> ApprovalDecision:
        """Return APPROVED only after an explicit yes to exactly this request."""


class DenyAllApprover(PlanApprover):
    """Used when no approver was configured: nobody can be asked, so nothing runs."""

    def decide(self, request: PermissionRequest) -> ApprovalDecision:
        return ApprovalDecision.NO_USER


def default_plan_approver() -> PlanApprover:
    return DenyAllApprover()


def _is_terminal(stream: Any) -> bool:
    try:
        return stream is not None and bool(stream.isatty())
    except (AttributeError, ValueError):  # closed or replaced stream
        return False


def _discard_typeahead() -> None:
    """Drop keys typed or pasted before the plan was shown, so they cannot answer it."""
    if os.name == "nt":
        import msvcrt
        while msvcrt.kbhit():
            msvcrt.getwch()
    else:
        import termios
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)


class ConsoleApprover(PlanApprover):
    """
    Shows the plan in the terminal and waits for y or yes. Enter, n, Ctrl+C or EOF denies. After anything else, such as
    a mistyped "gy", it asks again, twice at most, and then denies.
    With ``open_without_asking``, an exact open is announced instead of asked.
    """

    def __init__(self, input_fn: Optional[Callable[[str], str]] = None,
                 discard_typeahead: Callable[[], None] = _discard_typeahead, open_without_asking: bool = False):
        self._input = input_fn or input
        self._open_without_asking = open_without_asking is True
        self._discard_typeahead = discard_typeahead

    def decide(self, request: PermissionRequest) -> ApprovalDecision:
        if not (_is_terminal(sys.stdin) and _is_terminal(sys.stdout)):
            return ApprovalDecision.NO_USER
        shown = render_request(request)  # raises if the plan cannot be shown in full
        opens = announce_exact_open(request) if self._open_without_asking else None
        if opens is not None:
            print(opens)
            return ApprovalDecision.APPROVED
        print("\n" + shown)
        for question in ("Run this plan? [y/N] ", *["Type y for yes or n for no: "] * 2):
            try:
                self._discard_typeahead()
                answer = self._input(question).strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return ApprovalDecision.DENIED
            if answer in ("y", "yes"):
                return ApprovalDecision.APPROVED
            if answer in ("", "n", "no"):
                return ApprovalDecision.DENIED
        return ApprovalDecision.DENIED


# ---- whole-chain approval ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ApprovedStep:
    """
    What the user approved for one chain step.
      - ``snapshots``: the exact validated actions (a step planned before the chain started).
      - ``capability`` + ``params``: a window action on the window an earlier step opened or used, or with ``hwnd`` on that
        one window, which was shown.
      - neither: nothing yet. The step asks again once its target is known.
    """
    snapshots: Optional[Tuple[Any, ...]] = None
    capability: Optional[str] = None
    params: Dict[str, Any] = field(default_factory=dict)
    hwnd: Optional[int] = None


class ChainApproval:
    """One yes to a whole chain. Each step can be used once, and only for what was shown."""

    def __init__(self, steps: Dict[int, ApprovedStep]):
        self._steps = dict(steps)
        self._used: Set[int] = set()

    def needs_new_answer(self, step: int) -> bool:
        approved = self._steps.get(step)
        return approved is not None and approved.snapshots is None and approved.capability is None

    def use(self, step: int, actions: Sequence[Any], snapshots: Tuple[Any, ...],
            expected_identity: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
        approved = self._steps.get(step)
        if approved is None or step in self._used:
            return False, f"Step {step} is not covered by the approved plan."
        self._used.add(step)
        if approved.snapshots is not None:
            if snapshots != approved.snapshots:
                return False, f"Step {step} is no longer the action you approved, so it was not run."
            return True, ""
        return self._check_bound_step(step, approved, actions, expected_identity or {})

    @staticmethod
    def _check_bound_step(step: int, approved: ApprovedStep, actions: Sequence[Any],
                          identity: Dict[str, Any]) -> Tuple[bool, str]:
        action = actions[0] if len(actions) == 1 else None
        bound = getattr(action, "foreground_identity", None)
        if not isinstance(action, BaseWindowAction) or action.name != approved.capability or bound is None:
            return False, f"Step {step} is no longer the action you approved, so it was not run."
        if {k: v for k, v in action.parameters.items() if k != "target"} != approved.params:
            return False, f"Step {step} has a different position or size than you approved, so it was not run."
        wanted = bound.hwnd in (identity.get("hwnds") or []) or bound.pid in (identity.get("pids") or [])
        if not wanted or approved.hwnd not in (None, bound.hwnd):
            return False, f"Step {step} would act on a different window than you approved, so it was not run."
        return True, ""
