"""
ARC - Action & Reasoning Core
Clean Terminal Interface - V1

A command-driven desktop automation system.
"""

import sys
from arc_engine import ArcEngine


def main():
    """Main terminal interface for ARC"""
    engine = ArcEngine()
    
    # Auto-activate
    engine.state = ArcEngine.STATE_ACTIVE

    # Non-interactive CLI argument mode (for automated & controlled testing)
    if len(sys.argv) > 1:
        command = " ".join(sys.argv[1:]).strip()
        if command:
            try:
                result = engine.process_command(command)
                print(result)
            except Exception as e:
                print(f"Error: {e}")
        return

    print("=" * 60)
    print("ARC - Action & Reasoning Core")
    print("=" * 60)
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
