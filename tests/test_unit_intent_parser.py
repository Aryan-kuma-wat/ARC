"""
Unit Tests for IntentParser - Milestone 1A
Tests semantic intent parsing structure without firing OS processes.
"""

import unittest
from intent_parser import IntentParser
from models import Intent


class TestUnitIntentParser(unittest.TestCase):
    """Unit tests verifying IntentParser semantic classification and dataclass output"""

    def setUp(self):
        self.parser = IntentParser()

    def test_open_chrome_intent(self):
        """Test 'open chrome' intent structure"""
        intent = self.parser.parse("open chrome")
        self.assertIsInstance(intent, Intent)
        self.assertIn(intent.goal, [IntentParser.INTENT_OPEN_TARGET, IntentParser.INTENT_OPEN_APP])
        self.assertEqual(intent.entities.get("target"), "chrome")

    def test_open_youtube_intent(self):
        """Test 'open youtube' intent structure"""
        intent = self.parser.parse("open youtube")
        self.assertIsInstance(intent, Intent)
        self.assertEqual(intent.goal, IntentParser.INTENT_OPEN_WEBSITE)
        self.assertTrue(intent.constraints.get("browser_target"))
        self.assertEqual(intent.entities.get("website"), "youtube")

    def test_open_arc_project_intent(self):
        """Test 'open my ARC project' intent structure"""
        intent = self.parser.parse("open my ARC project")
        self.assertIsInstance(intent, Intent)
        self.assertEqual(intent.goal, IntentParser.INTENT_OPEN_TARGET)
        self.assertEqual(intent.entities.get("target"), "my arc project")
        self.assertFalse(intent.constraints.get("browser_target"))

    def test_open_new_file_in_word_semantic_parser(self):
        """
        CRITICAL TEST: 'open new file in word'
        Must NOT be classified as website/browser navigation.
        Must preserve target app 'word' and goal 'CREATE_NEW_FILE'.
        """
        intent = self.parser.parse("open new file in word")
        self.assertIsInstance(intent, Intent)
        
        # 1. Assert NOT classified as website or browser navigation
        self.assertNotEqual(intent.goal, IntentParser.INTENT_OPEN_WEBSITE)
        self.assertNotEqual(intent.goal, IntentParser.INTENT_OPEN_IN_BROWSER)
        self.assertFalse(intent.constraints.get("browser_target"))
        
        # 2. Assert target application is Word
        self.assertEqual(intent.entities.get("target_app"), "word")
        self.assertEqual(intent.context.get("app"), "word")
        
        # 3. Assert goal represents creating/preparing new file
        self.assertEqual(intent.goal, IntentParser.INTENT_CREATE_NEW_FILE)

    def test_open_youtube_in_edge_browser_specification(self):
        """Test 'open youtube in edge' is correctly classified as browser targeting"""
        intent = self.parser.parse("open youtube in edge")
        self.assertIsInstance(intent, Intent)
        self.assertEqual(intent.goal, IntentParser.INTENT_OPEN_IN_BROWSER)
        self.assertEqual(intent.entities.get("website"), "youtube")
        self.assertEqual(intent.entities.get("browser"), "edge")
        self.assertTrue(intent.constraints.get("browser_target"))

    def test_close_app_intent(self):
        """Test 'close chrome' intent structure"""
        intent = self.parser.parse("close chrome")
        self.assertIsInstance(intent, Intent)
        self.assertEqual(intent.goal, IntentParser.INTENT_CLOSE_APP)
        self.assertEqual(intent.entities.get("target_app"), "chrome")

    def test_invalid_command_intent(self):
        """Test empty or unknown commands"""
        intent_empty = self.parser.parse("")
        self.assertEqual(intent_empty.goal, IntentParser.INTENT_UNKNOWN)
        
        intent_spaces = self.parser.parse("   ")
        self.assertEqual(intent_spaces.goal, IntentParser.INTENT_UNKNOWN)

    def test_legacy_tuple_property(self):
        """Test backward-compatibility legacy_tuple property"""
        intent = self.parser.parse("open notepad")
        legacy = intent.legacy_tuple
        self.assertIsInstance(legacy, tuple)
        self.assertEqual(len(legacy), 2)
        self.assertEqual(legacy[0], IntentParser.INTENT_OPEN_TARGET)
        self.assertEqual(legacy[1], "notepad")


if __name__ == "__main__":
    unittest.main()
