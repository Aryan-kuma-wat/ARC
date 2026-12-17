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


# ---------------------------------------------------------------------------------------------------------
# M8: honest multi-step (chain) outcomes
# ---------------------------------------------------------------------------------------------------------

from executor import Executor  # noqa: E402
from models import FailureCategory  # noqa: E402
from trace_report import render_trace, trace_to_dict  # noqa: E402


class TestM8ChainOutcomes(unittest.TestCase):
    """A chain that changed the desktop is never reported as FAILED; every planned step is accounted for;
    after a partly verified step only independent steps continue (owner decision)."""

    NEVER_APPEARS = "calc.exe"

    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="arc_m8_")
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        self.root = os.path.realpath(tmp)
        self.apps = {}
        for name, img in (("notepad", "notepad.exe"), ("calculator", "calc.exe"), ("paint", "mspaint.exe")):
            path = os.path.join(self.root, img)
            with open(path, "wb") as f:
                f.write(b"MZ")
            self.apps[name] = path
        self.procs = [(4, "system")]
        self.launched = []

    def _engine(self):
        resolver = AppResolver(trusted_roots=(self.root,), app_index=self.apps, start_menu_roots=[],
                                  install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False)
        engine = ArcEngine(executor=Executor(trusted_roots=(self.root,)), allow_close=True)
        engine.app_resolver = resolver
        engine.planner.app_resolver = resolver
        engine.state = ArcEngine.STATE_ACTIVE
        return engine

    def _fake_popen(self, argv, *a, **k):
        img = os.path.basename(argv[0]).lower()
        self.launched.append(img)
        if img != self.NEVER_APPEARS:
            self.procs.append((100 + len(self.launched), img))
        return MagicMock(pid=100 + len(self.launched))

    def _run(self, engine, command, partial_for=()):
        real = engine._execute_plan_safely

        def maybe_partial(plan):
            name = getattr(plan.actions[0], "_constructed_app_name", None) if plan.actions else None
            if name in partial_for:
                self.launched.append(f"partial:{name}")
                return ExecutionResult(status=ExecutionStatus.PARTIAL, message=f"{name} partly verified")
            return real(plan)

        before = len(engine.get_trace_history())
        with patch("executor.subprocess.Popen", side_effect=self._fake_popen), \
             patch("observer.Observer._get_running_processes", side_effect=lambda *a, **k: list(self.procs)), \
             patch("observer.Observer.is_process_running",
                       side_effect=lambda name, *a, **k: any(i == str(name).lower() for _, i in self.procs)), \
             patch("observer.time.sleep"), patch("arc_engine.time.sleep"), \
             patch.object(engine, "_execute_plan_safely", side_effect=maybe_partial):
            result = engine.process_command_to_result(command)
        return result, engine.get_trace_history()[before:]

    def _chain_trace(self, traces):
        chains = [t for t in traces if getattr(t, "chain_steps", None) is not None]
        self.assertEqual(len(chains), 1, [t.execution_id for t in traces])
        return chains[0]

    def test_failure_after_verified_step_is_partial_not_failed(self):
        result, traces = self._run(self._engine(), "open notepad then open calculator then open paint")
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertEqual(result.failure_category, FailureCategory.TIMEOUT)
        self.assertIn("Already done (verified, not undone): open notepad", result.message)
        self.assertIn("Not run: open paint", result.message)
        self.assertNotIn("mspaint.exe", self.launched)
        chain = self._chain_trace(traces)
        report = render_trace(chain)
        self.assertIn("1. open notepad : VERIFIED", report)
        self.assertIn("2. open calculator : FAILED (TIMEOUT)", report)
        self.assertIn("3. open paint : NOT RUN", report)
        exported = trace_to_dict(chain)
        self.assertEqual([s["label"] for s in exported["chain_steps"]],
                         ["VERIFIED", "FAILED (TIMEOUT)", "NOT RUN"])
        self.assertEqual(len(exported["chain_steps"][0]["trace_ids"]), 1)

    def test_failure_at_first_step_keeps_step_status(self):
        result, traces = self._run(self._engine(), "open calculator then open notepad")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertNotIn("Already done", result.message)
        self.assertIn("Not run: open notepad", result.message)
        self.assertNotIn("notepad.exe", self.launched)
        self.assertIn("2. open notepad : NOT RUN", render_trace(self._chain_trace(traces)))

    def test_all_verified_chain_is_success_with_chain_trace(self):
        result, traces = self._run(self._engine(), "open notepad then open paint")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        chain = self._chain_trace(traces)
        self.assertEqual(chain.status, ExecutionStatus.SUCCESS)
        self.assertEqual([s["status"] for s in chain.chain_steps], [ExecutionStatus.SUCCESS, ExecutionStatus.SUCCESS])

    def test_partial_step_continues_to_independent_step_and_chain_is_partial(self):
        result, traces = self._run(self._engine(), "open calculator then open notepad",
                                   partial_for=("calculator",))
        self.assertEqual(self.launched, ["partial:calculator", "notepad.exe"])
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertIn("[PARTIAL] Ran all 2 steps", result.message)
        self.assertIn("open calculator", result.message)
        report = render_trace(self._chain_trace(traces))
        self.assertIn("1. open calculator : PARTIAL", report)
        self.assertIn("2. open notepad : VERIFIED", report)

    def test_partial_step_stops_before_dependent_contextual_step(self):
        result, traces = self._run(self._engine(), "open notepad then close it",
                                   partial_for=("notepad",))
        self.assertEqual(self.launched, ["partial:notepad"])
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertIn("Not run: close it", result.message)
        self.assertIn("2. close it : NOT RUN", render_trace(self._chain_trace(traces)))

    def test_not_verified_step_still_stops_the_chain(self):
        engine = self._engine()

        def not_verified(plan):
            return ExecutionResult(status=ExecutionStatus.NOT_VERIFIED, message="unverified",
                             failure_category=FailureCategory.OBSERVATION_FAILED)

        with patch("executor.subprocess.Popen", side_effect=self._fake_popen), \
             patch("arc_engine.time.sleep"), \
             patch.object(engine, "_execute_plan_safely", side_effect=not_verified) as mock_exec:
            result = engine.process_command_to_result("open notepad then open paint")
        self.assertEqual(mock_exec.call_count, 1)
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertIn("Not run: open paint", result.message)

    def test_chain_trace_recording_failure_never_changes_outcome(self):
        engine = self._engine()
        with patch.object(engine.execution_engine.trace_logger, "record_chain", side_effect=RuntimeError("x")):
            result, _ = self._run(engine, "open notepad then open calculator")
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)

    def test_rejected_chain_records_no_chain_trace(self):
        # Phase 1/2 rejections never reached execution: M7.1 records one NOT DISPATCHED trace instead.
        result, traces = self._run(self._engine(), "open notepad then open javascript:alert(1) in chrome")
        self.assertEqual(self.launched, [])
        self.assertEqual(len(traces), 1)
        self.assertIsNone(getattr(traces[0], "chain_steps", None))
        self.assertIs(traces[0].dispatched, False)

    def test_exit_step_reports_skipped_steps(self):
        result, traces = self._run(self._engine(), "open notepad then exit then open paint")
        self.assertEqual(self.launched, ["notepad.exe"])
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertIn("Not run (ARC was told to exit): open paint", result.message)
        report = render_trace(self._chain_trace(traces))
        self.assertIn("2. exit : DONE (ARC state change, no desktop action)", report)
        self.assertIn("3. open paint : NOT RUN", report)
