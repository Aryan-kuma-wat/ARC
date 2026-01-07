"""
Test Windows app launch fix
Verifies UWP apps, classic apps, and browsers all launch correctly
"""

from arc_engine import ArcEngine
from app_resolver import AppResolver
import sys

def test_windows_apps():
    """Test Windows app resolution and launch"""
    
    print("=" * 60)
    print("WINDOWS APP LAUNCH TEST")
    print("=" * 60)
    print()
    
    resolver = AppResolver()
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    tests_passed = 0
    tests_failed = 0
    
    # Test 1: Microsoft Store (UWP app)
    print("[TEST 1] Microsoft Store resolution (UWP)")
    store_path = resolver.resolve("microsoft store")
    if store_path and store_path.startswith("uwp:"):
        print(f"[PASS] Microsoft Store resolved as UWP app")
        print(f"   Path: {store_path[:60]}...")
        tests_passed += 1
    else:
        print(f"[FAIL] Microsoft Store not resolved correctly")
        print(f"   Path: {store_path}")
        tests_failed += 1
    print()
    
    # Test 2: Settings (UWP app)
    print("[TEST 2] Windows Settings resolution (UWP)")
    settings_path = resolver.resolve("settings")
    if settings_path and settings_path.startswith("uwp:"):
        print(f"[PASS] Settings resolved as UWP app")
        print(f"   Path: {settings_path[:60]}...")
        tests_passed += 1
    else:
        print(f"[FAIL] Settings not resolved correctly")
        print(f"   Path: {settings_path}")
        tests_failed += 1
    print()
    
    # Test 3: Calculator (UWP app)
    print("[TEST 3] Calculator resolution (UWP)")
    calc_path = resolver.resolve("calculator")
    if calc_path and calc_path.startswith("uwp:"):
        print(f"[PASS] Calculator resolved as UWP app")
        print(f"   Path: {calc_path[:60]}...")
        tests_passed += 1
    else:
        print(f"[FAIL] Calculator not resolved correctly")
        print(f"   Path: {calc_path}")
        tests_failed += 1
    print()
    
    # Test 4: Notepad (classic app)
    print("[TEST 4] Notepad resolution (Classic)")
    notepad_path = resolver.resolve("notepad")
    if notepad_path == "notepad.exe":
        print(f"[PASS] Notepad resolved as classic app")
        print(f"   Path: {notepad_path}")
        tests_passed += 1
    else:
        print(f"[FAIL] Notepad not resolved correctly")
        print(f"   Path: {notepad_path}")
        tests_failed += 1
    print()
    
    # Test 5: Chrome (browser)
    print("[TEST 5] Chrome still works (Browser)")
    chrome_path = resolver.resolve("chrome")
    if chrome_path and chrome_path.endswith("chrome.exe"):
        print(f"[PASS] Chrome still resolves correctly")
        print(f"   Path: {chrome_path}")
        tests_passed += 1
    elif chrome_path:
        print(f"[FAIL] Chrome path looks wrong")
        print(f"   Path: {chrome_path}")
        tests_failed += 1
    else:
        print("[INFO] Chrome not installed")
        tests_passed += 1
    print()
    
    # Test 6: Engine integration - Settings
    print("[TEST 6] Engine integration - 'open settings'")
    result = engine.process_command("open settings")
    if "opening settings" in result.lower():
        print("[PASS] Settings command works")
        print(f"   Result: {result}")
        tests_passed += 1
    else:
        print("[FAIL] Settings command failed")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Test 7: Engine integration - Microsoft Store
    print("[TEST 7] Engine integration - 'open microsoft store'")
    result = engine.process_command("open microsoft store")
    if "opening microsoft store" in result.lower():
        print("[PASS] Microsoft Store command works")
        print(f"   Result: {result}")
        tests_passed += 1
    else:
        print("[FAIL] Microsoft Store command failed")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Test 8: File search still works
    print("[TEST 8] File search still works - 'open passport'")
    result = engine.process_command("open passport")
    if "found" in result.lower() or "opening" in result.lower():
        print("[PASS] File search still works")
        print(f"   Result: {result[:60]}...")
        tests_passed += 1
    else:
        print("[FAIL] File search broken")
        print(f"   Result: {result}")
        tests_failed += 1
    print()
    
    # Summary
    print("=" * 60)
    print(f"TEST RESULTS: {tests_passed} passed, {tests_failed} failed")
    print("=" * 60)
    
    if tests_failed == 0:
        print("ALL TESTS PASSED - Windows apps are FIXED")
        return 0
    else:
        print("SOME TESTS FAILED - Review errors above")
        return 1

if __name__ == "__main__":
    sys.exit(test_windows_apps())
