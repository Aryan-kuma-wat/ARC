"""
ARC - Action & Reasoning Core
Clean Terminal Interface - V1

A command-driven desktop automation system.
"""

import difflib
import json
import re
import sys
import threading
import time
from activity_report import ApprovalMemory, plain_line, what_i_did
from arc_engine import ArcEngine
from chain_parser import ChainParser
from execution_memory import KEEP_DAYS, ExecutionMemory, MemoryStoreError, make_record
from file_access import ApprovedFolders, FileAccessError, default_folder_suggestions
from gemini_reasoner import GeminiReasoner
from goal_planner import GoalError, GoalPlanner, goal_in
from models import ExecutionStatus
from offered_replies import Reply
from reasoning_transport import MissingKeyError, OllamaTransport, TransportError, gemini_key_is_set, local_model_name
from recovery import steps_left
from saved_sites import SavedSiteError, SavedSites, normal_name
from permission import ApprovalDecision, ConsoleApprover, PermissionRequest, PlanStep, show_text
from trace_report import render_traces, traces_to_export
from window_setting import WindowSetting, WindowSettingError

TRACE_COMMANDS = ("trace", "trace json")
EXIT_COMMANDS = ("exit", "quit", "close")
GOODBYE = "Shutting down. Goodbye."

LIVE_DISCLOSURE = (
    "[Online / Live Reasoning Mode]\n"
    "Live Gemini reasoning is enabled.\n"
    "User commands and permitted context may be transmitted to an external provider.\n"
    "For a whole goal, that is the goal, the names of your approved folders and saved sites,\n"
    "which words of the goal are in your file names, and why earlier steps didn't work.\n"
    "API usage may incur costs. Local validation and execution controls remain active."
)

NO_KEY_DISCLOSURE = (
    "[Live Mode, but no Gemini key is set]\n"
    "ARC can't ask Gemini, because the GEMINI_API_KEY environment variable is missing or empty. Nothing is sent to it.\n"
    "What works without a key: the everyday commands that ARC's fixed rules know, such as opening apps and\n"
    "websites, searching the web, and creating, moving and copying files. Closing apps and moving windows also works,\n"
    "after you type 'windows on'. Type 'help' for examples.\n"
    "What doesn't: requests in your own words that those rules don't know.\n"
    "To add a key, search the Windows Start menu for \"Edit environment variables for your account\", add\n"
    "GEMINI_API_KEY there, and start ARC again from a new terminal."
)

LOCAL_DISCLOSURE = (
    "[Local Model Mode]\n"
    "Requests that ARC's fixed rules can't handle go to {model}, which Ollama runs on this computer.\n"
    "They are not sent to an online model, and there is no API cost. The model is getting ready now. The first answer\n"
    "can take a few minutes. Later answers are faster.\n"
    "The model can only suggest steps. ARC checks them and asks you first, as always."
)

OFFLINE_DISCLOSURE = (
    "[Offline / Direct Execution Mode]\n"
    "ARC is running in offline direct execution mode. No external network requests will be made."
)

STEPS_ARE_NOT_THE_GOAL = "These were the steps. ARC can't tell whether they are all that your goal needs."
NO_MODEL_FOR_GOALS = (
    "Planning a whole goal needs an AI model, and ARC has none now. Nothing was changed.\n"
    "  arc --live     asks Google's Gemini. It needs a key in GEMINI_API_KEY, and your goal is sent to Google.\n"
    "  arc --local    asks a model that Ollama runs on this computer. Its name goes in ARC_LOCAL_MODEL.\n"
    "Without one, type the steps yourself, such as 'open notepad then open github.com'."
)


VERSION = "0.9.15"  # also in installer/ARC.iss; tests/test_unit_cli.py checks that they match
VERSION_COMMANDS = ("version", "--version")
HELP_COMMANDS = ("help", "?", "what can you do")
HELP = """Type what you want, for example:
  open notepad
  open github.com
  open notepad then open calculator
  search the web for rust ownership
  search youtube for piano music
  create a folder called Reports in Documents
  move report.docx from Downloads to Documents
  goal: get me ready to work on my resume      (needs an AI model: start ARC with --live or --local)
One well-known app, Store app or website that you name exactly opens at once. For everything else ARC shows you the
exact plan first, and nothing runs unless you say yes.

Other commands:
  continue     do the steps that are left after a command stopped partway
  trace        technical details of the last command ('trace json' to export them)
  folders      the folders ARC may change files in
  sites        the website names you saved
  routines     names for commands you use often, such as 'run morning setup'
  history      what ARC did before (off until you turn it on)
  windows      let ARC move, resize, minimize or close windows (off until you turn it on)
  version      which ARC this is
  exit         close ARC"""


