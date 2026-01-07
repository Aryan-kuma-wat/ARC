"""
Test script to verify ARC V1 engine functionality
Tests core features without UI
"""

from arc_engine import ArcEngine
import sys

def test_engine():
    """Test all core engine features"""
    
    print("=" * 60)
    print("ARC V1 ENGINE TEST")
    print("=" * 60)
    print()
    
    engine = ArcEngine()
    tests_passed = 0
    tests_failed = 0
    
    # Test 1: Activation
    print("[TEST 1] Activation")
    engine.state = ArcEngine.STATE_ACTIVE
    if engine.is_active():
        print("[PASS] Engine activated")
        tests_passed += 1
    else:
        print("[FAIL] Engine not activated")
        tests_failed += 1
    print()
    
    # Test 2: File search (passport)
    print("[TEST 2] File Search - 'open passport'")
    result = engine.process_command("open passport")
    if "passport" in result.lower() or "found" in result.lower() or "opening" in result.lower():
        print("[PASS] File search executed")
        print(f"   Result: {result[:100]}...")
        tests_passed += 1
    else:
        print("[FAIL] File search failed")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Test 3: Application (notepad)
    print("[TEST 3] App Launch - 'open notepad'")
    result = engine.process_command("open notepad")
    if "notepad" in result.lower() or "opening" in result.lower():
        print("[PASS] App launch executed")
        print(f"   Result: {result}")
        tests_passed += 1
    else:
        print("[FAIL] App launch failed")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Test 4: Website (youtube)
    print("[TEST 4] Website - 'open youtube'")
    result = engine.process_command("open youtube")
    if "youtube" in result.lower() or "opening" in result.lower() or "brave" in result.lower():
        print("[PASS] Website opening executed")
        print(f"   Result: {result}")
        tests_passed += 1
    else:
        print("[FAIL] Website opening failed")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Test 5: Exit command
    print("[TEST 5] Exit Command")
    result = engine.process_command("exit")
    if "shut" in result.lower() or "goodbye" in result.lower():
        print("[PASS] Exit command recognized")
        print(f"   Result: {result}")
        tests_passed += 1
    else:
        print("[FAIL] Exit command not recognized")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Summary
    print("=" * 60)
    print(f"TEST RESULTS: {tests_passed} passed, {tests_failed} failed")
    print("=" * 60)
    
    if tests_failed == 0:
        print("ALL TESTS PASSED - ARC V1 Engine is STABLE")
        return 0
    else:
        print("SOME TESTS FAILED - Review errors above")
        return 1

if __name__ == "__main__":
    sys.exit(test_engine())
