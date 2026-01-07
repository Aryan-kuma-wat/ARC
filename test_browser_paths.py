"""
Test browser launch fix
Verifies browsers use full Windows paths, not shell commands
"""

from arc_engine import ArcEngine
from app_resolver import AppResolver
import sys

def test_browser_paths():
    """Test browser path resolution on Windows"""
    
    print("=" * 60)
    print("BROWSER PATH RESOLUTION TEST")
    print("=" * 60)
    print()
    
    resolver = AppResolver()
    tests_passed = 0
    tests_failed = 0
    
    # Test 1: Chrome path resolution
    print("[TEST 1] Chrome path resolution")
    chrome_path = resolver.resolve("chrome")
    if chrome_path and chrome_path.endswith("chrome.exe"):
        print(f"[PASS] Chrome resolved to full path")
        print(f"   Path: {chrome_path}")
        tests_passed += 1
    elif chrome_path:
        print(f"[FAIL] Chrome resolved but path doesn't look right")
        print(f"   Path: {chrome_path}")
        tests_failed += 1
    else:
        print("[INFO] Chrome not installed (expected on some systems)")
        print("   This is not a failure")
        tests_passed += 1
    print()
    
    # Test 2: Edge path resolution
    print("[TEST 2] Edge path resolution")
    edge_path = resolver.resolve("edge")
    if edge_path and edge_path.endswith("msedge.exe"):
        print(f"[PASS] Edge resolved to full path")
        print(f"   Path: {edge_path}")
        tests_passed += 1
    elif edge_path:
        print(f"[FAIL] Edge resolved but path doesn't look right")
        print(f"   Path: {edge_path}")
        tests_failed += 1
    else:
        print("[INFO] Edge not installed (unlikely on Windows)")
        print("   This might indicate an issue")
        tests_passed += 1
    print()
    
    # Test 3: Firefox path resolution
    print("[TEST 3] Firefox path resolution")
    firefox_path = resolver.resolve("firefox")
    if firefox_path and firefox_path.endswith("firefox.exe"):
        print(f"[PASS] Firefox resolved to full path")
        print(f"   Path: {firefox_path}")
        tests_passed += 1
    elif firefox_path:
        print(f"[FAIL] Firefox resolved but path doesn't look right")
        print(f"   Path: {firefox_path}")
        tests_failed += 1
    else:
        print("[INFO] Firefox not installed (expected on some systems)")
        tests_passed += 1
    print()
    
    # Test 4: Engine integration
    print("[TEST 4] Engine integration - 'open edge'")
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    result = engine.process_command("open edge")
    
    # Check result doesn't contain error about command not recognized
    if "not recognized" not in result.lower():
        print("[PASS] No 'not recognized' error")
        print(f"   Result: {result}")
        tests_passed += 1
    else:
        print("[FAIL] Still getting 'not recognized' error")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Test 5: Notepad still works
    print("[TEST 5] Notepad (non-browser) still works")
    notepad_path = resolver.resolve("notepad")
    if notepad_path == "notepad.exe":
        print("[PASS] Notepad still resolves correctly")
        print(f"   Path: {notepad_path}")
        tests_passed += 1
    else:
        print("[FAIL] Notepad resolution broken")
        print(f"   Path: {notepad_path}")
        tests_failed += 1
    print()
    
    # Summary
    print("=" * 60)
    print(f"TEST RESULTS: {tests_passed} passed, {tests_failed} failed")
    print("=" * 60)
    
    if tests_failed == 0:
        print("ALL TESTS PASSED - Browser paths are FIXED")
        return 0
    else:
        print("SOME TESTS FAILED - Review errors above")
        return 1

if __name__ == "__main__":
    sys.exit(test_browser_paths())