# Whole lines only, so that a greeting in front of a request never hides the request.
GREETINGS = ("hello", "hi", "hey", "hello there", "hi there", "good morning", "good afternoon", "good evening")
THANKS = ("thanks", "thank you", "thank you very much", "thanks a lot")
UNDO = ("undo", "undo it", "undo that", "undo this")
SESSION_WORDS = ("help", "version", "trace", "folders", "sites", "routines", "history", "windows", "continue", "exit", "quit")
GREETING_REPLY = (
    "Hello. I'm ARC. I open and close apps, open websites, and work with your files on this computer.\n"
    "Try 'open calculator', or type 'help' for more examples."
)


def small_talk(command):
    """The reply to a line that is only a greeting, a thank you or "undo", or None. No model is asked, and nothing runs."""
    said = " ".join(command.lower().replace(",", " ").rstrip(" .!").split()).removesuffix(" arc")
    if said in GREETINGS:
        return GREETING_REPLY
    if said in UNDO:
        return "ARC can't undo a step. Nothing was changed."
    return "You're welcome." if said in THANKS else None


def mistyped_word(line):
    """A hint if the line is one word with a small typing mistake in one of ARC's own commands. It runs nothing."""
    word = line.strip().lower()
    close = [] if word in SESSION_WORDS or " " in word else difflib.get_close_matches(word, SESSION_WORDS, n=1, cutoff=0.75)
    return f"\nARC has a command '{close[0]}'. Type it to use it." if close else ""


def _trace_ids(engine):
    return [t.execution_id for t in engine.get_trace_history()]


def _traces_since(engine, before_ids):
    """Traces recorded after ``before_ids`` was taken (a chained command can produce several)."""
    seen = set(before_ids)
    return [t for t in engine.get_trace_history() if t.execution_id not in seen]


def format_trace_output(traces, as_json=False):
    """Read-only rendering of the traces of one command, as text or JSON."""
    if as_json:
        return json.dumps(traces_to_export(traces), indent=2)
    return render_traces(traces)


def _is_help(command):
    return " ".join(command.lower().split()) in HELP_COMMANDS


_SIDE_BY_SIDE_LAST = re.compile(
    r"(?P<first>.+?),?\s+then\s+(?P<last>(?:put|place|snap|arrange)\s+(?P<left>[^\",]+?)\s+and\s+(?P<right>[^\",]+?)\s+"
    r"side[\s-]by[\s-]side)[.!]?", re.IGNORECASE)


def _went_on(status):
    return status in (ExecutionStatus.SUCCESS, ExecutionStatus.PARTIAL)


def every_step_went_on(command, traces):
    """
    True if every step of ``command`` ran and worked at least partly. A chain that stopped can be PARTIAL as a whole,
    and a step that ARC held has no trace of its own, so the steps in the chain's trace are what counts (audit M46).
    """
    chains = [t.chain_steps for t in traces if t.chain_steps is not None]
    if len(ChainParser.parse_chain(command)) > 1 and len(chains) != 1:
        return False
    return bool(traces) and all(_went_on(t.status) for t in traces) and all(_went_on(s["status"]) for c in chains for s in c)


_SUGGEST_AT = 3  # exactly, so that ARC says it once


def remember(history, command, traces, approved, failed_midway=False):
    """
    Add a finished command to the history. Returns a line for the user, or an empty string: why it was not added, or
    an offer to name a command of several steps that has now run a few times with no problem seen.
    """
    if history is None:
        return ""
    try:
        record = make_record(command, traces, approved, failed_midway)
        kept = record is not None and history.record(record)
    except Exception as e:  # the command has already run, so its report must still reach the user
        return f"\nNot added to the history: {plain_line(e)}"
    if not kept or not (record.worked or record.partly_confirmed) or len(record.steps) < 2 or record.shortened:
        return ""
    try:
        runs = [r for r in history.runs_of(command) if r.worked or r.partly_confirmed]
        if len(runs) != _SUGGEST_AT or command in history.routines().values():
            return ""
    except MemoryStoreError:  # only an offer is lost
        return ""
    so_far = "worked" if all(r.worked for r in runs) else "run"
    return (f"\nThis has {so_far} {_SUGGEST_AT} times. To give it a name, type: "
            f"routines add <name>: {plain_line(command)}")


