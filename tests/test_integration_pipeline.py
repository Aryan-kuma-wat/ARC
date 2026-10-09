"""
Integration Tests for ARC Pipeline - Milestone 1B
Tests the full Intent -> Plan -> Action -> Execute -> ExpectedState -> Observe -> Verify -> Trace -> ExecutionResult pipeline using OS mocks.
"""

import unittest
from unittest.mock import patch, MagicMock
from arc_engine import ArcEngine
from models import ExecutionResult, ExecutionStatus


class TestIntegrationPipeline(unittest.TestCase):
    """Integration tests for the ARC pipeline using OS mocks"""

    def setUp(self):
        self.engine = ArcEngine()
        self.engine.state = ArcEngine.STATE_ACTIVE

    @patch("observer.Observer.is_process_running", return_value=True)
    @patch("executor.Executor.execute_app")
    @patch("app_resolver.AppResolver.resolve")
    def test_open_chrome_pipeline(self, mock_resolve, mock_exec_app, mock_obs_proc):
        """Test 'open chrome' pipeline execution"""
        mock_resolve.return_value = "C:\\Program Files\\Google\\Chrome\\chrome.exe"
        mock_exec_app.return_value = (True, "Launched application")

        result = self.engine.process_command_to_result("open chrome")
        self.assertIn("Opening chrome...", result.message)
        self.assertIsNotNone(result.trace_id)
        mock_exec_app.assert_called_once()

    @patch("observer.Observer.is_process_running", return_value=True)
    @patch("executor.Executor.execute_website")
    @patch("web_resolver.WebResolver.resolve")
    def test_open_youtube_pipeline(self, mock_web_resolve, mock_exec_web, mock_obs_proc):
        """Test 'open youtube' pipeline execution"""
        mock_web_resolve.return_value = ("https://youtube.com", "C:\\Program Files\\BraveSoftware\\Brave-Browser\\Application\\brave.exe")
        mock_exec_web.return_value = (True, "Opened in browser")

        result = self.engine.process_command_to_result("open youtube")
        self.assertIn("Opening youtube in default browser...", result.message)
        self.assertIsNotNone(result.trace_id)
        mock_exec_web.assert_called_once()

    @patch("observer.Observer.is_process_running", return_value=True)
    @patch("executor.Executor.execute_app")
    @patch("app_resolver.AppResolver.resolve")
    def test_open_new_file_in_word_accurate_reporting_and_status(self, mock_resolve, mock_exec_app, mock_obs_proc):
        """
        Integration test for 'open new file in word':
        - Accurately reports 'Word was opened/prepared for creating a new file.'
        - Asserts status is ExecutionStatus.PARTIAL
        - Asserts canonical result.success is False (document creation incomplete)
        """
        mock_resolve.return_value = "C:\\Program Files\\Microsoft Office\\root\\Office16\\WINWORD.EXE"
        mock_exec_app.return_value = (True, "Launched application")

        result = self.engine.process_command_to_result("open new file in word")
        
        # 1. Assert PARTIAL status and success=False
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertFalse(result.success)
        
        # 2. Assert accurate reporting message
        self.assertIn("Word was opened/prepared for creating a new file.", result.message)
        self.assertIn("The document itself was not created.", result.message)
        self.assertNotIn("New file created successfully", result.message)

    @patch("observer.Observer.is_process_running", return_value=True)
    @patch("executor.Executor.execute_app")
    @patch("app_resolver.AppResolver.resolve")
    def test_command_chaining_pipeline(self, mock_resolve, mock_exec_app, mock_obs_proc):
        """Test multi-step command chaining: 'open notepad then open calc'"""
        mock_resolve.side_effect = lambda app: f"C:\\Windows\\System32\\{app}.exe"
        mock_exec_app.return_value = (True, "Launched application")

        result_msg = self.engine.process_command("open notepad then open calc")
        self.assertIn("Completed 2 actions successfully", result_msg)
        self.assertEqual(mock_exec_app.call_count, 2)


if __name__ == "__main__":
    unittest.main()
