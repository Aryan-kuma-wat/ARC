"""
ARC - Action & Reasoning Core
Clean Terminal Interface - V1

A command-driven desktop automation system.
"""

import json
import sys
from arc_engine import ArcEngine
from permission import ConsoleApprover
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


def main():
    """Main terminal interface for ARC"""
    raw_args = sys.argv[1:]
    live = "--live" in raw_args
    show_trace = "--trace" in raw_args
    trace_json = "--trace-json" in raw_args
    cmd_args = [arg for arg in raw_args if arg not in ("--live", "--trace", "--trace-json")]

    engine = ArcEngine(live=live, plan_approver=ConsoleApprover())
    engine.state = ArcEngine.STATE_ACTIVE

    # One command given as arguments. It still asks for approval, so without a terminal nothing runs (M10).
    if cmd_args:
        command = " ".join(cmd_args).strip()
        if command:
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