def run_command(engine, memory, command, history=None, reply=None):
    """
    Run one command, or the one that ``reply`` stands for. Returns (report, traces). An error is reported here, because
    part of the command may have run before it.
    """
    memory.forget()
    before = _trace_ids(engine)
    try:
        message = engine.process_command(command) if reply is None else engine.process_reply(reply)
    except Exception as e:
        report = f"Error: {plain_line(e)}\nPart of this command may have run. Check before you try again."
        traces = _traces_since(engine, before)
        return report + remember(history, command, traces, memory.approved, failed_midway=True), traces
    traces = _traces_since(engine, before)
    not_kept = remember(history, command, traces, memory.approved)
    try:
        return what_i_did(traces, memory.approved, message) + not_kept, traces
    except Exception as e:  # a report problem must not hide what the engine said
        return f"{plain_line(message)}\n(ARC could not write its report: {type(e).__name__}. Type 'trace' for details.)" + not_kept, traces


FOLDERS_HELP = (
    "ARC can create, move, rename and copy files only inside these folders. It still asks before every change.\n"
    "  folders add <full path>\n"
    "  folders remove <full path>"
)
_ALLOW_FOLDER = "Allow file changes inside this folder, from now on"


def handle_folders_command(command, approved, approver):
    """
    "folders", "folders add <path>" and "folders remove <path>" (M11). Returns the reply, or None if ``command``
    is something else. Handled here, before the engine, so that no plan and no model output can change the list.
    Adding asks the person at the terminal; without a terminal nothing is added.
    """
    words = command.strip().split(None, 2)
    if not words or words[0].lower() != "folders":
        return None
    verb = words[1].lower() if len(words) > 1 else ""
    path = words[2].strip().strip('"') if len(words) > 2 else ""
    try:
        if verb == "add" and path:
            real = approved.check_new(path)
            step = PlanStep(_ALLOW_FOLDER, (("Folder", real),))
            if approver.decide(PermissionRequest(command, (step,))) is not ApprovalDecision.APPROVED:
                return "Not added: you did not approve it."
            if approved.check_new(path) != real:
                return "Not added: the folder changed while ARC waited for your answer."
            return f"Added {show_text(approved.add(real))}."
        if verb == "remove" and path:
            return f"Removed {show_text(approved.remove(path))}."
    except (FileAccessError, ValueError) as exc:
        return f"Not changed: {exc}"
    listed = "\n".join(f"  {show_text(f)}" for f in approved.folders) or "  (none)"
    problem = f"\n{approved.load_error}" if approved.load_error else ""
    return f"Approved folders:\n{listed}{problem}\n{FOLDERS_HELP}"


SITES_HELP = (
    "Say 'open <name>' to open one. It opens at once, and ARC shows the address.\n"
    "  sites add <name> <address>\n"
    "  sites remove <name>"
)


def handle_sites_command(command, engine):
    """
    "sites", "sites add <name> <address>" and "sites remove <name>" (M12). Returns the reply, or None if
    ``command`` is something else. Like the folder list, it is handled before the engine, so that no plan and no
    model output can change it. Saving a name opens nothing and allows nothing, so there is no question.
    """
    words = command.strip().split()
    if not words or words[0].lower() != "sites":
        return None
    saved, web = engine.web_resolver.saved_sites, engine.web_resolver
    verb = words[1].lower() if len(words) > 1 else ""
    try:
        if verb == "add" and len(words) > 3:
            name, typed = " ".join(words[2:-1]), words[-1]
            if web.known_site(name) and saved.get(name) is None:
                raise SavedSiteError(f"ARC already opens {show_text(web.known_site(name))} for that name.")
            if engine.app_resolver.is_exact_app_name(name):
                raise SavedSiteError("that is the name of an app. Choose another name.")
            address = web._resolve_url(typed)
            if address is None:
                raise SavedSiteError(f"{show_text(typed)} is not a web address.")
            return f"Saved {show_text(saved.add(name, address))}: {show_text(address)}."
        if verb == "remove" and len(words) > 2:
            return f"Removed {show_text(saved.remove(' '.join(words[2:])))}."
    except ValueError as exc:
        return f"Not changed: {exc}"
    listed = "\n".join(f"  {show_text(n)}: {show_text(a)}" for n, a in sorted(saved.sites.items())) or "  (none)"
    problem = f"\n{saved.load_error}" if saved.load_error else ""
    return f"Saved sites:\n{listed}{problem}\n{SITES_HELP}"


