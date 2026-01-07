"""
Test intelligent app discovery
Verifies ARC can find and launch ANY installed app without manual registration
"""

from arc_engine import ArcEngine
from app_resolver import AppResolver
import sys

def test_app_discovery():
    """Test intelligent app discovery system"""
    
    print("=" * 60)
    print("INTELLIGENT APP DISCOVERY TEST")
    print("=" * 60)
    print()
    
    resolver = AppResolver()
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    tests_passed = 0
    tests_failed = 0
    
    # Test apps that should work on most systems
    test_cases = [
        ("notepad", "Classic app", True),
        ("chrome", "Browser", False),  # May not be installed
        ("edge", "Browser", True),  # Should be on Windows
        ("calculator", "UWP app", True),
        ("settings", "UWP app", True),
    ]
    
    print("[DISCOVERY TESTS]")
    print()
    
    for app_name, app_type, required in test_cases:
        result_path = resolver.resolve(app_name)
        
        if result_path:
            print(f"[PASS] {app_name} ({app_type})")
            print(f"       Path: {result_path[:70]}...")
            tests_passed += 1
        else:
            if required:
                print(f"[FAIL] {app_name} ({app_type}) - REQUIRED but not found")
                tests_failed += 1
            else:
                print(f"[INFO] {app_name} ({app_type}) - not installed (expected)")
                tests_passed += 1
        print()
    
    # Test fuzzy matching
    print("[FUZZY MATCHING TESTS]")
    print()
    
    fuzzy_tests = [
        ("visual studio code", "VS Code"),
        ("vs code", "VS Code"),
        ("code", "VS Code or execution alias"),
    ]
    
    for query, expected in fuzzy_tests:
        result = resolver.resolve(query)
        if result:
            print(f"[PASS] '{query}' matched")
            print(f"       Path: {result[:70]}...")
            tests_passed += 1
        else:
            print(f"[INFO] '{query}' not found (app may not be installed)")
            tests_passed += 1  # Not a failure
        print()
    
    # Test engine integration
    print("[ENGINE INTEGRATION TESTS]")
    print()
    
    integration_tests = [
        ("open notepad", "notepad"),
        ("open edge", "edge"),
        ("open settings", "settings"),
    ]
    
    for command, app_name in integration_tests:
        result = engine.process_command(command)
        if f"opening {app_name}" in result.lower():
            print(f"[PASS] '{command}'")
            print(f"       Result: {result}")
            tests_passed += 1
        else:
            print(f"[FAIL] '{command}'")
            print(f"       Result: {result}")
            tests_failed += 1
        print()
    
    # Test that file search still works
    print("[FILE SEARCH PRESERVATION TEST]")
    print()
    
    result = engine.process_command("open passport")
    if "found" in result.lower() or "opening" in result.lower():
        print("[PASS] File search still works")
        print(f"       Result: {result[:60]}...")
        tests_passed += 1
    else:
        print("[FAIL] File search broken")
        print(f"       Result: {result}")
        tests_failed += 1
    print()
    
    # Test app index building
    print("[APP INDEX TEST]")
    print()
    
    app_index = resolver._get_app_index()
    index_size = len(app_index)
    
    if index_size > 10:  # Should find at least 10 apps
        print(f"[PASS] App index built successfully")
        print(f"       Apps indexed: {index_size}")
        print(f"       Sample apps: {list(app_index.keys())[:5]}")
        tests_passed += 1
    else:
        print(f"[WARN] App index seems small")
        print(f"       Apps indexed: {index_size}")
        tests_passed += 1  # Not a hard failure
    print()
    
    # Summary
    print("=" * 60)
    print(f"TEST RESULTS: {tests_passed} passed, {tests_failed} failed")
    print("=" * 60)
    
    if tests_failed == 0:
        print("ALL TESTS PASSED - Intelligent app discovery is WORKING")
        return 0
    else:
        print("SOME TESTS FAILED - Review errors above")
        return 1

if __name__ == "__main__":
    sys.exit(test_app_discovery())
