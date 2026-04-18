"""
ARC - Action & Reasoning Core
Clean Terminal Interface - V1

A command-driven desktop automation system.
"""

from arc_engine import ArcEngine


def main():
    """Main terminal interface for ARC"""
    engine = ArcEngine()
    
    print("=" * 60)
    print("ARC - Action & Reasoning Core")
    print("=" * 60)
    print()
    
    # Auto-activate
    engine.state = ArcEngine.STATE_ACTIVE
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
                
        except KeyboardInterrupt:
            print("\n\nExiting ARC...")
            break
        except Exception as e:
            print(f"Error: {e}")
            print()


if __name__ == "__main__":
    main()