WINDOWS_HELP = (
    "With window controls on, ARC can focus, minimize, maximize, restore, move, resize and close windows.\n"
    "It still shows every such step and asks first. For example:\n"
    "  maximize notepad then minimize it\n"
    "  put chrome and notepad side by side\n"
    "Turn them on or off:\n"
    "  windows on\n"
    "  windows off"
)
_ALLOW_WINDOWS = PlanStep(
    "Let ARC focus, minimize, maximize, restore, move, resize and close windows, from now on", (),
    "Closing a window or an app can lose unsaved work. ARC will still ask before every step.",
)
# How the engine refuses a window step before anything runs: no permission, or no way to look at windows.
_WINDOWS_REFUSED = ("is not authorized by the engine policy", "no window resolver configured")
_WINDOWS_OFF = "Not run: window controls are off. Type 'windows on' to allow them. Nothing was changed."


def explain_windows_off(report, traces, setting):
    """Replace the engine's technical refusal while the setting is off. Never if any step reached the desktop."""
    ran = any(t.action_traces or t.chain_steps for t in traces)
    if setting.on or not traces or ran or not any(text in report for text in _WINDOWS_REFUSED):
        return report
    return _WINDOWS_OFF


def handle_windows_command(command, setting, approver):
    """
    "windows", "windows on" and "windows off" (M13.1). Returns the reply, or None if ``command`` is something
    else. Handled before the engine, like the folder list. Turning it on asks the person at the terminal.
    """
    words = command.lower().split()
    if not words or words[0] != "windows" or words[1:] not in ([], ["on"], ["off"]):
        return None
    try:
        if words[1:] == ["on"] and not setting.on:
            if approver.decide(PermissionRequest(command, (_ALLOW_WINDOWS,))) is not ApprovalDecision.APPROVED:
                return "Window controls stay off: you did not approve it."
            setting.change(True)
        elif words[1:] == ["off"]:
            setting.change(False)
    except WindowSettingError as exc:
        return f"Window controls are {'on' if setting.on else 'off'}. Not saved: {exc}"
    problem = f"\n{setting.load_error}" if setting.load_error else ""
    return f"Window controls are {'on' if setting.on else 'off'}.{problem}\n{WINDOWS_HELP}"


ROUTINES_HELP = (
    "Say 'run <name>' to run one. ARC shows the plan and asks every time.\n"
    "  routines add <name>: <command>\n"
    "  routines remove <name>\n"
    "For example: routines add my work: open Documents in vs code then open youtube in chrome"
)


def _routine_line(name, command, runs):
    line = f"  {show_text(name)}: {show_text(command, keep_quotes=True)}"
    if not runs:
        return line
    line += f"\n       ARC checked that it worked {sum(r.worked for r in runs)} of the last {len(runs)} times"
    partly = sum(r.partly_confirmed for r in runs)
    line += f", and could confirm only part of it {partly} more." if partly else "."
    bad = next((r for r in reversed(runs) if not (r.worked or r.partly_confirmed)), None)
    step = bad and next(((n, s) for n, s in enumerate(bad.steps, 1) if s.outcome not in ("SUCCESS", "PARTIAL")), None)
    if step:
        line += f" Last problem: step {step[0]}, {plain_line(step[1].what)}: {_HISTORY_WORDS.get(step[1].outcome, 'result unknown')}."
    return line


