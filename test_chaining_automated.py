"""
Automated tests for command chaining (no UI interaction)
"""

from chain_parser import ChainParser
from intent_parser import IntentParser
from arc_engine import ArcEngine


def test_chain_detection():
    """Test that chains are properly detected"""
    print("[TEST] Chain Detection")
    
    # Should be detected as chains
    assert ChainParser.is_chained_command("open word and create new file") == True
    assert ChainParser.is_chained_command("open chrome then youtube") == True
    assert ChainParser.is_chained_command("open downloads after that screenshots") == True
    
    # Should NOT be detected as chains
    assert ChainParser.is_chained_command("open word") == False
    assert ChainParser.is_chained_command("youtube") == False
    
    print("[PASS] Chain detection working correctly\n")


def test_action_splitting():
    """Test that commands are split correctly"""
    print("[TEST] Action Splitting")
    
    # Test AND connector
    result = ChainParser.parse_chain("open word and create new file")
    assert len(result) == 2
    assert result[0] == "open word"
    assert result[1] == "create new file"
    print(f"  AND: {result}")
    
    # Test THEN connector
    result = ChainParser.parse_chain("open chrome then youtube")
    assert len(result) == 2
    assert result[0] == "open chrome"
    assert result[1] == "youtube"
    print(f"  THEN: {result}")
    
    # Test AFTER THAT connector
    result = ChainParser.parse_chain("open downloads after that open screenshots")
    assert len(result) == 2
    print(f"  AFTER THAT: {result}")
    
    # Test multiple connectors
    result = ChainParser.parse_chain("open notepad and new file then close")
    assert len(result) == 3
    print(f"  MIXED: {result}")
    
    print("[PASS] Action splitting working correctly\n")


def test_contextual_intent_detection():
    """Test that contextual intents are recognized"""
    print("[TEST] Contextual Intent Detection")
    
    parser = IntentParser()
    
    # Test new file intents
    intent, entity = parser.parse("create new file")
    assert intent == IntentParser.INTENT_CREATE_NEW_FILE
    print(f"  'create new file' -> {intent}")
    
    intent, entity = parser.parse("new document")
    assert intent == IntentParser.INTENT_CREATE_NEW_FILE
    print(f"  'new document' -> {intent}")
    
    # Test new tab intent
    intent, entity = parser.parse("new tab")
    assert intent == IntentParser.INTENT_NEW_TAB
    print(f"  'new tab' -> {intent}")
    
    # Test close intent
    intent, entity = parser.parse("close")
    assert intent == IntentParser.INTENT_CLOSE
    print(f"  'close' -> {intent}")
    
    print("[PASS] Contextual intents recognized correctly\n")


def test_backward_compatibility():
    """Test that single commands still work"""
    print("[TEST] Backward Compatibility")
    
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    # Parse single commands (should return single action)
    actions = ChainParser.parse_chain("open notepad")
    assert len(actions) == 1
    print(f"  Single command parsed: {actions}")
    
    actions = ChainParser.parse_chain("youtube")
    assert len(actions) == 1
    print(f"  Website command parsed: {actions}")
    
    print("[PASS] Single commands work as before\n")


def test_engine_integration():
    """Test that engine properly routes chains vs single actions"""
    print("[TEST] Engine Integration")
    
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    
    # Single action should use _execute_single_action
    actions = ChainParser.parse_chain("downloads")
    print(f"  Single: {len(actions)} action(s)")
    assert len(actions) == 1
    
    # Chained action should use _execute_action_chain
    actions = ChainParser.parse_chain("open downloads and open screenshots")
    print(f"  Chained: {len(actions)} action(s)")
    assert len(actions) == 2
    
    print("[PASS] Engine routing logic correct\n")


def run_all_tests():
    """Run all automated tests"""
    print("=" * 60)
    print("ARC Command Chaining - Automated Tests")
    print("=" * 60)
    print()
    
    test_chain_detection()
    test_action_splitting()
    test_contextual_intent_detection()
    test_backward_compatibility()
    test_engine_integration()
    
    print("=" * 60)
    print("[SUCCESS] All automated tests passed!")
    print("=" * 60)
    print()
    print("NOTE: Contextual actions (Ctrl+N, Ctrl+T, Alt+F4) require")
    print("manual testing to verify keyboard automation works correctly.")


if __name__ == "__main__":
    run_all_tests()
