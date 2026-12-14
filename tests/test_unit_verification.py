"""
Unit Tests for Observer, Verifier, ExpectedState, and Status Semantics - Milestone 1B
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock
from app_resolver import AppResolver
from models import (
    ExpectedState, VerificationResult, ExecutionStatus, FailureCategory,
    ExecutionResult
)
from actions import AppLaunchAction, FileOpenAction, WebOpenAction, AppCloseAction, CreateFilePrepareAction
from observer import Observer
from verifier import Verifier


class TestUnitVerification(unittest.TestCase):
    """Unit tests for ExpectedState declarations, Observer, Verifier, and ExecutionStatus semantics"""

    def setUp(self):
        self.mock_observer = Observer()
        self.verifier = Verifier()
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_ver_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("notepad.exe", "WINWORD.EXE"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        self.app_resolver = AppResolver(
            trusted_roots=(tmp_dir,),
            app_index={
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
                "word": os.path.join(tmp_dir, "WINWORD.EXE"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )

    def test_expected_state_declarations(self):
        """Test ExpectedState generation across action classes"""
        app_action = AppLaunchAction(app_name="notepad", app_resolver=self.app_resolver)
        exp_app = app_action.get_expected_state()
        self.assertEqual(exp_app.process_name, "notepad.exe")
        self.assertTrue(exp_app.expect_process_running)
        self.assertFalse(exp_app.is_intermediate)

        file_action = FileOpenAction(path_ref="C:\\test.txt")
        file_action.resolved_path = "C:\\test.txt"
        exp_file = file_action.get_expected_state()
        self.assertEqual(exp_file.file_path, "C:\\test.txt")

        create_action = CreateFilePrepareAction(target_app="word", app_resolver=self.app_resolver)
        exp_create = create_action.get_expected_state()
        self.assertTrue(exp_create.is_intermediate)

    def test_verifier_success_match(self):
        """Test Verifier produces SUCCESS status on exact invariant match"""
        exp_state = ExpectedState(process_name="chrome.exe", expect_process_running=True)
        obs_data = {
            "telemetry_available": True,
            "process_checked": "chrome.exe",
            "process_running": True,
            "file_checked": None,
            "file_exists": None
        }
        res = self.verifier.verify(exp_state, obs_data, "AppLaunch")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIsNone(res.category)

    def test_verifier_partial_match(self):
        """Test Verifier produces PARTIAL status for intermediate state (is_intermediate=True)"""
        exp_state = ExpectedState(process_name="WINWORD.EXE", expect_process_running=True, is_intermediate=True)
        obs_data = {
            "telemetry_available": True,
            "process_checked": "WINWORD.EXE",
            "process_running": True
        }
        res = self.verifier.verify(exp_state, obs_data, "CreateFilePrepare")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.PARTIAL)
        self.assertIsNone(res.category)

    def test_verifier_failed_match(self):
        """Test Verifier produces FAILED status when process/file invariant is missing"""
        exp_state = ExpectedState(process_name="notepad.exe", expect_process_running=True)
        obs_data = {
            "telemetry_available": True,
            "process_checked": "notepad.exe",
            "process_running": False
        }
        res = self.verifier.verify(exp_state, obs_data, "AppLaunch")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.category, FailureCategory.APP_NOT_FOUND)

    def test_verifier_not_verified_semantics(self):
        """Test Verifier produces NOT_VERIFIED status when telemetry is unavailable"""
        exp_state = ExpectedState(process_name="custom.exe")
        obs_data = {
            "telemetry_available": False,
            "process_checked": "custom.exe",
            "process_running": None
        }
        res = self.verifier.verify(exp_state, obs_data, "CustomAction")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(res.category, FailureCategory.OBSERVATION_FAILED)
        self.assertFalse(res.telemetry_available)

    def test_execution_result_success_boolean_rules(self):
        """Test strict success boolean property rules"""
        res_success = ExecutionResult(status=ExecutionStatus.SUCCESS, message="OK")
        self.assertTrue(res_success.success)

        res_partial = ExecutionResult(status=ExecutionStatus.PARTIAL, message="Partial")
        self.assertFalse(res_partial.success)

        res_failed = ExecutionResult(status=ExecutionStatus.FAILED, message="Failed")
        self.assertFalse(res_failed.success)

        res_blocked = ExecutionResult(status=ExecutionStatus.BLOCKED, message="Blocked")
        self.assertFalse(res_blocked.success)

        res_not_ver = ExecutionResult(status=ExecutionStatus.NOT_VERIFIED, message="Not verified")
        self.assertFalse(res_not_ver.success)


if __name__ == "__main__":
    unittest.main()