def handle_routines_command(command, history, engine):
    """
    "routines", "routines add <name>: <command>" and "routines remove <name>" (M15). Returns the reply, or None if
    ``command`` is something else. Handled before the engine, so no plan or model answer can add or change a routine.
    Adding one runs nothing and allows nothing, so there is no question.
    """
    words = command.strip().split(None, 2)
    if not words or words[0].lower() != "routines":
        return None
    verb, rest = words[1].lower() if len(words) > 1 else "", words[2] if len(words) > 2 else ""
    try:
        if verb == "add" and ":" in rest:
            name, _colon, does = rest.partition(":")
            if engine.app_resolver.is_exact_app_name(name.strip()):
                raise MemoryStoreError("that is the name of an app. Choose another name.")
            return f"Saved. Say 'run {history.add_routine(name, does)}' to run it."
        if verb == "remove" and rest:
            return f"Removed {show_text(history.remove_routine(rest))}."
        listed = "\n".join(_routine_line(n, c, history.runs_of(c)) for n, c in history.routines().items()) or "  (none)"
    except MemoryStoreError as exc:
        return f"Not done: {plain_line(exc)}"
    return f"Routines:\n{listed}\n{ROUTINES_HELP}"


def routine_named(command, history):
    """The command behind "run <name>" or "start <name>", or None. The result is never looked up again, so routines cannot nest."""
    words = command.split(None, 1)
    if len(words) != 2 or words[0].lower() not in ("run", "start"):
        return None
    try:
        return history.routines().get(normal_name(words[1]))
    except MemoryStoreError:  # already said when ARC started; "run notepad" must still work
        return None


def offer_to_continue(left):
    """The line that says what "continue" would do."""
    steps = "1 step is" if left.count == 1 else f"{left.count} steps are"
    skipped = f" Step {left.stopped_at} may have done something, so it is not included: check it first." if left.left_out else ""
    return f"\n{steps} left: {plain_line(left.command)}.{skipped}\nType 'continue' to see the plan. ARC asks before it runs."


HISTORY_HELP = (
    f"With the history on, ARC keeps each command that did something, its steps and how they ended, for {KEEP_DAYS} days.\n"
    "That includes file names, window titles and what you searched for. Of a web address it keeps only the site.\n"
    "It stays in a file on this computer that is not encrypted. ARC does not send it anywhere.\n"
    "  history <number>   show that many commands\n"
    "  history on\n"
    "  history off        stop adding to it\n"
    "  history clear      delete everything in it"
)
_CLEAR_HISTORY = PlanStep("Delete ARC's whole history", (), "This cannot be undone.")
_HISTORY_SHOWN, _HISTORY_MOST = 10, 200
_HISTORY_WORDS = {
    "SUCCESS": "done and checked", "PARTIAL": "only partly confirmed", "NOT_VERIFIED": "not confirmed",
    "FAILED": "did not work", "BLOCKED": "stopped", "NOT_RUN": "not run",
}


def show_history(records):
    lines = []
    for record in records:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(record.started))
        lines.append(f"  {when}  {plain_line(record.typed)}: {_HISTORY_WORDS.get(record.outcome, 'result unknown')}")
        if len(record.steps) > 1 or record.outcome != "SUCCESS":
            lines.extend(f"       {number}. {plain_line(step.what)}: {_HISTORY_WORDS.get(step.outcome, 'result unknown')}"
                         for number, step in enumerate(record.steps, 1))
    return "\n".join(lines) or "  (nothing yet)"


def handle_history_command(command, history, approver):
    """
    "history", "history <number>", "history on", "history off" and "history clear" (M14). Returns the reply, or None
    if ``command`` is something else. Handled before the engine, so no plan or model answer can read or change it.
    """
    words = command.lower().split()
    if not words or words[0] != "history" or len(words) > 2:
        return None
    verb = words[1] if len(words) == 2 else str(_HISTORY_SHOWN)
    try:
        if verb in ("on", "off"):
            history.turn(verb == "on")
            return f"The history is {verb}.\n{HISTORY_HELP}"
        if verb == "clear":
            if approver.decide(PermissionRequest(command, (_CLEAR_HISTORY,))) is not ApprovalDecision.APPROVED:
                return "Not deleted: you did not approve it."
            count = history.clear()
            return f"Deleted {count} command{'' if count == 1 else 's'} from the history."
        if not (verb.isascii() and verb.isdigit() and 1 <= int(verb[:9]) <= _HISTORY_MOST):
            return f"Type a number from 1 to {_HISTORY_MOST}, 'on', 'off' or 'clear' after 'history'."
        state = "on" if history.on else "off"
        return f"The history is {state}. Newest last:\n{show_history(history.recent(int(verb)))}\n{HISTORY_HELP}"
    except MemoryStoreError as exc:
        return f"Not done: {plain_line(exc)}"


