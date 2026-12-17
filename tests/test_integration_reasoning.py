"""
Integration tests for ARC Milestone 2A Reasoning Architecture & Intelligent Planning
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from app_resolver import AppResolver
from arc_engine import ArcEngine
from models import ExecutionStatus, FailureCategory, VerificationResult
from tests.hermetic_support import use_executor_trusting


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_ir_")
    testcase.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
    for name in ("notepad.exe", "calc.exe", "chrome.exe"):
        with open(os.path.join(tmp_dir, name), "wb") as f:
            f.write(b"MZ")
    resolver = AppResolver(
        trusted_roots=(tmp_dir,),
        app_index={
            "notepad": os.path.join(tmp_dir, "notepad.exe"),
            "calc": os.path.join(tmp_dir, "calc.exe"),
            "calculator": os.path.join(tmp_dir, "calc.exe"),
            "chrome": os.path.join(tmp_dir, "chrome.exe"),
        },
        start_menu_roots=[],
        install_roots=[],
        path_dirs=[],
        uwp_index={},
        enable_execution_alias=False,
    )
    engine.app_resolver = resolver
    engine.planner.app_resolver = resolver
    use_executor_trusting(engine, resolver)
    return engine


class TestIntegrationReasoning(unittest.TestCase):

    def setUp(self):
        self.engine = _attach_hermetic_apps(self, ArcEngine())
        self.engine.process_command("start")

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_fast_path_bypasses_reasoner(self, mock_verify, mock_observe, mock_launch):
        mock_launch.return_value = (True, "Notepad launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        with patch.object(self.engine.reasoner, 'propose', wraps=self.engine.reasoner.propose) as mock_propose:
            res = self.engine.process_command("open notepad")
            self.assertIn("notepad", res.lower())
            # Fast-path direct command must NOT invoke reasoner
            mock_propose.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_abstract_command_reasoning_and_execution(self, mock_verify, mock_observe, mock_launch):
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        res = self.engine.process_command("prepare dev environment")
        self.assertIn("calc", res.lower())
        self.assertEqual(self.engine.context_store.get_context().active_app, "notepad")

    def test_clarification_required_halts_execution(self):
        res = self.engine.process_command("open file")
        self.assertIn("Which file would you like to open?", res)
        self.assertIsNone(self.engine.context_store.get_context().last_execution_status)

    def test_unsupported_capability_halts_execution(self):
        res = self.engine.process_command("fly drone")
        self.assertIn("ARC does not support the requested capability", res)
        self.assertIsNone(self.engine.context_store.get_context().last_execution_status)

    def test_safety_freeze_blocks_reasoned_close_plan_upfront(self):
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            res_obj = self.engine.process_command_to_result("close chrome")
            self.assertEqual(res_obj.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res_obj.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.assertIn("disabled in development mode", res_obj.message)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_command_chain_compatibility(self, mock_verify, mock_observe, mock_launch):
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )

        res = self.engine.process_command("open notepad then open calc")
        self.assertIn("completed 2 actions", res.lower())

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_chain_preflight_blocks_early_actions_when_later_action_safety_blocked(self, mock_verify, mock_observe, mock_launch):
        """Verify early valid commands do not execute if a later command is statically safety-blocked"""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            self.engine.controller_mode = True
            res = self.engine.process_command("open notepad then close chrome")

            # Step 1 (open notepad) must NOT have executed
            mock_launch.assert_not_called()
            mock_observe.assert_not_called()
            mock_verify.assert_not_called()

            # Chain must report stopped at step 2 with safety reason and 0 completed actions
            self.assertIn("Chain stopped at step 2 of 2", res)
            self.assertIn("Completed: 0 actions", res)
            self.assertIn("Close actions are disabled in development mode", res)

    def test_unsupported_capability_classification_is_failed_not_safety_blocked(self):
        """Verify unsupported capabilities map to FAILED + ACTION_VALIDATION_FAILED, not SAFETY_BLOCKED"""
        res_obj = self.engine.process_command_to_result("fly drone")
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED)
        self.assertEqual(res_obj.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertFalse(res_obj.success)
        self.assertIn("ARC does not support the requested capability", res_obj.message)

    def test_genuine_safety_block_retains_blocked_and_safety_blocked_category(self):
        """Verify genuine safety blocks remain BLOCKED + SAFETY_BLOCKED"""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            res_obj = self.engine.process_command_to_result("close chrome")
            self.assertEqual(res_obj.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res_obj.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.assertFalse(res_obj.success)
            self.assertIn("Close actions are disabled in development mode", res_obj.message)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_chain_halts_on_ambiguous_context_reference(self, mock_verify, mock_observe, mock_launch):
        """Verify chain halts cleanly at step 2 when contextual reference is ambiguous"""
        mock_launch.return_value = (True, "App launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        mock_verify.return_value = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )
        ctx = self.engine.context_store.get_context()
        ctx.active_app = "notepad"
        ctx.last_referenced_file = "report.docx"

        res = self.engine.process_command("open calc then open it")

        # Step 1 executed
        self.assertEqual(mock_launch.call_count, 1)
        # Chain halted at step 2 due to ambiguous reference
        self.assertIn("Chain stopped at step 2 of 2", res)
        self.assertIn("Completed: 1 action", res)
        self.assertIn("Which item do you mean by 'it'?", res)
        self.assertIn("report.docx", res)

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_chain_halts_on_unavailable_context_reference(self, mock_verify, mock_observe, mock_launch):
        """Verify chain halts cleanly when contextual reference cannot be resolved"""
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict(os.environ, clean_env, clear=True):
            # M8.1: close must be authorized here, or the chain is (correctly) rejected earlier by the
            # whole-chain authorization check and the unavailable-context path is never reached.
            engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True))
            engine.process_command("start")
            engine.controller_mode = False
            engine.context_store.clear_context()

            res = engine.process_command("close it then open notepad")

            # Step 2 (open notepad) must NOT have executed
            mock_launch.assert_not_called()

            # Chain halted at step 1 due to unavailable foreground/context resolution
            self.assertIn("Chain stopped at step 1 of 2", res)
            self.assertIn("Completed: 0 actions", res)
            self.assertIn("unavailable", res.lower())

    @patch("executor.Executor.execute_app")
    @patch("app_closer.AppCloser.close_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_chain_with_valid_contextual_reference_succeeds(self, mock_verify, mock_observe, mock_close, mock_launch):
        """Verify chain preflight permits valid contextual references resolved via fresh foreground window"""
        from models import WindowDisplayState, WindowInfo
        from window_resolver import MockWindowResolver

        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict(os.environ, clean_env, clear=True):
            wr = MockWindowResolver()
            engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True, window_resolver=wr))
            engine.process_command("start")
            engine.controller_mode = False

            def _launch_with_fg(*args, **kwargs):

                # M8.2: the real Executor records the PID it started; this mocked launch reports 2001.

                engine.executor.last_launch_pid = 2001
                wr.add_window(WindowInfo(
                    hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
                    is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                    is_foreground=True,
                ))
                return (True, "Notepad launched")

            mock_launch.side_effect = _launch_with_fg
            # M8.2: "close it" is bound to the app launched by step 1, so the launch must report the PID
            # that owns the window being closed (2001, the window added by _launch_with_fg).
            mock_observe.return_value = {
                "telemetry_available": True, "process_running": True, "process_checked": "notepad.exe",
                "app_launch_outcome": {"process_telemetry_available": True, "new_pid": True, "new_pids": [2001]},
            }
            mock_verify.return_value = VerificationResult(
                verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
            )

            res = engine.process_command("open notepad then close it")
            self.assertIn("completed 2 actions", res.lower())
            mock_launch.assert_called_once()
            self.assertIsNone(wr.get_window_by_hwnd(101))
            mock_close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
