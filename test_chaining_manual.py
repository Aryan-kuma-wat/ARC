"""
Manual test script for command chaining feature
"""

from arc_engine import ArcEngine


def test_chaining():
    """Test command chaining with manual verification"""
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE  # Auto-activate
    
    print("=" * 60)
    print("Testing ARC Command Chaining")
    print("=" * 60)
    print()
    
    test_commands = [
        # Single commands (backward compatibility)
        ("open notepad", "Should open Notepad (single action)"),
        
        # Simple chaining
        ("open notepad and create new file", "Should open Notepad, then trigger Ctrl+N"),
        ("open chrome and new tab", "Should open Chrome, then trigger Ctrl+T"),
        
        # Multiple connectors
        ("open downloads and open screenshots", "Should open both folders sequentially"),
        
        # Website chaining
        ("open chrome then youtube", "Should open Chrome, then navigate to YouTube"),
    ]
    
    for i, (command, description) in enumerate(test_commands, 1):
        print(f"\n[TEST {i}] {command}")
        print(f"Expected: {description}")
        print("-" * 60)
        
        result = engine.process_command(command)
        print(result)
        print()
        
        input("Press Enter to continue to next test...")
    
    print()
    print("=" * 60)
    print("Testing Complete")
    print("=" * 60)


if __name__ == "__main__":
    print("NOTE: Some tests require user observation")
    print("Watch what happens on your screen for each command")
    print()
    input("Press Enter to start tests...")
    print()
    
    test_chaining()