def build_engine(live, approver, approved_folders, saved_sites, window_setting, local_model=None):
    """
    The engine for this session. Window actions are authorized only while the setting is on. An engine's
    authorization never changes, so arc.py builds a new one when the setting does.
    """
    windows = {}
    if window_setting.on:
        allowed = {f"allow_{name}": True
                   for name in ("focus", "minimize", "maximize", "restore", "move", "resize", "close")}
        try:
            from windows_resolver import WindowsApiResolver
            windows = dict(allowed, window_resolver=WindowsApiResolver(**allowed))
        except (AttributeError, ImportError, OSError) as exc:  # not Windows: no window can be controlled
            print(f"Window controls do not work on this computer ({type(exc).__name__}).")
    model = {"reasoner": GeminiReasoner(transport=OllamaTransport(local_model))} if local_model else {"live": live}
    engine = ArcEngine(plan_approver=approver, allow_files=True, approved_folders=approved_folders,
                       saved_sites=saved_sites, **model, **windows)
    engine.state = ArcEngine.STATE_ACTIVE
    return engine


def offer_default_folders(approved, approver, suggestions=None, say=print):
    """First start only: offer Documents, Downloads and Desktop together. A no is remembered."""
    if approved.is_set_up:
        return
    found = []
    for path in default_folder_suggestions() if suggestions is None else suggestions:
        try:
            found.append(approved.check_new(path))
        except FileAccessError:
            continue  # not there, or not allowed on this computer
    if not found:
        return
    steps = tuple(PlanStep(_ALLOW_FOLDER, (("Folder", f),)) for f in found)
    decision = approver.decide(PermissionRequest("first start: folders ARC may change files in", steps))
    if decision is ApprovalDecision.NO_USER:
        return  # nobody was asked, so ask next time
    try:
        if decision is ApprovalDecision.APPROVED:
            for folder in found:
                approved.add(folder)
            result = "Saved."
        else:
            approved.save()
            result = "No folder is approved."
        say(f"{result} Type 'folders' to change this at any time.\n")
    except FileAccessError as exc:
        say(f"{exc}\n")


