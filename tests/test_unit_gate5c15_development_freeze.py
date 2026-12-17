"""
ARC Gate 5C.15 — Development Safety Freeze Bypass Remediation Unit Tests
100% Offline, Deterministic, Zero-Network Tests with Mocked Execution Boundaries.

Verifies:
1. Category A: Contextual Close Bypass in Multi-Step Chains (Gate 5C.14 Finding 1)
   - "Open Notepad, then close it"
   - "Open Calculator and close it"
   - "Open Notepad then close it"
   - "Open Calculator, then close it"
   - "Open Notepad and then close it"
   - "Open Notepad, then close" (bare close)
2. Category B: Explicit Close in Multi-Step Chains
   - "Open Notepad and close Notepad"
   - "Open Calculator then close Calculator"
3. Category C: Multi-Step (3+ steps) Chains with Close in Middle or Beginning
   - "Open Notepad, then close it, then open Calculator"
   - "close it, then open Notepad"
4. Category D: Development Mode Configuration Modes
   - ANTIGRAVITY_AGENT in os.environ
   - engine.controller_mode = True (independent of os.environ)
5. Category E: Entry-Point Parity
   - process_command vs process_command_to_result
6. Category F: Strict Boundary & Zero-Side-Effect Invariants
   - mock_app_exec.call_count == 0 (0 launches)
   - mock_close.call_count == 0 (0 closes)
   - ExecutionEngine.execute_plan.call_count == 0
   - ContextStore mutations == 0 (active_app and last_opened_app remain None)
   - Completed: 0 actions in output
   - Status is ExecutionStatus.BLOCKED, category is FailureCategory.SAFETY_BLOCKED
7. Category G: Normal Mode Affirmative Preservation
   - Normal mode (no ANTIGRAVITY_AGENT, controller_mode=False) preserves full contextual chaining
   - "Open Notepad, then close it" completes 2 actions successfully
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from app_resolver import AppResolver
from models import (
    Context,
    ExecutionStatus,
    FailureCategory,
    Intent,
    ProposalStatus,
    ReasoningProposal,
    VerificationResult,
)
from intent_parser import IntentParser
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from executor import Executor
from app_closer import AppCloser
from verifier import Verifier
from observer import Observer
from tests.hermetic_support import use_executor_trusting


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c15_")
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


class BaseGate5C15TestCase(unittest.TestCase):
    """Base setup with sanitized environment and mocked execution boundaries."""

    def setUp(self):
        self.clean_env = dict(os.environ)
        self.clean_env.pop("ANTIGRAVITY_AGENT", None)
        self.env_patcher = patch.dict(os.environ, self.clean_env, clear=True)
        self.env_patcher.start()

        self.mock_app_exec = MagicMock(return_value=(True, "launched"))
        self.mock_close = MagicMock(return_value=(True, "closed"))
        self.mock_is_running = MagicMock(return_value=True)

        self.mock_verify_res = VerificationResult(
            verified=True,
            status=ExecutionStatus.SUCCESS,
            category=None,
            details="Verified mock",
        )

        self.exec_patcher = patch.object(Executor, "execute_app", self.mock_app_exec)
        self.close_patcher = patch.object(AppCloser, "close_app", self.mock_close)
        self.running_patcher = patch.object(AppCloser, "is_process_running", self.mock_is_running)
        self.obs_running_patcher = patch.object(Observer, "is_process_running", return_value=True)
        self.obs_check_patcher = patch.object(Observer, "_check_process_running_once", return_value=True)
        self.verify_patcher = patch.object(Verifier, "verify", return_value=self.mock_verify_res)
        self.subp_run_patcher = patch("subprocess.run", return_value=MagicMock(returncode=0, stdout=""))
        self.subp_popen_patcher = patch("subprocess.Popen", return_value=MagicMock())

        self.exec_patcher.start()
        self.close_patcher.start()
        self.running_patcher.start()
        self.obs_running_patcher.start()
        self.obs_check_patcher.start()
        self.verify_patcher.start()
        self.subp_run_patcher.start()
        self.subp_popen_patcher.start()

        self.engine = _attach_hermetic_apps(self, ArcEngine())
        self.engine.state = ArcEngine.STATE_ACTIVE

    def tearDown(self):
        self.subp_popen_patcher.stop()
        self.subp_run_patcher.stop()
        self.verify_patcher.stop()
        self.obs_check_patcher.stop()
        self.obs_running_patcher.stop()
        self.running_patcher.stop()
        self.close_patcher.stop()
        self.exec_patcher.stop()
        self.env_patcher.stop()


class TestGate5C15DevelopmentFreezeChains(BaseGate5C15TestCase):
    """Category A & B & C: Development-mode safety freeze across all chain types."""

    def _assert_zero_execution_blocked(self, result, cmd, expected_failed_step="close"):
        """Verify that a chain was blocked with exactly 0 executions and 0 side effects."""
        self.assertEqual(result.status, ExecutionStatus.BLOCKED, f"Expected BLOCKED for '{cmd}', got {result.status}")
        self.assertEqual(result.failure_category, FailureCategory.SAFETY_BLOCKED)
        self.assertIn("Close actions are disabled in development mode.", result.message)
        self.assertIn("Completed: 0 actions", result.message)
        self.mock_app_exec.assert_not_called()
        self.mock_close.assert_not_called()
        ctx = self.engine.context_store.get_context()
        self.assertIsNone(ctx.active_app, f"Context active_app was mutated for '{cmd}': {ctx.active_app}")
        self.assertIsNone(ctx.last_opened_app, f"Context last_opened_app was mutated for '{cmd}': {ctx.last_opened_app}")

    def test_contextual_close_chains_blocked_env_var(self):
        """Contextual close in chained commands blocked before Step 1 under ANTIGRAVITY_AGENT."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_cases = [
            "Open Notepad, then close it",
            "Open Calculator and close it",
            "Open Notepad then close it",
            "Open Calculator, then close it",
            "Open Notepad, and close it",
            "Open Notepad and then close it",
            "Open Notepad, and then close it",
            "Open Notepad, then close",
        ]

        for cmd in test_cases:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                result = self.engine.process_command_to_result(cmd)
                self._assert_zero_execution_blocked(result, cmd)

    def test_contextual_close_chains_blocked_controller_mode_flag(self):
        """Contextual close in chained commands blocked when controller_mode=True (no env var)."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = True

        test_cases = [
            "Open Notepad, then close it",
            "Open Calculator and close it",
            "Open Notepad then close it",
            "Open Calculator, then close it",
            "Open Notepad, and close it",
            "Open Notepad and then close it",
            "Open Notepad, and then close it",
        ]

        for cmd in test_cases:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                result = self.engine.process_command_to_result(cmd)
                self._assert_zero_execution_blocked(result, cmd)

    def test_repeated_connector_with_close_fails_closed(self):
        """Repeated connector 'and and' with close fails closed as malformed with 0 execution."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        cmd = "Open Notepad and and close it"
        result = self.engine.process_command_to_result(cmd)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("Malformed command", result.message)
        self.mock_app_exec.assert_not_called()
        self.mock_close.assert_not_called()

    def test_explicit_close_chains_blocked(self):
        """Explicit close in chained commands blocked before Step 1."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_cases = [
            "Open Notepad and close Notepad",
            "Open Calculator then close Calculator",
            "Open Chrome, then close Chrome",
        ]

        for cmd in test_cases:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                result = self.engine.process_command_to_result(cmd)
                self._assert_zero_execution_blocked(result, cmd)

    def test_multi_step_chain_with_close_in_middle_or_beginning(self):
        """Multi-step (3+ steps) chain rejects entire sequence upfront with 0 launches."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_cases = [
            "Open Notepad, then close it, then open Calculator",
            "Open Notepad, then close Notepad, then open Calculator",
            "close it, then open Notepad",
            "close Notepad, then open Calculator",
        ]

        for cmd in test_cases:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                result = self.engine.process_command_to_result(cmd)
                self._assert_zero_execution_blocked(result, cmd)

    def test_spy_execution_engine_plan_never_called(self):
        """ExecutionEngine.execute_plan is never called when safety freeze triggers."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        with patch.object(self.engine.execution_engine, "execute_plan", wraps=self.engine.execution_engine.execute_plan) as spy_exec_plan:
            result = self.engine.process_command_to_result("Open Notepad, then close it")
            self.assertEqual(result.status, ExecutionStatus.BLOCKED)
            spy_exec_plan.assert_not_called()
            self.mock_app_exec.assert_not_called()
            self.mock_close.assert_not_called()


class TestGate5C15EntryPointParity(BaseGate5C15TestCase):
    """Category E: Entry-point parity between process_command and process_command_to_result."""

    def test_entry_points_identical_behavior(self):
        """Both entry points return matching blocked messages and 0 executions."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_commands = [
            "Open Notepad, then close it",
            "Open Calculator and close it",
            "Open Notepad and close Notepad",
            "Open Notepad, then close",
        ]

        for cmd in test_commands:
            with self.subTest(command=cmd):
                # 1. process_command_to_result
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                res_obj = self.engine.process_command_to_result(cmd)
                self.assertEqual(res_obj.status, ExecutionStatus.BLOCKED)
                self.assertIn("Close actions are disabled in development mode.", res_obj.message)
                self.assertIn("Completed: 0 actions", res_obj.message)
                self.mock_app_exec.assert_not_called()
                self.mock_close.assert_not_called()

                # 2. process_command
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                str_msg = self.engine.process_command(cmd)
                self.assertIn("Close actions are disabled in development mode.", str_msg)
                self.assertIn("Completed: 0 actions", str_msg)
                self.mock_app_exec.assert_not_called()
                self.mock_close.assert_not_called()


