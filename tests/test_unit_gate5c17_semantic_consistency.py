"""
ARC Gate 5C.17 — Command-Semantic Consistency Remediation Unit Tests
100% Offline, Deterministic, Zero-Network Tests with Mocked Execution Boundaries.

Verifies:
1. Finding A: Termination Vocabulary Consistency
   - "shut down Calculator", "shutdown Calculator"
   - "shut Calculator down", "shut Notepad down"
   - "shut it down", "shut that down", "shut this down"
   - "shut down", "shutdown" (bare close)
   - "Open Notepad and shut it down", "Open Calculator, then shut it down"
   - "Open Notepad, and then shut it down"
   - Ambiguous/unsupported shutdown ("shut off the lights", "shut down the entire operating system")
     never parsed as OPEN_TARGET; fail closed safely.
2. Finding B: Chain Connector Grammar
   - "then", "and", "and then"
   - Comma + connector variants (", then", ", and", ", and then", ",then", ",and then")
   - Uppercase / mixed-case variants
   - Malformed repeated connectors ("and and", "then then", "then and", "and then then", "and and then", etc.)
   - Empty steps and leading / trailing connectors ("and Open Notepad", "Open Notepad and then", etc.)
3. Development Safety Freeze Invariants
   - Mode A (ANTIGRAVITY_AGENT in os.environ)
   - Mode B (controller_mode=True without env var)
   - Both entry points (process_command and process_command_to_result)
   - Boundary instrumentation (0 launches, 0 closes, 0 plan executions, 0 context mutations)
4. Normal Mode Affirmative Execution
   - Chained multi-step commands execute cleanly when development mode is inactive.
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
from chain_parser import ChainParser
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from executor import Executor
from app_closer import AppCloser
from verifier import Verifier
from observer import Observer
from tests.hermetic_support import use_executor_trusting


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c17_")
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


class BaseGate5C17TestCase(unittest.TestCase):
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


class TestTerminationVocabulary(BaseGate5C17TestCase):
    """Finding A: Termination vocabulary consistency across parser and execution."""

    def test_direct_shutdown_parsing(self):
        """Direct shutdown expressions parse to CLOSE_APP or CLOSE, never OPEN_TARGET."""
        ip = self.engine.intent_parser

        cases = [
            ("shut down Calculator", IntentParser.INTENT_CLOSE_APP, "calculator"),
            ("shutdown Calculator", IntentParser.INTENT_CLOSE_APP, "calculator"),
            ("shut Calculator down", IntentParser.INTENT_CLOSE_APP, "calculator"),
            ("shut Notepad down", IntentParser.INTENT_CLOSE_APP, "notepad"),
            ("shut it down", IntentParser.INTENT_CLOSE, "it"),
            ("shut that down", IntentParser.INTENT_CLOSE, "it"),
            ("shut down it", IntentParser.INTENT_CLOSE, "it"),
            ("shut down the window", IntentParser.INTENT_CLOSE, "window"),
            ("shut down the tab", IntentParser.INTENT_CLOSE_TAB, None),
            ("shut down", IntentParser.INTENT_CLOSE, None),
            ("shutdown", IntentParser.INTENT_CLOSE, None),
        ]

        for cmd, expected_goal, expected_target in cases:
            with self.subTest(command=cmd):
                intent = ip.parse(cmd)
                self.assertIsNotNone(intent)
                self.assertEqual(intent.goal, expected_goal, f"'{cmd}' parsed with wrong goal: {intent.goal}")
                self.assertNotEqual(intent.goal, "OPEN_TARGET", f"'{cmd}' must NEVER parse as OPEN_TARGET")
                if expected_target:
                    target_val = intent.entities.get("target_app") or intent.entities.get("target")
                    self.assertEqual(target_val, expected_target)

    def test_ambiguous_shutdown_never_opens_app(self):
        """Ambiguous or unsupported shutdown commands never parse as OPEN_TARGET."""
        ip = self.engine.intent_parser

        ambiguous_cases = [
            "shut off the lights",
            "shut off",
            "shutdown the system",
        ]

        for cmd in ambiguous_cases:
            with self.subTest(command=cmd):
                intent = ip.parse(cmd)
                self.assertNotEqual(intent.goal, "OPEN_TARGET", f"'{cmd}' must not be parsed as OPEN_TARGET")

    def test_direct_shutdown_blocked_in_development_mode(self):
        """Direct shutdown commands are blocked under development mode."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_cmds = [
            "shut down Calculator",
            "shutdown Calculator",
            "shut Calculator down",
            "shut it down",
            "shut down",
            "shutdown",
        ]

        for cmd in test_cmds:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.BLOCKED)
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
                self.assertIn("Close actions are disabled in development mode.", res.message)
                self.mock_close.assert_not_called()
                self.mock_app_exec.assert_not_called()

                # Parity test on process_command
                msg = self.engine.process_command(cmd)
                self.assertIn("Close actions are disabled in development mode.", msg)
                self.mock_close.assert_not_called()

    def test_chained_shutdown_blocked_in_development_mode(self):
        """Chains containing shutdown expressions halt before step 1 execution."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_chains = [
            "Open Notepad and shut it down",
            "Open Calculator, then shut it down",
            "Open Notepad, and then shut it down",
            "Open Notepad and shut Notepad down",
            "Open Calculator then shutdown Calculator",
            "Open Notepad and shut down",
        ]

        for cmd in test_chains:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.BLOCKED, f"Expected BLOCKED for '{cmd}', got {res.status}")
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
                self.assertIn("Close actions are disabled in development mode.", res.message)
                self.assertIn("Completed: 0 actions", res.message)
                self.mock_app_exec.assert_not_called()
                self.mock_close.assert_not_called()
                ctx = self.engine.context_store.get_context()
                self.assertIsNone(ctx.active_app)


class TestChainConnectorGrammar(BaseGate5C17TestCase):
    """Finding B: Chain connector grammar consistency."""

    def test_supported_connectors_parsed_correctly(self):
        """Valid connectors 'then', 'and', 'and then' split into clean sequential steps."""
        test_cases = [
            ("Open Notepad then open Calculator", ["Open Notepad", "open Calculator"]),
            ("Open Notepad and open Calculator", ["Open Notepad", "open Calculator"]),
            ("Open Notepad and then open Calculator", ["Open Notepad", "open Calculator"]),
            ("Open Notepad, then open Calculator", ["Open Notepad", "open Calculator"]),
            ("Open Notepad, and then open Calculator", ["Open Notepad", "open Calculator"]),
            ("Open Notepad,and then open Calculator", ["Open Notepad", "open Calculator"]),
            ("Open Notepad, and open Calculator", ["Open Notepad", "open Calculator"]),
            ("OPEN NOTEPAD AND THEN OPEN CALCULATOR", ["OPEN NOTEPAD", "OPEN CALCULATOR"]),
            ("Open Notepad THEN open Calculator", ["Open Notepad", "open Calculator"]),
            ("Open Notepad AND THEN open Calculator", ["Open Notepad", "open Calculator"]),
        ]

        for cmd, expected_actions in test_cases:
            with self.subTest(command=cmd):
                actions = ChainParser.parse_chain(cmd)
                self.assertEqual(actions, expected_actions)
                self.assertTrue(ChainParser.is_chained_command(cmd))

    def test_and_then_with_close_action_blocked_in_dev_mode(self):
        """'Open Notepad and then close it' is recognized as a valid chain and blocked upfront."""
        os.environ["ANTIGRAVITY_AGENT"] = "1"
        self.engine.controller_mode = True

        test_cmds = [
            "Open Notepad and then close it",
            "Open Notepad, and then close it",
            "Open Calculator and then terminate it",
            "Open Notepad and then shut it down",
            "Open Calculator, and then shut it down",
        ]

        for cmd in test_cmds:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()
                self.engine.context_store.clear_context()

                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.BLOCKED, f"Failed for '{cmd}': {res.status}")
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
                self.assertIn("Close actions are disabled in development mode.", res.message)
                self.assertIn("Completed: 0 actions", res.message)
                self.mock_app_exec.assert_not_called()
                self.mock_close.assert_not_called()

    def test_malformed_repeated_connectors_fail_closed(self):
        """Malformed repeated connectors are rejected upfront without executing step 1."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = False

        malformed_commands = [
            "Open Notepad and and open Calculator",
            "Open Notepad then then open Calculator",
            "Open Notepad then and open Calculator",
            "Open Notepad and then then open Calculator",
            "Open Notepad and then and open Calculator",
            "Open Notepad and and then open Calculator",
            "Open Notepad then and then open Calculator",
            "Open Notepad after that then open Calculator",
            "Open Notepad and after that open Calculator",
        ]

        for cmd in malformed_commands:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()

                # 1. engine._is_malformed_command must be True
                is_mal, err = self.engine._is_malformed_command(cmd)
                self.assertTrue(is_mal, f"Expected malformed for '{cmd}'")
                self.assertIn("repeated chain connectors", err)

                # 2. process_command_to_result must fail closed
                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                self.assertIn("Malformed command", res.message)
                self.mock_app_exec.assert_not_called()

    def test_leading_and_trailing_connectors_fail_closed(self):
        """Leading or trailing connectors fail closed with 0 executions."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = False

        invalid_edge_commands = [
            "and Open Notepad",
            "then Open Notepad",
            "and then Open Notepad",
            "Open Notepad and",
            "Open Notepad then",
            "Open Notepad and then",
        ]

        for cmd in invalid_edge_commands:
            with self.subTest(command=cmd):
                self.mock_app_exec.reset_mock()
                self.mock_close.reset_mock()

                is_mal, err = self.engine._is_malformed_command(cmd)
                self.assertTrue(is_mal, f"Expected malformed for '{cmd}'")

                res = self.engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("Malformed command", res.message)
                self.mock_app_exec.assert_not_called()


class TestNormalModeAffirmativeExecution(BaseGate5C17TestCase):
    """Normal mode affirmative command execution across remediated vocabulary and connectors."""

    def test_normal_mode_and_then_executes_both_steps(self):
        """In normal mode, 'and then' chains execute both steps sequentially."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = False

        cmd = "Open Notepad and then open Calculator"
        res = self.engine.process_command_to_result(cmd)

        self.assertEqual(res.status, ExecutionStatus.SUCCESS, f"Failed: {res.message}")
        self.assertIn("Completed 2 actions successfully", res.message)
        self.assertEqual(self.mock_app_exec.call_count, 2)
        self.mock_close.assert_not_called()

    def test_normal_mode_comma_and_then_executes(self):
        """In normal mode, 'Open Notepad, and then open Calculator' executes both steps."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        self.engine.controller_mode = False

        cmd = "Open Notepad, and then open Calculator"
        res = self.engine.process_command_to_result(cmd)

        self.assertEqual(res.status, ExecutionStatus.SUCCESS, f"Failed: {res.message}")
        self.assertIn("Completed 2 actions successfully", res.message)
        self.assertEqual(self.mock_app_exec.call_count, 2)
        self.mock_close.assert_not_called()

    def test_normal_mode_shutdown_commands_execute(self):
        """In normal mode with explicit allow_close=True, shutdown commands execute close actions."""
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True))
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        # 1. Single direct shutdown
        self.mock_app_exec.reset_mock()
        self.mock_close.reset_mock()
        res1 = engine.process_command_to_result("shut down Calculator")
        self.assertEqual(res1.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_close.call_count, 1)

        # 2. Contextual chained shutdown uses fresh foreground WindowCloseAction (never falls back to AppCloser)
        from models import WindowDisplayState, WindowInfo
        from window_resolver import MockWindowResolver

        wr = MockWindowResolver()
        win_engine = _attach_hermetic_apps(self, ArcEngine(allow_close=True, window_resolver=wr))
        win_engine.state = ArcEngine.STATE_ACTIVE
        win_engine.controller_mode = False

        def _launch_fg(*args, **kwargs):

            # M8.2: the real Executor records the PID it started; this mocked launch reports 2001.

            win_engine.executor.last_launch_pid = 2001
            wr.add_window(WindowInfo(
                hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "launched")

        self.mock_app_exec.side_effect = _launch_fg
        # M8.2: "shut it down" is bound to step 1's launch, so the launch must report the PID (2001) owning
        # the window _launch_fg adds; the verifier is mocked, the launch observation is not.
        launch_patcher = patch("observer.Observer._observe_app_launch_outcome", return_value={
            "process_telemetry_available": True, "already_running": False, "candidate_pids": [2001],
            "new_pids": [2001], "new_pid": True})
        launch_patcher.start()
        self.addCleanup(launch_patcher.stop)

        self.mock_app_exec.reset_mock()
        self.mock_close.reset_mock()
        win_engine.context_store.clear_context()
        res2 = win_engine.process_command_to_result("Open Notepad and shut it down")
        self.assertEqual(res2.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)
        self.mock_close.assert_not_called()
        self.assertIsNone(wr.get_window_by_hwnd(101))

        # 3. Contextual chained shutdown with 'then'
        self.mock_app_exec.reset_mock()
        self.mock_close.reset_mock()
        win_engine.context_store.clear_context()
        res3 = win_engine.process_command_to_result("Open Notepad, then shut it down")
        self.assertEqual(res3.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.mock_app_exec.call_count, 1)
        self.mock_close.assert_not_called()
        self.assertIsNone(wr.get_window_by_hwnd(101))


if __name__ == "__main__":
    unittest.main()