class Session:
    """
    One person's session, behind the terminal or the window (M18): the settings commands, the engine, and what
    'trace' and 'continue' mean. Both ask through ``approver``, so neither can do more than the other.
    """

    def __init__(self, approver, live=False, local_model=None):
        self.approver = approver
        self.memory = ApprovalMemory(approver)
        self.folders = ApprovedFolders.load()
        self.saved_sites, self.window_setting = SavedSites.load(), WindowSetting.load()
        self.history = ExecutionMemory()
        self.traces = []
        self.left = None  # what "continue" means: only ever about the command before it
        self.offer = None  # what "y" or a number means: only ever on the line right after the question
        self._live, self._local_model = live, local_model
        self._say = print
        self._build_engine()

    def _build_engine(self):
        self.engine = build_engine(self._live, self.memory, self.folders, self.saved_sites, self.window_setting,
                                   self._local_model)
        if self._local_model:
            self.engine.reasoner.transport.on_wait = lambda line: self._say(line)

    def start(self, say):
        """Before the first command: say what is wrong with the settings, and offer the usual folders once."""
        self._say = say
        for error in (self.folders.load_error, self.window_setting.load_error):
            if error:
                say(error + "\n")
        try:
            self.history.on  # also deletes what is older than KEEP_DAYS
        except MemoryStoreError as exc:
            say(f"Nothing is added to the history, because {plain_line(exc)}\n")
        if self._local_model:
            threading.Thread(target=self._warm_up, args=(self._planner().question(),), daemon=True).start()
        offer_default_folders(self.folders, self.approver, say=say)

    def _warm_up(self, question):
        """Get the local model ready while the user reads and types. A failure is told when a request needs the model."""
        try:
            OllamaTransport(self._local_model).warm_up(question)
        except TransportError:
            pass

    def settings(self, command):
        """The reply to a command that ARC answers without the engine, or None."""
        if _is_help(command):
            return HELP
        if command.strip().lower() in VERSION_COMMANDS:
            return f"ARC {VERSION}"
        if small_talk(command):
            return small_talk(command)
        was_on = self.window_setting.on
        for setting in (self.folders, self.saved_sites, self.window_setting):
            setting.refresh()  # another ARC window may have changed it
        reply = handle_windows_command(command, self.window_setting, self.approver)
        if self.window_setting.on != was_on:
            self._build_engine()
        if reply is None:
            reply = handle_folders_command(command, self.folders, self.approver)
        if reply is None:
            reply = handle_history_command(command, self.history, self.approver)
        if reply is None:
            reply = handle_routines_command(command, self.history, self.engine)
        return handle_sites_command(command, self.engine) if reply is None else reply

    def run(self, command, can_continue=False, reply=None):
        """Run one command, or the one that ``reply`` stands for, with the engine. Returns (report, traces)."""
        before, self.left = self.left, None
        notes = None  # for a goal: what its plan leaves out, told before the question and again with the result
        if reply is not None:
            behind = reply.command
            notes = reply.notes
        elif can_continue and command.lower() == "continue":
            if before is None:
                return "There is nothing to continue.", []
            behind = before.command
        else:
            behind = routine_named(command, self.history)
            goal = goal_in(behind or command, self.engine.knows)  # a routine can hold a goal
            if goal is not None:
                try:
                    behind, notes = self._plan(goal, can_continue)
                except (GoalError, TransportError) as exc:
                    return str(exc), []
        self.memory.always_ask = behind is not None  # the user did not type what it opens
        for note in notes or ():
            self._say(note)
        report, traces = self._run_chain(behind or command, can_continue, reply)
        if notes is not None and self.memory.approved:
            report = "\n".join((report, *notes, STEPS_ARE_NOT_THE_GOAL))
        return report, traces

    def _run_chain(self, command, can_continue, reply):
        two = _SIDE_BY_SIDE_LAST.fullmatch(command) if reply is None else None
        if two and all(map(self.engine.app_resolver.is_exact_app_name, two.group("left", "right"))):
            return self._run_then_place(*two.group("first", "last"), two.group("left", "right"), can_continue)
        return self._run_one(command, can_continue, reply)

    def _run_then_place(self, first, last, apps, can_continue):
        """
        "open brave then open claude then put them side by side" (M46). Where a window can go is known only once it is
        open, so the last step is a command of its own: planned after the others worked, shown and asked about like any other.
        """
        if not self.window_setting.on:
            return "To put windows side by side, type 'windows on' first.\nNothing was changed.", []
        report, traces = self._run_one(first, can_continue)
        if self.offer or self.left or not self.memory.approved or not every_step_went_on(first, traces):
            return f"{report}\nNot done: {last}, because the steps before it did not all work.", traces
        missing = self.engine.wait_for_windows(apps)
        if missing:
            return f"{report}\nNot done: {last}. ARC sees no window of {' or '.join(missing)}.", traces
        placed, more = self._run_one(last, can_continue)
        return f"{report}\nThen: {last}\n{placed}", traces + more

    def _run_one(self, command, can_continue, reply=None):
        report, traces = run_command(self.engine, self.memory, command, self.history, reply)
        offer = self.engine.take_offer()
        if can_continue and offer is not None:
            self.offer = offer
            report = offer.text if offer.replaces_report else f"{report}\n{offer.text}"
        try:
            self.left = steps_left(traces, self.engine.intent_parser) if can_continue else None
        except Exception:  # only an offer is lost, and the report must still reach the user
            self.left = None
        return (explain_windows_off(report, traces, self.window_setting)
                + (offer_to_continue(self.left) if self.left else "")), traces

    def _planner(self):
        return GoalPlanner(self.engine.reasoner.transport, self.engine, self.folders, self.window_setting.on)

    def _plan(self, goal, can_choose):
        """The command for a whole goal (M45), and what it leaves out. Raises GoalError with what to tell the user if there is none yet."""
        if not (self._live or self._local_model):
            raise GoalError(NO_MODEL_FOR_GOALS)
        planner = self._planner()
        try:
            plan = planner.plan(goal)
        except MissingKeyError:
            raise GoalError(NO_MODEL_FOR_GOALS) from None
        if plan.command is None:
            self.offer = plan.offer if can_choose else None
            raise GoalError(plan.offer.text if can_choose else "Several files fit this goal. Say more of the name.")
        return plan.command, plan.notes

    def answer(self, command):
        """The reply to one line that the user typed in an interactive session."""
        normalized = " ".join(command.lower().split())
        offer, self.offer = self.offer, None
        reply = offer.reply_to(command) if offer is not None else None
        if reply is not None:
            report, self.traces = self.run(command, can_continue=True, reply=reply)
            return report
        if offer is not None and normalized in ("n", "no"):
            return "OK. Nothing was changed."
        if normalized in TRACE_COMMANDS:  # never reaches the engine
            return format_trace_output(self.traces, as_json=normalized == "trace json")
        reply = self.settings(command)
        if reply is None:
            # Audit J3: run_command returns the traces even if the command raised, so 'trace' is never stale.
            reply, self.traces = self.run(command, can_continue=True)
            if reply.endswith("Nothing was changed."):
                reply += mistyped_word(command)
        return reply


