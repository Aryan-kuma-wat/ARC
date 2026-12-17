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
from tests.hermetic_support import use_executor_trusting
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
        use_executor_trusting(self.engine, resolver)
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
from models import FailureCategory, VerificationResult  # noqa: E402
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

    def _engine(self, **engine_kwargs):
        resolver = AppResolver(trusted_roots=(self.root,), app_index=self.apps, start_menu_roots=[],
                                  install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False)
        engine_kwargs.setdefault("allow_close", True)
        engine = ArcEngine(executor=Executor(trusted_roots=(self.root,)), **engine_kwargs)
        engine.app_resolver = resolver
        engine.planner.app_resolver = resolver
        engine.state = ArcEngine.STATE_ACTIVE
        return engine

    def _fake_popen(self, argv, *a, **k):
        img = os.path.basename(argv[0]).lower()
        self.launched.append(img)
        if img != self.NEVER_APPEARS:
            self.procs.append((100 + len(self.launched), img))
        hook = getattr(self, "on_launch", None)
        if hook is not None:
            hook(img, 100 + len(self.launched))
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

    # ---- M8 audit regressions (PR 16 audit at 4bd1bad) --------------------------------------------------

    def _engine_with_window(self, hwnd=4242, title="Calculator", **engine_kwargs):
        from window_resolver import MockWindowResolver
        from models import WindowInfo, WindowDisplayState
        engine = self._engine(**engine_kwargs)
        mock = MockWindowResolver()
        mock.add_window(WindowInfo(hwnd=hwnd, pid=777, title=title, class_name="ApplicationFrameWindow",
                                   is_visible=True, is_responsive=True,
                                   display_state=WindowDisplayState.NORMAL, is_foreground=True))
        mock.set_foreground_hwnd(hwnd)
        engine.window_resolver = mock
        for holder in (engine.execution_engine, engine.context_resolver, getattr(engine, "planner", None)):
            if holder is not None and hasattr(holder, "window_resolver"):
                holder.window_resolver = mock
        closes = []
        real_close = mock.close_window
        mock.close_window = lambda h: (closes.append(h), real_close(h))[1]
        self.window_resolver = mock
        return engine, closes

    def _launched_window_hook(self, title="Untitled - Notepad", image="notepad.exe"):
        """Make the fake launch of ``image`` open a foreground window owned by the launched PID."""
        from models import WindowInfo, WindowDisplayState

        def hook(img, pid):
            if img == image:
                hwnd = 9000 + pid
                self.window_resolver.add_window(WindowInfo(
                    hwnd=hwnd, pid=pid, title=title, class_name="Notepad", is_visible=True, is_responsive=True,
                    display_state=WindowDisplayState.NORMAL, is_foreground=True))
                self.window_resolver.set_foreground_hwnd(hwnd)
        self.on_launch = hook

    def test_audit_high1_contextual_step_held_after_partial_even_with_steps_between(self):
        # HIGH-1: an independent step between the partly verified step and "close it" must not make the
        # pronoun step look independent. A mock desktop with a closable window proves nothing is closed.
        engine, closes = self._engine_with_window()
        result, traces = self._run(engine, "open calculator then start then close it", partial_for=("calculator",))
        self.assertEqual(closes, [])
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertIn("Not run: close it", result.message)
        self.assertIn("Already done (partly verified, not undone): open calculator", result.message)
        chain = self._chain_trace(traces)
        self.assertEqual([s["status"] for s in chain.chain_steps],
                         [ExecutionStatus.PARTIAL, ExecutionStatus.SUCCESS, None])
        self.assertIs(chain.chain_steps[2]["dispatched"], False)
        self.assertIn("3. close it : NOT RUN", render_trace(chain))

    def test_audit_high1_contextual_step_held_after_partial_then_verified_step(self):
        # Fail closed: any partly verified step earlier in the chain holds every later contextual step.
        engine, closes = self._engine_with_window()
        result, _ = self._run(engine, "open calculator then open notepad then close it",
                              partial_for=("calculator",))
        self.assertEqual(self.launched, ["partial:calculator", "notepad.exe"])
        self.assertEqual(closes, [])
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertIn("Not run: close it", result.message)

    def test_audit_medium2_failure_after_partial_step_is_partial_and_names_it(self):
        self.NEVER_APPEARS = "mspaint.exe"
        result, traces = self._run(self._engine(), "open calculator then open paint", partial_for=("calculator",))
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertEqual(result.failure_category, FailureCategory.TIMEOUT)
        self.assertIn("Already done (partly verified, not undone): open calculator", result.message)
        self.assertEqual(self._chain_trace(traces).status, ExecutionStatus.PARTIAL)

    def test_audit_low3_partial_chain_ended_by_exit_reports_skipped_steps(self):
        result, _ = self._run(self._engine(), "open calculator then exit then open paint",
                              partial_for=("calculator",))
        self.assertNotIn("mspaint.exe", self.launched)
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertNotIn("Ran all", result.message)
        self.assertIn("Ran 2 of 3 steps", result.message)
        self.assertIn("Not run (ARC was told to exit): open paint", result.message)

    def test_audit_low4_step_rejected_before_dispatch_is_not_traced_as_dispatched(self):
        # No window resolver on this engine, so "close it" is rejected before any action is dispatched.
        result, traces = self._run(self._engine(), "open notepad then close it")
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        chain = self._chain_trace(traces)
        self.assertIs(chain.chain_steps[0]["dispatched"], True)
        self.assertIs(chain.chain_steps[1]["dispatched"], False)
        self.assertEqual(chain.chain_steps[1]["trace_ids"], [])

    def test_audit_low5_forged_status_is_failed_not_reported_as_not_run(self):
        engine = self._engine()

        def forged(plan):
            return ExecutionResult(status="SUCCESS", message="ran (forged status)")

        with patch("arc_engine.time.sleep"), patch.object(engine, "_execute_plan_safely", side_effect=forged) as m:
            result = engine.process_command_to_result("open notepad then open paint")
        self.assertEqual(m.call_count, 1)
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertNotIn("Not run: open notepad", result.message)
        self.assertIn("Not run: open paint", result.message)
        chain = [t for t in engine.get_trace_history() if getattr(t, "chain_steps", None)][-1]
        self.assertEqual(chain.chain_steps[0]["status"], ExecutionStatus.FAILED)

    def test_audit_info6_held_step_is_not_reported_as_failed(self):
        result, _ = self._run(self._engine(), "open calculator then close it", partial_for=("calculator",))
        self.assertIn("Held: close it", result.message)
        self.assertNotIn("Failed: close it", result.message)
        self.assertIn("Chain stopped before step 2 of 2", result.message)

    def test_audit_info7_selection_prompt_step_is_not_listed_as_done(self):
        from models import StepExecutionResult
        engine = self._engine()

        def prompt_only(command, step_index=1, **_kwargs):
            engine.pending_selection = [("a.txt", True, False), ("b.txt", True, False)]
            return StepExecutionResult(message="Found 2 matches", success=True,
                                       execution_status=ExecutionStatus.SUCCESS)

        with patch.object(engine, "_execute_single_action_structured", side_effect=prompt_only):
            result, traces = self._run(engine, "open notepad then close it then open calculator")
        chain = self._chain_trace(traces)
        self.assertIs(chain.chain_steps[1]["dispatched"], False)
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertTrue(result.message.endswith("\nAlready done (verified, not undone): open notepad"), result.message)

    # ---- M8.1: a chain with a step the engine policy will deny is rejected before its first side effect ----

    def _assert_rejected_before_launch(self, result, traces):
        self.assertEqual(self.launched, [])
        self.assertFalse(result.success)
        self.assertIn("Nothing was run", result.message)
        self.assertNotIn("Already done", result.message)
        self.assertEqual([t for t in traces if getattr(t, "chain_steps", None)], [])
        self.assertEqual(len(traces), 1)
        self.assertIs(traces[0].dispatched, False)

    def test_denied_window_step_rejects_chain_before_launch(self):
        engine, _ = self._engine_with_window(title="Untitled - Notepad")
        result, traces = self._run(engine, "open notepad then focus Notepad")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertIn("not authorized", result.message.lower())
        self.assertIn("Chain stopped at step 2 of 2", result.message)
        self._assert_rejected_before_launch(result, traces)

    def test_denied_last_step_of_three_rejects_whole_chain(self):
        engine, _ = self._engine_with_window(title="Untitled - Notepad")
        result, traces = self._run(engine, "open notepad then open paint then minimize Notepad")
        self.assertIn("Chain stopped at step 3 of 3", result.message)
        self._assert_rejected_before_launch(result, traces)

    def test_denied_deferred_contextual_step_rejects_chain_before_launch(self):
        engine = ArcEngine(executor=Executor(trusted_roots=(self.root,)), allow_close=False)
        resolver = AppResolver(trusted_roots=(self.root,), app_index=self.apps, start_menu_roots=[],
                               install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False)
        engine.app_resolver = resolver
        engine.planner.app_resolver = resolver
        engine.state = ArcEngine.STATE_ACTIVE
        result, traces = self._run(engine, "open notepad then close it")
        self.assertIn("capability 'close'", result.message)
        self._assert_rejected_before_launch(result, traces)

    def test_authorized_deferred_step_is_not_rejected_up_front(self):
        # allow_close=True: the up-front check must not block a chain the policy allows.
        result, _ = self._run(self._engine(), "open notepad then close it")
        self.assertEqual(self.launched, ["notepad.exe"])
        self.assertNotIn("Nothing was run", result.message)

    def test_prevalidation_error_fails_closed(self):
        engine = self._engine()
        with patch.object(engine.execution_engine, "prevalidate_plan_authorization",
                          side_effect=RuntimeError("boom")):
            result, traces = self._run(engine, "open notepad then open paint")
        self.assertIn("Authorization prevalidation failed (RuntimeError)", result.message)
        self._assert_rejected_before_launch(result, traces)

    def test_forged_prevalidation_answer_is_not_trusted_as_success(self):
        # A truthy non-tuple answer must not unpack into "authorized".
        engine = self._engine()
        for forged in ("ok", "abcd", (1, ExecutionStatus.SUCCESS, None, ""), ("yes", None, None, None), None):
            self.launched = []
            with self.subTest(forged=forged), \
                 patch.object(engine.execution_engine, "prevalidate_plan_authorization", return_value=forged):
                result, traces = self._run(engine, "open notepad then open paint")
                self._assert_rejected_before_launch(result, traces)

    def test_execute_plan_still_rechecks_authorization(self):
        # Prevalidation is additive: a step that slips past it (here forced to pass) is still denied by
        # ExecutionEngine Phase 1 before dispatch.
        engine, _ = self._engine_with_window(title="Untitled - Notepad")
        with patch.object(engine, "_prevalidate_chain_step_authorization",
                          return_value=(True, ExecutionStatus.SUCCESS, "")):
            result, _ = self._run(engine, "focus Notepad then open notepad")
        self.assertEqual(self.launched, [])
        self.assertIn("not authorized", result.message.lower())

    def test_capability_check_fails_closed_on_bad_names(self):
        ee = self._engine().execution_engine
        for bad in (None, "", "   ", 7, "NoSuchCapability"):
            ok, _ = ee.is_capability_authorized(bad)
            self.assertFalse(ok, bad)
        self.assertFalse(ee.is_capability_authorized("WindowFocus")[0])
        self.assertTrue(ee.is_capability_authorized("AppClose")[0])  # allow_close=True
        self.assertTrue(ee.is_capability_authorized("AppLaunch")[0])  # not a protected capability

    def test_plan_prevalidation_never_dispatches(self):
        from actions import WindowFocusAction
        ee = self._engine().execution_engine
        act = WindowFocusAction.__new__(WindowFocusAction)
        with patch.object(WindowFocusAction, "execute", side_effect=AssertionError("dispatched")) as ex:
            plan = MagicMock(actions=[act])
            ok, status, _cat, msg = ee.prevalidate_plan_authorization(plan)
        self.assertFalse(ok)
        ex.assert_not_called()

    def test_audit_m81_low1_unclassifiable_deferred_goal_rejected_up_front(self):
        # A forged parser returns an unregistered goal for the contextual step: it must reject the chain
        # before step 1 runs, not be skipped by the up-front check.
        from models import Intent
        engine = self._engine()
        real_parse = engine.intent_parser.parse

        def forged_parse(cmd, *a, **k):
            intent = real_parse(cmd, *a, **k)
            if "close it" in cmd.lower():
                return Intent(goal="FORGED_GOAL", entities={"target": "it"})
            return intent

        with patch.object(engine.intent_parser, "parse", side_effect=forged_parse), \
             patch.object(engine, "_is_direct_command", return_value=True):
            result, traces = self._run(engine, "open notepad then close it")
        self.assertEqual(self.launched, [])
        self.assertFalse(result.success)
        self.assertNotIn("Already done", result.message)

    def test_audit_m81_info_deferred_close_needs_both_close_capabilities(self):
        # "close it" can become AppClose or WindowClose; if either is denied the chain is rejected up front.
        engine = self._engine()
        real = engine.execution_engine.is_capability_authorized

        def split(name):
            if name == "WindowClose":
                return False, "Action 'WindowClose' (capability 'close') is not authorized by the engine policy."
            return real(name)

        with patch.object(engine.execution_engine, "is_capability_authorized", side_effect=split):
            result, traces = self._run(engine, "open notepad then close it")
        self.assertIn("WindowClose", result.message)
        self._assert_rejected_before_launch(result, traces)

    # ---- M8.2: a contextual step acts only on what the step it refers to opened or acted on -------------

    def test_m82_close_it_closes_the_window_step_1_launched(self):
        engine, closes = self._engine_with_window(hwnd=4242, title="Calculator")
        self._launched_window_hook()
        result, traces = self._run(engine, "open notepad then close it")
        # The close is dispatched to the launched window (HWND 9101, PID 101). This harness has no window
        # telemetry, so the close itself is honestly NOT_VERIFIED and the chain PARTIAL.
        self.assertEqual(closes, [9101])
        self.assertNotIn("not the app launched", result.message)
        self.assertIs(self._chain_trace(traces).chain_steps[1]["dispatched"], True)

    def test_m82_close_it_refuses_a_preexisting_window_of_the_same_app(self):
        # A Notepad window that was already open (PID 777) is in the foreground after the launch: same app,
        # same title, but not what step 1 launched. It must not be closed.
        engine, closes = self._engine_with_window(hwnd=4242, title="Untitled - Notepad")
        result, traces = self._run(engine, "open notepad then close it")
        self.assertEqual(closes, [])
        self.assertEqual(self.launched, ["notepad.exe"])
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertIn("not the app launched earlier in this command", result.message)
        chain = self._chain_trace(traces)
        self.assertIs(chain.chain_steps[1]["dispatched"], False)

    def test_m82_close_it_after_website_is_rejected_before_anything_runs(self):
        engine, closes = self._engine_with_window()
        result, traces = self._run(engine, "open google.com then close it")
        self.assertEqual(closes, [])
        self.assertEqual(self.launched, [])
        self.assertFalse(result.success)
        # The binder itself rejects any antecedent that is not an app launch or a non-close window action.
        from models import Intent
        bindings, err = engine._bind_chain_contextual_steps([
            ("open google.com", MagicMock(actions=[MagicMock()]), [Intent(goal="OPEN_WEBSITE", entities={})]),
            ("close it", None, [Intent(goal="CLOSE", entities={"target": "it"})]),
        ])
        self.assertEqual(bindings, {})
        self.assertEqual(err[0], 2)
        self.assertIn("'it' can only refer to an app", err[1])

    def test_m82_close_it_after_explicit_close_is_rejected_before_anything_runs(self):
        engine, closes = self._engine_with_window()
        result, _ = self._run(engine, "close calculator then close it")
        self.assertEqual(closes, [])
        self.assertEqual(self.launched, [])
        self.assertFalse(result.success)
        self.assertIn("Nothing was run", result.message)

    def test_m82_binding_skips_start_and_passes_through_contextual_steps(self):
        engine, closes = self._engine_with_window(hwnd=4242, title="Calculator", allow_maximize=True)
        self._launched_window_hook()
        ok = VerificationResult(verified=True, status=ExecutionStatus.SUCCESS, category=None, details="ok")
        with patch("verifier.Verifier.verify", return_value=ok):
            result, _ = self._run(engine, "open notepad then start then maximize it then close it")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertEqual(closes, [9101])
        bindings, err = engine._bind_chain_contextual_steps([
            ("open notepad", MagicMock(actions=[]), [MagicMock(goal="OPEN_APP")]),
        ])
        self.assertIsNone(err)

    def test_m82_no_verified_launch_pid_refuses_the_bound_step(self):
        # Step 1 is reported SUCCESS without any new-PID evidence (forged/odd result): the bound step cannot
        # be tied to it and is refused before dispatch.
        engine, closes = self._engine_with_window(hwnd=4242, title="Untitled - Notepad")
        real = engine._execute_plan_safely

        def no_pid_success(plan):
            if plan.actions and getattr(plan.actions[0], "_constructed_app_name", None) == "notepad":
                return ExecutionResult(status=ExecutionStatus.SUCCESS, message="ok (no pid)")
            return real(plan)

        with patch("arc_engine.time.sleep"), patch.object(engine, "_execute_plan_safely", side_effect=no_pid_success):
            result = engine.process_command_to_result("open notepad then close it")
        self.assertEqual(closes, [])
        self.assertIn("Cannot confirm which window step 1 opened", result.message)

    def test_m82_bound_target_check_fails_closed_on_forged_bindings(self):
        from types import SimpleNamespace
        from models import Intent, EphemeralForegroundIdentity
        identity = {"pids": [101], "hwnds": []}
        self.assertFalse(ArcEngine._check_bound_target(Intent(goal="CLOSE", entities={"target": "x"}), identity)[0])
        for hwnd, pid in ((True, 101), (5, True), ("5", 101), (5, "101"), (5, 999), (None, 101), (5, None)):
            forged = SimpleNamespace(hwnd=hwnd, pid=pid, title="t")  # duck-typed, bypasses dataclass checks
            intent = Intent(goal="CLOSE", entities={"target": "t"}, _foreground_binding=forged)
            self.assertFalse(ArcEngine._check_bound_target(intent, identity)[0], (hwnd, pid))
        self.assertFalse(ArcEngine._check_bound_target(
            Intent(goal="CLOSE", entities={"target": "t"},
                   _foreground_binding=SimpleNamespace(hwnd=True, pid=True, title="t")), {"pids": [1], "hwnds": [1]})[0])
        ok_fg = EphemeralForegroundIdentity(hwnd=5, pid=101, title="t", observed_at_monotonic=0.0)
        self.assertTrue(ArcEngine._check_bound_target(
            Intent(goal="CLOSE", entities={"target": "t"}, _foreground_binding=ok_fg), identity)[0])

    def test_m82_contextual_open_is_not_bound(self):
        # Only window/close steps are bound; "open it" keeps its existing context resolution.
        engine = self._engine()
        bindings, err = engine._bind_chain_contextual_steps([
            ("open notepad", MagicMock(actions=[]), [MagicMock(goal="OPEN_APP")]),
            ("open it", None, [MagicMock(goal="OPEN_TARGET")]),
        ])
        self.assertEqual((bindings, err), ({}, None))

    def test_m82_audit_low1_concurrent_instance_of_same_app_is_never_the_target(self):
        # While ARC launches Notepad (PID 101), another Notepad (PID 555) starts and takes the foreground.
        # Both PIDs are "new" to the launch check; only the process ARC started may be closed.
        from models import WindowInfo, WindowDisplayState
        engine, closes = self._engine_with_window(hwnd=4242, title="Calculator")

        def other_instance(img, pid):
            if img == "notepad.exe":
                self.procs.append((555, "notepad.exe"))
                self.window_resolver.add_window(WindowInfo(
                    hwnd=5555, pid=555, title="Untitled - Notepad", class_name="Notepad", is_visible=True,
                    is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True))
                self.window_resolver.set_foreground_hwnd(5555)
        self.on_launch = other_instance
        result, traces = self._run(engine, "open notepad then close it")
        self.assertEqual(closes, [])
        self.assertIn("not the app launched earlier in this command", result.message)
        self.assertIs(self._chain_trace(traces).chain_steps[1]["dispatched"], False)

    def test_m82_audit_low1_only_launched_pid_counts_as_identity(self):
        def res(launched, new_pids):
            data = {"app_path": "x", "app_name": "notepad"}
            if launched is not None:
                data["launched_pid"] = launched
            return ExecutionResult(
                status=ExecutionStatus.SUCCESS, message="ok",
                action_results=[{"action": "AppLaunch", "success": True, "message": "", "data": data}],
                observations=[{"action": "AppLaunch", "telemetry": {
                    "app_launch_outcome": {"process_telemetry_available": True, "new_pids": new_pids}}}])
        self.assertEqual(ArcEngine._launch_identity_from_result(res(101, [101, 555])), {"pids": [101], "hwnds": []})
        # M8.3: launcher stub handed off (ARC's PID is gone, exactly one other new PID): that PID is accepted.
        self.assertEqual(ArcEngine._launch_identity_from_result(res(101, [556])),
                         {"pids": [556], "hwnds": [], "handoff": True})
        # Handoff plus a concurrent instance: ambiguous, nothing accepted.
        self.assertEqual(ArcEngine._launch_identity_from_result(res(101, [556, 557])), {"pids": [], "hwnds": []})
        # No launched PID recorded (shortcut / UWP / mocked executor): nothing accepted.
        self.assertEqual(ArcEngine._launch_identity_from_result(res(None, [101])), {"pids": [], "hwnds": []})
        self.assertEqual(ArcEngine._launch_identity_from_result(res(True, [1])), {"pids": [], "hwnds": []})

    def test_m82_audit_low2_name_based_contextual_close_is_rejected_before_launch(self):
        for phrase in ("close the last app", "close that app", "close the app I just opened"):
            self.launched = []
            engine, closes = self._engine_with_window()
            with self.subTest(phrase=phrase):
                result, _ = self._run(engine, f"open notepad then {phrase}")
                self.assertEqual(self.launched, [])
                self.assertEqual(closes, [])
                self.assertFalse(result.success)

    # ---- M8.3: Windows 11 launcher stub handoff (System32 notepad.exe -> Store Notepad) -------------------

    def _stub_handoff(self, extra_instance=False):
        from models import WindowInfo, WindowDisplayState
        self.NEVER_APPEARS = "notepad.exe"  # the stub ARC started exits before the liveness check

        def handoff(img, pid):
            if img != "notepad.exe":
                return
            targets = [(556, 9556)] + ([(557, 9557)] if extra_instance else [])
            for store_pid, hwnd in targets:
                self.procs.append((store_pid, "notepad.exe"))
                self.window_resolver.add_window(WindowInfo(
                    hwnd=hwnd, pid=store_pid, title="Untitled - Notepad", class_name="Notepad", is_visible=True,
                    is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True))
                self.window_resolver.set_foreground_hwnd(hwnd)
        self.on_launch = handoff

    def test_m83_close_it_after_stub_handoff_closes_the_handed_off_window(self):
        engine, closes = self._engine_with_window(hwnd=4242, title="Calculator")
        self._stub_handoff()
        result, traces = self._run(engine, "open notepad then close it")
        self.assertEqual(closes, [9556])
        self.assertNotIn("Cannot confirm", result.message)
        self.assertIs(self._chain_trace(traces).chain_steps[1]["dispatched"], True)

    def test_m83_stub_handoff_with_concurrent_instance_is_refused(self):
        engine, closes = self._engine_with_window(hwnd=4242, title="Calculator")
        self._stub_handoff(extra_instance=True)
        result, traces = self._run(engine, "open notepad then close it")
        self.assertEqual(closes, [])
        self.assertIn("Cannot confirm which window step 1 opened", result.message)
        self.assertIs(self._chain_trace(traces).chain_steps[1]["dispatched"], False)

    def test_m83_handoff_does_not_accept_a_preexisting_window(self):
        # The single new process is the handed-off one, but the foreground window belongs to a Notepad that
        # was already open (PID 777): still refused.
        engine, closes = self._engine_with_window(hwnd=4242, title="Untitled - Notepad")
        self.NEVER_APPEARS = "notepad.exe"
        self.on_launch = lambda img, pid: self.procs.append((556, "notepad.exe")) if img == "notepad.exe" else None
        result, _ = self._run(engine, "open notepad then close it")
        self.assertEqual(closes, [])
        self.assertIn("not the app launched earlier in this command", result.message)
