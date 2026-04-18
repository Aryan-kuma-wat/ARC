"""
Test terminal action fix
"""

from arc_engine import ArcEngine

def test_terminal_actions():
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    tests = [
        ("open new file in word", "Should trigger new file, then STOP (no errors)"),
        ("open notepad then close", "Should open notepad, close it, then STOP"),
        ("open chrome then youtube", "Should open chrome, then youtube (non-terminal)"),
    ]
    
    for command, expected in tests:
        print(f"\nTest: '{command}'")
        print(f"Expected: {expected}")
        print("=" * 60)
        result = engine.process_command(command)
        print(result)
        print()

if __name__ == "__main__":
    test_terminal_actions()
