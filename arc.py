"""
ARC - Action & Reasoning Core
Clean Terminal Interface - V1

A command-driven desktop automation system.
"""

import sys
from arc_engine import ArcEngine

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


def main():
    """Main terminal interface for ARC"""
    raw_args = sys.argv[1:]
    live = "--live" in raw_args
    cmd_args = [arg for arg in raw_args if arg != "--live"]

    engine = ArcEngine(live=live)
    engine.state = ArcEngine.STATE_ACTIVE

    # Non-interactive CLI argument mode (for automated & controlled testing)
    if cmd_args:
        command = " ".join(cmd_args).strip()
        if command:
            if live:
                print(LIVE_DISCLOSURE)
            try:
                result = engine.process_command(command)
                print(result)
            except Exception as e:
                print(f"Error: {e}")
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
    print()
    
    while True:
        try:
            # Get command from user
            command = input("> ").strip()
            
            if not command:
                continue
            
            # Process command
            result = engine.process_command(command)
            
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
