"""
Test script for CLOSE application functionality
Tests closing apps, "close this", and chained commands
"""

from arc_engine import ArcEngine
import time


def test_close_functionality():
    """Test various close scenarios"""
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    print("=" * 60)
    print("TESTING ARC CLOSE FUNCTIONALITY")
    print("=" * 60)
    print()
    
    # Test 1: Open and close in chain
    print("Test 1: Open and close notepad in chain")
    print("-" * 60)
    result = engine.process_command("open notepad and close it")
    print(f"Result: {result}")
    print()
    time.sleep(2)
    
    # Test 2: Open app, then close by name
    print("Test 2: Open notepad, then close by name")
    print("-" * 60)
    result = engine.process_command("open notepad")
    print(f"Open result: {result}")
    time.sleep(2)
    
    result = engine.process_command("close notepad")
    print(f"Close result: {result}")
    print()
    time.sleep(2)
    
    # Test 3: Try closing app that's not running
    print("Test 3: Close non-running app")
    print("-" * 60)
    result = engine.process_command("close chrome")
    print(f"Result: {result}")
    print()
    
    # Test 4: Open chrome and close this
    print("Test 4: Open chrome then close this")
    print("-" * 60)
    result = engine.process_command("open chrome and close this")
    print(f"Result: {result}")
    print()
    time.sleep(2)
    
    # Test 5: Test close this without context
    print("Test 5: Close this without context")
    print("-" * 60)
    result = engine.process_command("close this")
    print(f"Result: {result}")
    print()
    
    print("=" * 60)
    print("TESTS COMPLETED")
    print("=" * 60)


if __name__ == "__main__":
    print("\nStarting close functionality tests...")
    print("Note: Some tests will open and close apps. Please don't interact during testing.\n")
    input("Press ENTER to begin tests...")
    
    test_close_functionality()
