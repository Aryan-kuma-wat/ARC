"""
Regression Tests - Milestone 1A
Verifies that all previously supported commands continue working as expected without regression.
"""

import unittest
from unittest.mock import patch, MagicMock
from arc_engine import ArcEngine


class TestRegression(unittest.TestCase):
    """Regression tests for existing supported ARC commands"""

    def setUp(self):
        self.engine = ArcEngine()

    def test_activation_and_exit(self):
        """Test 'start' activation and 'exit' shutdown flow"""
        self.assertEqual(self.engine.state, ArcEngine.STATE_INACTIVE)
        
        # Activate
        res = self.engine.process_command("start")
        self.assertEqual(res, "ARC online. Awaiting commands.")
        self.assertEqual(self.engine.state, ArcEngine.STATE_ACTIVE)
        
        # Already active
        res_active = self.engine.process_command("start")
        self.assertEqual(res_active, "ARC is already active.")
        
        # Exit
        res_exit = self.engine.process_command("exit")
        self.assertEqual(res_exit, "Shutting down. Goodbye.")
        self.assertEqual(self.engine.state, ArcEngine.STATE_INACTIVE)

    @patch("executor.Executor.execute_app")
    @patch("app_resolver.AppResolver.resolve")
    def test_known_app_launch(self, mock_resolve, mock_exec_app):
        """Test launching known apps continues working"""
        self.engine.state = ArcEngine.STATE_ACTIVE
        mock_resolve.return_value = "C:\\Program Files\\Microsoft VS Code\\Code.exe"
        mock_exec_app.return_value = (True, "Launched application")

        res = self.engine.process_command("open vscode")
        self.assertIn("Opening vscode...", res)

    @patch("executor.Executor.execute_file")
    @patch("file_resolver.FileResolver.resolve")
    def test_file_or_folder_launch(self, mock_resolve, mock_exec_file):
        """Test opening folders/files continues working"""
        self.engine.state = ArcEngine.STATE_ACTIVE
        mock_resolve.return_value = "C:\\Users\\test\\Desktop"
        mock_exec_file.return_value = (True, "Opened folder")

        res = self.engine.process_command("open desktop")
        self.assertIn("Opening desktop...", res)


if __name__ == "__main__":
    unittest.main()
