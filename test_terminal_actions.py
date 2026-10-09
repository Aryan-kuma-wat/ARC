"""
Terminal Action Verification Script - Milestone 1A
Tests that terminal actions and semantic intents function correctly without errors.
"""

from unittest.mock import patch
from arc_engine import ArcEngine
from intent_parser import IntentParser

@patch("observer.Observer.is_process_running", return_value=True)
def test_terminal_actions(mock_obs=None):
    """Test that terminal actions and semantic parsing function correctly"""
    
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    print("=" * 70)
    print("Terminal Action Verification Tests - Milestone 1A")
    print("=" * 70)
    print()
    
    test_cases = [
        # Test 1: "open new file in word"
        {
            "name": "Test 1: Open new file in word semantic parsing",
            "command": "open new file in word",
            "should_contain": ["Word was opened/prepared for creating a new file."],
            "should_not_contain": ["Could not find", "error", "didn't understand", "New file created successfully"],
        },
        
        # Test 2: Close tab safety check
        {
            "name": "Test 2: Close tab safety check",
            "command": "close tab",
            "should_contain": ["Close actions are disabled in development mode."],
            "should_not_contain": ["Could not find", "error"],
        },
    ]
    
    passed = 0
    failed = 0
    
    for test in test_cases:
        print(f"\n{test['name']}")
        print(f"Command: '{test['command']}'")
        print("-" * 70)
        
        result = engine.process_command(test['command'])
        print(f"Result: {result}")
        
        test_passed = True
        
        for phrase in test['should_contain']:
            if phrase not in result:
                print(f"  [FAIL] Expected to find '{phrase}' in result")
                test_passed = False
        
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
    print("Chain Parsing Tests")
    print("=" * 70)
    print()
    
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
        
        if intent == test['expected_intent'] or getattr(intent, 'goal', None) == test['expected_intent']:
            goal_str = getattr(intent, 'goal', intent)
            is_terminal = engine._is_terminal_intent(goal_str)
            print(f"  Intent Goal: {goal_str}")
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
    try:
        test_terminal_actions()
        test_chain_parsing()
        
        print("\n" + "=" * 70)
        print("VERIFICATION COMPLETE")
        print("=" * 70)
        print()
        
    except Exception as e:
        print(f"\n[ERROR] Test suite error: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()