def say_why_not(message):
    """Say why ARC does not start, in a message box if there is no terminal (pythonw.exe, ARC-Window.exe)."""
    if sys.stdout is None and sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "ARC", 0x30)  # a warning with an OK button
    else:
        print(message)


def main():
    """Main terminal interface for ARC"""
    raw_args = sys.argv[1:]
    live = "--live" in raw_args
    show_trace = "--trace" in raw_args
    trace_json = "--trace-json" in raw_args
    cmd_args = [arg for arg in raw_args if arg not in ("--live", "--local", "--window", "--trace", "--trace-json")]
    local_model, disclosure = None, OFFLINE_DISCLOSURE
    if live:
        disclosure = LIVE_DISCLOSURE if gemini_key_is_set() else NO_KEY_DISCLOSURE
    if "--local" in raw_args:
        if live:
            say_why_not("Use --live or --local, not both.")
            return
        try:
            local_model = local_model_name()
        except TransportError as exc:
            say_why_not(str(exc))
            return
        disclosure = LOCAL_DISCLOSURE.format(model=local_model)

    if sys.stdin is None and cmd_args:
        say_why_not("ARC can't ask you anything here, so it doesn't run commands. Start it without a command.")
        return
    if "--window" in raw_args or sys.stdin is None:  # without a terminal, only the window can ask
        if cmd_args or show_trace or trace_json:
            say_why_not("Use --window alone, or with --live or --local.")
            return
        try:
            from arc_window import show_window
            show_window(lambda approver: Session(approver, live, local_model), disclosure)
        except (ImportError, RuntimeError) as exc:
            say_why_not(f"ARC's window can't open here ({plain_line(exc)}). Start ARC without --window.")
        return

    session = Session(ConsoleApprover(open_without_asking=True), live, local_model)

    # One command given as arguments. It still asks for approval, so without a terminal nothing runs (M10).
    if cmd_args:
        command = " ".join(cmd_args).strip()
        settings_reply = session.settings(command)
        if settings_reply is not None:
            print(settings_reply)
        elif command:
            if live or local_model:
                print(disclosure)
            report, traces = session.run(command)
            print(report)
            if show_trace or trace_json:
                print()
                print(format_trace_output(traces, as_json=trace_json))
        return

    print("=" * 60)
    print(f"ARC {VERSION} - Action & Reasoning Core")
    print("=" * 60)
    print(disclosure)
    print()
    print("ARC is ready. Type what you want, 'help' for examples, or 'exit' to quit.")
    print()
    session.start(print)

    while True:
        try:
            # Get command from user
            command = input("> ").strip()
            
            if not command:
                continue

            if command.lower() in EXIT_COMMANDS:  # before the engine, which reads "close" as closing something
                print(GOODBYE)
                break

            print(session.answer(command))
            print()

        except (KeyboardInterrupt, EOFError):
            print("\n\nExiting ARC...")
            break
        except Exception as e:
            print(f"Error: {e}")
            print()


if __name__ == "__main__":
    main()
