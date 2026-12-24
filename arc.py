"""
ARC - Action & Reasoning Core
Clean Terminal Interface - V1

A command-driven desktop automation system.
"""

import json
import sys
from arc_engine import ArcEngine
from file_access import ApprovedFolders, FileAccessError, default_folder_suggestions
from saved_sites import SavedSiteError, SavedSites
from permission import ApprovalDecision, ConsoleApprover, PermissionRequest, PlanStep, show_text
from trace_report import render_traces, traces_to_export

TRACE_COMMANDS = ("trace", "trace json")

LIVE_DISCLOSURE = (
    "[Online / Live Reasoning Mode]\n"
    "Live Gemini reasoning is enabled.\n"
    "User commands and permitted context may be transmitted to an external provider.\n"
    "API usage may incur costs. Local validation and execution controls remain active."
)

OFFLINE_DISCLOSURE = (
    "[Offline / Direct Execution Mode]\n"
    "ARC is running in offline direct execution mode. No external network requests will be made."
)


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
    "Say 'open <name>' to open one. ARC still shows the address and asks first.\n"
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


def offer_default_folders(approved, approver, suggestions=None):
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
            print("Saved.", end=" ")
        else:
            approved.save()
            print("No folder is approved.", end=" ")
        print("Type 'folders' to change this at any time.\n")
    except FileAccessError as exc:
        print(f"{exc}\n")


def main():
    """Main terminal interface for ARC"""
    raw_args = sys.argv[1:]
    live = "--live" in raw_args
    show_trace = "--trace" in raw_args
    trace_json = "--trace-json" in raw_args
    cmd_args = [arg for arg in raw_args if arg not in ("--live", "--trace", "--trace-json")]

    approver = ConsoleApprover()
    approved_folders = ApprovedFolders.load()
    engine = ArcEngine(live=live, plan_approver=approver, allow_files=True, approved_folders=approved_folders,
                       saved_sites=SavedSites.load())
    engine.state = ArcEngine.STATE_ACTIVE

    # One command given as arguments. It still asks for approval, so without a terminal nothing runs (M10).
    if cmd_args:
        command = " ".join(cmd_args).strip()
        settings_reply = handle_folders_command(command, approved_folders, approver)
        if settings_reply is None:
            settings_reply = handle_sites_command(command, engine)
        if settings_reply is not None:
            print(settings_reply)
        elif command:
            if live:
                print(LIVE_DISCLOSURE)
            before = _trace_ids(engine)
            try:
                result = engine.process_command(command)
                print(result)
            except Exception as e:
                print(f"Error: {e}")
            if show_trace or trace_json:
                print()
                print(format_trace_output(_traces_since(engine, before), as_json=trace_json))
        return

    print("=" * 60)
    print("ARC - Action & Reasoning Core")
    print("=" * 60)
    if live:
        print(LIVE_DISCLOSURE)
    else:
        print(OFFLINE_DISCLOSURE)
    print()
    print("ARC is ready. Type commands or 'exit' to quit.")
    print("Type 'trace' to see what the last command did, or 'trace json' to export it.")
    print()
    if approved_folders.load_error:
        print(approved_folders.load_error + "\n")
    offer_default_folders(approved_folders, approver)
    last_traces = []
    
    while True:
        try:
            # Get command from user
            command = input("> ").strip()
            
            if not command:
                continue

            # Trace inspection is handled here and never reaches the engine
            normalized = " ".join(command.lower().split())
            if normalized in TRACE_COMMANDS:
                print(format_trace_output(last_traces, as_json=normalized == "trace json"))
                print()
                continue

            settings_reply = handle_folders_command(command, approved_folders, approver)
            if settings_reply is None:
                settings_reply = handle_sites_command(command, engine)
            if settings_reply is not None:
                print(settings_reply + "\n")
                continue

            # Process command
            before = _trace_ids(engine)
            try:
                result = engine.process_command(command)
            finally:
                # Audit J3: refresh even if the command raised, so 'trace' never shows a stale command.
                last_traces = _traces_since(engine, before)
            
            # Print result
            print(result)
            print()
            
            # Check for exit
            if command.lower() in ['exit', 'quit', 'close']:
                break
                
        except (KeyboardInterrupt, EOFError):
            print("\n\nExiting ARC...")
            break
        except Exception as e:
            print(f"Error: {e}")
            print()


if __name__ == "__main__":
    main()
