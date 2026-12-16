"""
Integration Tests for ARC Pipeline - Milestone 1B
Tests the full Intent -> Plan -> Action -> Execute -> ExpectedState -> Observe -> Verify -> Trace -> ExecutionResult pipeline using OS mocks.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from app_resolver import AppResolver
from arc_engine import ArcEngine
from executor import get_default_trusted_executable_roots
from models import ExecutionResult, ExecutionStatus


class TestIntegrationPipeline(unittest.TestCase):
    """Integration tests for the ARC pipeline using OS mocks"""

    def setUp(self):
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_pipe_")
        self._tmp_dir = tmp_dir
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("notepad.exe", "calc.exe", "chrome.exe", "WINWORD.EXE"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        resolver = AppResolver(
            trusted_roots=(tmp_dir, *get_default_trusted_executable_roots()),
            app_index={
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
                "calc": os.path.join(tmp_dir, "calc.exe"),
                "calculator": os.path.join(tmp_dir, "calc.exe"),
                "chrome": os.path.join(tmp_dir, "chrome.exe"),
                "word": os.path.join(tmp_dir, "WINWORD.EXE"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        self.engine = ArcEngine()
        self.engine.app_resolver = resolver
        self.engine.planner.app_resolver = resolver
        self.engine.state = ArcEngine.STATE_ACTIVE

    @patch("observer.Observer.is_process_running", return_value=True)
    @patch("executor.Executor.execute_app")
    @patch("app_resolver.AppResolver.resolve")
    def test_open_chrome_pipeline(self, mock_resolve, mock_exec_app, mock_obs_proc):
        """Test 'open chrome' pipeline execution"""
        mock_resolve.return_value = os.path.join(self._tmp_dir, "chrome.exe")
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

    # M6.4.1: launch-delta verification needs pre/post process snapshots showing a NEW pid per launch
    # M6.4.3: realistic non-empty snapshots (pre, post, liveness re-check) per launch
    @patch("observer.time.sleep")
    @patch("observer.Observer._get_running_processes", side_effect=[
        [(4, "system")], [(4, "system"), (9001, "notepad.exe")], [(4, "system"), (9001, "notepad.exe")],
        [(4, "system"), (9001, "notepad.exe")], [(4, "system"), (9001, "notepad.exe"), (9002, "calc.exe")],
        [(4, "system"), (9001, "notepad.exe"), (9002, "calc.exe")],
    ])
    @patch("observer.Observer.is_process_running", return_value=True)
    @patch("executor.Executor.execute_app")
    @patch("app_resolver.AppResolver.resolve")
    def test_command_chaining_pipeline(self, mock_resolve, mock_exec_app, mock_obs_proc, mock_procs, mock_sleep):
        """Test multi-step command chaining: 'open notepad then open calc'"""
        mock_resolve.side_effect = lambda app: f"C:\\Windows\\System32\\{app}.exe"
        mock_exec_app.return_value = (True, "Launched application")

        result_msg = self.engine.process_command("open notepad then open calc")
        self.assertIn("Completed 2 actions successfully", result_msg)
        self.assertEqual(mock_exec_app.call_count, 2)


if __name__ == "__main__":
    unittest.main()
