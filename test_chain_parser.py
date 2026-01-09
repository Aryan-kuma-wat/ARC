"""
Unit tests for ChainParser
"""

from chain_parser import ChainParser


def test_single_action():
    """Test that single actions are returned as-is"""
    result = ChainParser.parse_chain("open word")
    assert result == ["open word"], f"Expected ['open word'], got {result}"
    print("[PASS] Single action test passed")


def test_and_connector():
    """Test 'and' connector"""
    result = ChainParser.parse_chain("open word and create new file")
    assert result == ["open word", "create new file"], f"Expected 2 actions, got {result}"
    print("[PASS] AND connector test passed")


def test_then_connector():
    """Test 'then' connector"""
    result = ChainParser.parse_chain("open chrome then youtube")
    assert result == ["open chrome", "youtube"], f"Expected 2 actions, got {result}"
    print("[PASS] THEN connector test passed")


def test_after_that_connector():
    """Test 'after that' connector"""
    result = ChainParser.parse_chain("open notepad after that create new file")
    assert result == ["open notepad", "create new file"], f"Expected 2 actions, got {result}"
    print("[PASS] AFTER THAT connector test passed")


def test_multiple_connectors():
    """Test mixed connectors"""
    result = ChainParser.parse_chain("open chrome and go to youtube then close")
    assert len(result) == 3, f"Expected 3 actions, got {len(result)}: {result}"
    assert result[0] == "open chrome"
    assert result[1] == "go to youtube"
    assert result[2] == "close"
    print("[PASS] Multiple connectors test passed")


def test_case_insensitive():
    """Test case insensitivity"""
    result = ChainParser.parse_chain("open word AND create new file")
    assert result == ["open word", "create new file"], f"Expected 2 actions, got {result}"
    print("[PASS] Case insensitive test passed")


def test_is_chained():
    """Test chain detection"""
    assert ChainParser.is_chained_command("open word and create file") == True
    assert ChainParser.is_chained_command("open word then youtube") == True
    assert ChainParser.is_chained_command("open word") == False
    print("[PASS] Chain detection test passed")


def test_folder_chains():
    """Test folder chaining"""
    result = ChainParser.parse_chain("open downloads and open screenshots")
    assert result == ["open downloads", "open screenshots"], f"Expected 2 actions, got {result}"
    print("[PASS] Folder chain test passed")


def run_all_tests():
    """Run all chain parser tests"""
    print("=" * 60)
    print("Running ChainParser Tests")
    print("=" * 60)
    print()
    
    test_single_action()
    test_and_connector()
    test_then_connector()
    test_after_that_connector()
    test_multiple_connectors()
    test_case_insensitive()
    test_is_chained()
    test_folder_chains()
    
    print()
    print("=" * 60)
    print("[SUCCESS] All tests passed!")
    print("=" * 60)



if __name__ == "__main__":
    run_all_tests()