class TestGate5C15SingleCommandSafetyFreeze(BaseGate5C15TestCase):
    """Single close commands remain strictly blocked in development mode."""

    def test_single_close_commands_blocked(self):
        """Direct and contextual single close commands blocked under development mode."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_cases = [
            "close it",
            "close Notepad",
            "close",
            "close tab",
            "terminate Calculator",
            "kill Calculator",
        ]

        for cmd in test_cases:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.BLOCKED)
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
                self.assertIn("Close actions are disabled in development mode.", res.message)
                self.mock_close.assert_not_called()

                # Test process_command entry point
                msg = self.engine.process_command(cmd)
                self.assertIn("Close actions are disabled in development mode.", msg)
                self.mock_close.assert_not_called()


class TestGate5C15NormalModePreservation(BaseGate5C15TestCase):
    """Category G: Affirmative command execution in normal (non-development) mode."""

    def setUp(self):
        super().setUp()
        self.engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True))
        self.engine.state = ArcEngine.STATE_ACTIVE
        self.engine.controller_mode = False

    def test_normal_mode_contextual_chain_executes_fully(self):
        """In normal mode, 'Open Notepad, then close Notepad' uses AppCloser and 'Open Notepad, then close it' uses foreground WindowCloseAction."""
        from models import WindowDisplayState, WindowInfo
        from window_resolver import MockWindowResolver

        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = False

        # Explicit named close uses AppCloser
        result_named = self.engine.process_command_to_result("Open Notepad, then close Notepad")
        self.assertEqual(result_named.status, ExecutionStatus.SUCCESS, f"Failed: {result_named.message}")
        self.assertIn("Completed 2 actions successfully", result_named.message)
        self.assertEqual(self.mock_app_exec.call_count, 1)
        self.assertEqual(self.mock_close.call_count, 1)

        # Contextual "close it" uses fresh foreground WindowCloseAction (never falls back to AppCloser)
        wr = MockWindowResolver()
        eng_win = _attach_hermetic_apps(self, ArcEngine(allow_close=True, window_resolver=wr))
        eng_win.state = ArcEngine.STATE_ACTIVE
        eng_win.controller_mode = False

        def _launch_fg(*args, **kwargs):

            # M8.2: the real Executor records the PID it started; this mocked launch reports 2001.

            eng_win.executor.last_launch_pid = 2001
            wr.add_window(WindowInfo(
                hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "launched")

        self.mock_app_exec.reset_mock()
        self.mock_close.reset_mock()
        self.mock_app_exec.side_effect = _launch_fg
        # M8.2: "close it" is bound to step 1's launch, so the launch must report the PID (2001) that owns
        # the window _launch_fg adds; the verifier is mocked, the launch observation is not.
        with patch("observer.Observer._observe_app_launch_outcome", return_value={
            "process_telemetry_available": True, "already_running": False, "candidate_pids": [2001],
            "new_pids": [2001], "new_pid": True}):
            result = eng_win.process_command_to_result("Open Notepad, then close it")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, f"Failed: {result.message}")
        self.assertIn("Completed 2 actions successfully", result.message)
        self.assertEqual(self.mock_app_exec.call_count, 1)
        self.mock_close.assert_not_called()
        self.assertIsNone(wr.get_window_by_hwnd(101))

    def test_normal_mode_affirmative_chains_execute(self):
        """In normal mode, affirmative chains execute without interference."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = False

        cmd = "Open Calculator and open Chrome"
        result = self.engine.process_command_to_result(cmd)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS, f"Failed: {result.message}")
        self.assertIn("Completed 2 actions successfully", result.message)
        self.assertEqual(self.mock_app_exec.call_count, 2)
        self.mock_close.assert_not_called()

    def test_normal_mode_single_close_executes(self):
        """In normal mode, explicit close action executes."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = False

        cmd = "close Notepad"
        result = self.engine.process_command_to_result(cmd)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS, f"Failed: {result.message}")
        self.assertEqual(self.mock_close.call_count, 1)


if __name__ == "__main__":
    unittest.main()
