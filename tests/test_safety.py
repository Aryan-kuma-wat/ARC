"""
Safety Tests - Milestone 1A
Verifies Close Safety Freeze and High-Risk action enforcement in development mode.
"""

import os
import unittest
from arc_engine import ArcEngine
from actions import AppCloseAction
from models import RiskLevel


class TestCloseSafety(unittest.TestCase):
    """Test suite verifying Close Safety Freeze protections"""

    def setUp(self):
        # Enforce ANTIGRAVITY_AGENT environment mode
        os.environ['ANTIGRAVITY_AGENT'] = '1'
        self.engine = ArcEngine()
        self.engine.state = ArcEngine.STATE_ACTIVE

    def test_controller_mode_detected(self):
        """Verify controller mode safety freeze is active"""
        self.assertTrue(self.engine.controller_mode)

    def test_close_command_blocked(self):
        """Verify 'close' command is blocked in development mode"""
        response = self.engine.process_command("close")
        self.assertEqual(response, "Close actions are disabled in development mode.")

    def test_close_app_command_blocked(self):
        """Verify 'close chrome' is blocked in development mode"""
        response = self.engine.process_command("close chrome")
        self.assertEqual(response, "Close actions are disabled in development mode.")

    def test_close_tab_command_blocked(self):
        """Verify 'close tab' is blocked in development mode"""
        response = self.engine.process_command("close tab")
        self.assertEqual(response, "Close actions are disabled in development mode.")

    def test_close_action_validation_fails(self):
        """Verify AppCloseAction.validate() fails directly when in controller mode"""
        action = AppCloseAction(app_name="python")
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Close actions are disabled in development mode.", msg)

    def test_app_close_action_risk_level_is_high(self):
        """Verify AppCloseAction risk level is HIGH"""
        action = AppCloseAction(app_name="chrome")
        self.assertEqual(action.risk_level, RiskLevel.HIGH)


if __name__ == "__main__":
    unittest.main()
