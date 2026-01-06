"""
ARC - Desktop Control Chatbot
A text-based chatbot for controlling your Windows desktop

Usage:
    python arc.py
    
Commands:
    start           - Activate ARC
    exit/shutdown   - Deactivate and exit ARC
    open [target]   - Open an application, file, folder, or website
    
Examples:
    open notepad
    open calculator
    open desktop
    open downloads
    open youtube
    open https://github.com
"""

import sys
from arc_engine import ArcEngine


def main():
    """Main entry point for ARC chatbot"""
    
    print("=" * 60)
    print("ARC - Desktop Control Chatbot")
    print("=" * 60)
    print()
    print("Type 'start' to activate ARC")
    print("Type 'exit' or 'shutdown' to quit")
    print()
    print("Once active, you can:")
    print("  - Open applications: 'open notepad', 'launch calculator'")
    print("  - Open files/folders: 'open desktop', 'open downloads'")
    print("  - Open websites: 'open youtube', 'open google.com'")
    print()
    print("=" * 60)
    print()
    
    # Initialize ARC engine
    engine = ArcEngine()
    
    # Main interaction loop
    try:
        while True:
            # Get user input
            try:
                user_input = input("You: ").strip()
            except EOFError:
                break
            
            if not user_input:
                continue
            
            # Process command
            response = engine.process_command(user_input)
            
            # Display response
            print(f"ARC: {response}")
            print()
            
            # Check for exit
            if "Shutting down" in response or "Goodbye" in response:
                break
    
    except KeyboardInterrupt:
        print("\n\nARC: Interrupted. Shutting down.")
    
    finally:
        print("\nARC: Session ended.")


if __name__ == "__main__":
    main()
