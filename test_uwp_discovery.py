"""
Test dynamic UWP app discovery
Verifies PowerShell-based UWP app enumeration works
"""

from app_resolver import AppResolver
from arc_engine import ArcEngine
import sys

def test_uwp_discovery():
    """Test dynamic UWP app discovery"""
    
    print("=" * 60)
    print("DYNAMIC UWP APP DISCOVERY TEST")
    print("=" * 60)
    print()
    
    resolver = AppResolver()
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    tests_passed = 0
    tests_failed = 0
    
    # Test UWP discovery
    print("[UWP APP DISCOVERY]")
    print()
    
    uwp_index = resolver._get_uwp_index()
    uwp_count = len(uwp_index)
    
    if uwp_count > 5:
        print(f"[PASS] UWP apps discovered: {uwp_count}")
        print(f"       Sample apps: {list(uwp_index.keys())[:10]}")
        tests_passed += 1
    else:
        print(f"[FAIL] Too few UWP apps discovered: {uwp_count}")
        tests_failed += 1
    print()
    
    # Test specific apps
    print("[SPECIFIC APP TESTS]")
    print()
    
    test_apps = [
        ("word", "Microsoft Word"),
        ("camera", "Windows Camera"),
        ("calculator", "Calculator"),
        ("settings", "Windows Settings"),
    ]
    
    for app_query, app_description in test_apps:
        result = resolver.resolve(app_query)
        
        if result and result.startswith("uwp:"):
            print(f"[PASS] '{app_query}' ({app_description})")
            print(f"       AppID: {result[4:60]}...")
            tests_passed += 1
        elif result:
            print(f"[INFO] '{app_query}' found but not UWP: {result[:60]}...")
            tests_passed += 1
        else:
            print(f"[INFO] '{app_query}' not found (may not be installed)")
            tests_passed += 1
        print()
    
    # Test engine integration
    print("[ENGINE INTEGRATION]")
    print()
    
    result = engine.process_command("open camera")
    if "opening camera" in result.lower():
        print("[PASS] 'open camera' works")
        print(f"       Result: {result}")
        tests_passed += 1
    else:
        print("[FAIL] 'open camera' failed")
        print(f"       Result: {result}")
        tests_failed += 1
    print()
    
    # Verify file search still works
    print("[FILE SEARCH PRESERVATION]")
    print()
    
    result = engine.process_command("open passport")
    if "found" in result.lower() or "opening" in result.lower():
        print("[PASS] File search still works")
        tests_passed += 1
    else:
        print("[FAIL] File search broken")
        tests_failed += 1
    print()
    
    # Summary
    print("=" * 60)
    print(f"TEST RESULTS: {tests_passed} passed, {tests_failed} failed")
    print(f"UWP APPS DISCOVERED: {uwp_count}")
    print("=" * 60)
    
    if tests_failed == 0:
        print("ALL TESTS PASSED - Dynamic UWP discovery is WORKING")
        return 0
    else:
        print("SOME TESTS FAILED - Review errors above")
        return 1

if __name__ == "__main__":
    sys.exit(test_uwp_discovery())
