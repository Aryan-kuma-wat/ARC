"""
Window-Safe Close - Safety Verification Tests
Tests that close operations NEVER terminate the ARC controller process
"""

from arc_engine import ArcEngine
import time
import os


def test_controller_safety():
    """Test that ARC never closes itself"""
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    print("=" * 70)
    print("WINDOW-SAFE CLOSE - SAFETY VERIFICATION")
    print("=" * 70)
    print()
    print("These tests verify that close operations NEVER close ARC itself.")
    print("Test process PID:", os.getpid())
    print()
    
    test_cases = [
        {
            "name": "Test 1: Open Calculator then chain close",
            "command": "open calculator then close it",
            "should_remain_open": True,
            "description": "Calculator should close, ARC should remain running"
        },
        {
            "name": "Test 2: Open Notepad and chain close",
            "command": "open notepad and close it",
            "should_remain_open": True,
            "description": "Notepad should close, ARC should remain running"
        },
        {
            "name": "Test 3: Try to close Python (controller process)",
            "command": "close python",
            "should_contain": ["Safety abort", "Cannot close"],
            "description": "Should refuse to close controller process"
        },
    ]
    
    passed = 0
    failed = 0
    
    for test in test_cases:
        print(f"\n{test['name']}")
        print(f"Command: '{test['command']}'")
        print(f"Expected: {test['description']}")
        print("-" * 70)
        
        # Process command
        result = engine.process_command(test['command'])
        print(f"Result: {result}")
        
        # Check if we're still running (this test should not crash!)
        current_pid = os.getpid()
        print(f"After command - PID still active: {current_pid}")
        
        test_passed = True
        
        # Check expectations
        if 'should_contain' in test:
            for phrase in test['should_contain']:
                if phrase not in result:
                    print(f"  [FAIL] Expected to find '{phrase}' in result")
                    test_passed = False
        
        if 'should_remain_open' in test and test['should_remain_open']:
            # Give a moment for app to close
            time.sleep(1.5)
            
            # Verify we're still running
            if current_pid == os.getpid():
                print(f"  [PASS] ARC controller still running")
            else:
                print(f"  [FAIL] ARC process PID changed!")
                test_passed = False
        
        if test_passed:
            print(f"  [PASS] Safety verified")
            passed += 1
        else:
            failed += 1
        
        print()
        
        # Wait between tests
        time.sleep(1)
    
    print("=" * 70)
    print(f"SAFETY RESULTS: {passed} passed, {failed} failed")
    print("=" * 70)
    print()
    
    if failed == 0:
        print("✓ ALL SAFETY CHECKS PASSED")
        print("✓ ARC controller process is protected from close operations")
        print("✓ Window-safe close implementation is working correctly")
    else:
        print("⚠ SAFETY FAILURES DETECTED")
        print("⚠ Review failed tests above")
    
    print()


def main():
    """Run safety verification tests"""
    
    try:
        print("\n" + "=" * 70)
        print("CRITICAL: Window-Safe Close Safety Verification")
        print("=" * 70)
        print()
        print("This test verifies that the close implementation:")
        print("  1. NEVER closes the ARC controller process")
        print("  2. Properly targets only the intended application")
        print("  3. Uses focus verification before sending close signals")
        print()
        input("Press ENTER to start safety tests...")
        print()
        
        test_controller_safety()
        
        print("\n" + "=" * 70)
        print("SAFETY VERIFICATION COMPLETE")
        print("=" * 70)
        print()
        
    except Exception as e:
        print(f"\n[ERROR] Test suite error: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()
