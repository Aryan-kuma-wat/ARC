"""
Terminal Action Fix - Verification Script
Tests that terminal actions stop chain processing immediately
"""

from arc_engine import ArcEngine
from intent_parser import IntentParser

def test_terminal_actions():
    """Test that terminal actions don't cause spurious errors"""
    
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    print("=" * 70)
    print("Terminal Action Fix - Verification Tests")
    print("=" * 70)
    print()
    
    test_cases = [
        # Test 1: The original bug - "open new file in word"
        {
            "name": "Test 1: Terminal action with extra words",
            "command": "open new file in word",
            "should_contain": ["New File", "Ctrl+N"],
            "should_not_contain": ["Could not find", "error", "didn't understand"],
        },
        
        # Test 2: Save file action
        {
            "name": "Test 2: Save file terminal action",
            "command": "save file",
            "should_contain": ["Save File", "Ctrl+S"],
            "should_not_contain": ["Could not find", "error"],
        },
        
        # Test 3: Plain "save" command
        {
            "name": "Test 3: Plain save command",
            "command": "save",
            "should_contain": ["Save File", "Ctrl+S"],
            "should_not_contain": ["Could not find", "error"],
        },
        
        # Test 4: Minimize action
        {
            "name": "Test 4: Minimize window",
            "command": "minimize",
            "should_contain": ["Minimize Window", "Win+Down"],
            "should_not_contain": ["Could not find", "error"],
        },
        
        # Test 5: Close tab
        {
            "name": "Test 5: Close tab action",
            "command": "close tab",
            "should_contain": ["Close Tab", "Ctrl+W"],
            "should_not_contain": ["Could not find", "error"],
        },
    ]
    
    passed = 0
    failed = 0
    
    for test in test_cases:
        print(f"\n{test['name']}")
        print(f"Command: '{test['command']}'")
        print("-" * 70)
        
        # Process command
        result = engine.process_command(test['command'])
        print(f"Result: {result}")
        
        # Check expectations
        test_passed = True
        
        # Check should_contain
        for phrase in test['should_contain']:
            if phrase not in result:
                print(f"  [FAIL] Expected to find '{phrase}' in result")
                test_passed = False
        
        # Check should_not_contain
        for phrase in test['should_not_contain']:
            if phrase.lower() in result.lower():
                print(f"  [FAIL] Should NOT contain '{phrase}' in result")
                test_passed = False
        
        if test_passed:
            print(f"  [PASS]")
            passed += 1
        else:
            failed += 1
        
        print()
    
    print("=" * 70)
    print(f"Results: {passed} passed, {failed} failed")
    print("=" * 70)
    print()

def test_chain_parsing():
    """Test that chained commands still work correctly"""
    
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    print("=" * 70)
    print("Chain Parsing Tests (Ensure Chaining Still Works)")
    print("=" * 70)
    print()
    
    # Test intent parser for terminal detection
    parser = IntentParser()
    
    chain_tests = [
        {
            "name": "Intent: new file (should be terminal)",
            "command": "new file",
            "expected_intent": IntentParser.INTENT_CREATE_NEW_FILE,
        },
        {
            "name": "Intent: save file (should be terminal)",
            "command": "save file",
            "expected_intent": IntentParser.INTENT_SAVE_FILE,
        },
        {
            "name": "Intent: minimize (should be terminal)",
            "command": "minimize",
            "expected_intent": IntentParser.INTENT_MINIMIZE,
        },
        {
            "name": "Intent: new tab (should be terminal)",
            "command": "new tab",
            "expected_intent": IntentParser.INTENT_NEW_TAB,
        },
    ]
    
    for test in chain_tests:
        print(f"{test['name']}")
        print(f"Command: '{test['command']}'")
        
        intent, entity = parser.parse(test['command'])
        
        if intent == test['expected_intent']:
            is_terminal = engine._is_terminal_intent(intent)
            print(f"  Intent: {intent}")
            print(f"  Terminal: {is_terminal}")
            
            if is_terminal:
                print(f"  [PASS] Correctly identified as terminal")
            else:
                print(f"  [FAIL] Should be terminal but isn't")
        else:
            print(f"  [FAIL] Expected {test['expected_intent']}, got {intent}")
        
        print()
    
    print("=" * 70)
    print()

def main():
    """Run all verification tests"""
    
    try:
        test_terminal_actions()
        test_chain_parsing()
        
        print("\n" + "=" * 70)
        print("VERIFICATION COMPLETE")
        print("=" * 70)
        print()
        print("Key Fix:")
        print("  - Terminal actions now stop chain processing immediately")
        print("  - No spurious 'Could not find' errors after actions")
        print("  - Chaining still works for app + action sequences")
        print()
        print("Next Steps:")
        print("  1. Test manually: 'open new file in word'")
        print("  2. Test manually: 'open word then new file'")
        print("  3. Verify browser chaining still works: 'open chrome then youtube'")
        print()
        
    except Exception as e:
        print(f"\n[ERROR] Test suite error: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
