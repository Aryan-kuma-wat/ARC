"""
Regression Tests - Milestone 1B
Verifies that all previously supported commands continue working as expected without regression.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from app_resolver import AppResolver
from arc_engine import ArcEngine
from executor import get_default_trusted_executable_roots
from tests.hermetic_support import use_executor_trusting


class TestRegression(unittest.TestCase):
    """Regression tests for existing supported ARC commands"""

    def setUp(self):
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_reg_")
        self._tmp_dir = tmp_dir
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        with open(os.path.join(tmp_dir, "Code.exe"), "wb") as f:
            f.write(b"MZ")
        resolver = AppResolver(
            trusted_roots=(tmp_dir, *get_default_trusted_executable_roots()),
            app_index={"visual studio code": os.path.join(tmp_dir, "Code.exe")},
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        self.engine = ArcEngine()
        self.engine.app_resolver = resolver
        self.engine.planner.app_resolver = resolver
        use_executor_trusting(self.engine, resolver)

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

    @patch("observer.Observer.is_process_running", return_value=True)
    @patch("executor.Executor.execute_app")
    @patch("app_resolver.AppResolver.resolve")
    def test_known_app_launch(self, mock_resolve, mock_exec_app, mock_obs_proc):
        """Test launching known apps continues working"""
        self.engine.state = ArcEngine.STATE_ACTIVE
        mock_resolve.return_value = os.path.join(self._tmp_dir, "Code.exe")
        mock_exec_app.return_value = (True, "Launched application")

        res = self.engine.process_command("open vscode")
        self.assertIn("Opening vscode...", res)

    @patch("observer.Observer.file_exists", return_value=True)
    @patch("executor.Executor.execute_file")
    @patch("file_resolver.FileResolver.resolve")
    def test_file_or_folder_launch(self, mock_resolve, mock_exec_file, mock_obs_file):
        """Test opening folders/files continues working"""
        self.engine.state = ArcEngine.STATE_ACTIVE
        mock_resolve.return_value = "C:\\Users\\test\\Desktop"
        mock_exec_file.return_value = (True, "Opened folder")

        res = self.engine.process_command("open desktop")
        self.assertIn("Opening desktop...", res)


if __name__ == "__main__":
    unittest.main()
