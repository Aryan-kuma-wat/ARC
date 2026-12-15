"""
ARC Milestone 2B.4C Regression Test Suite
Covers:
1. P0 — Target Integrity & Administrative App Protection (Tests 1-4)
2. P1 — Verification Target Derivation from Resolved Applications (Tests 5-8)
3. P1 — Bounded Settlement Polling (Tests 9-11)
4. P2 — Context Resolver Default Browser & Pronoun Handling (Tests 12-13)
5. P1 — Execution vs Verification Semantics & Multi-Action Safety (Tests 14-15)
"""

import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock

from models import (
    Intent, Plan, ExpectedState, ExecutionResult, ExecutionStatus,
    FailureCategory, ResolutionStatus, Context
)
from app_resolver import AppResolver
from actions import AppLaunchAction
from app_closer import AppCloser
from executor import get_default_trusted_executable_roots
from observer import Observer
from verifier import Verifier
from execution_engine import ExecutionEngine
from context_resolver import ContextResolver
from arc_engine import ArcEngine


class TestMilestone2B4CTargetIntegrity(unittest.TestCase):
    """Target integrity and administrative application safety tests (Tests 1-4)"""

    def setUp(self):
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_2b4c_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("regedit.exe", "notepad.exe"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        self.resolver = AppResolver(
            trusted_roots=(tmp_dir,),
            app_index={
                "registry editor": os.path.join(tmp_dir, "regedit.exe"),
                "regedit": os.path.join(tmp_dir, "regedit.exe"),
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )

    def test_01_generic_editor_safety(self):
        """
        Test 1 — Generic editor safety:
        Input 'editor' must NOT resolve to Registry Editor, must NOT launch Registry Editor.
        In ArcEngine, it triggers clarification rather than launching regedit.
        """
        # AppResolver level
        resolved = self.resolver.resolve("editor")
        self.assertNotEqual(resolved, "regedit.exe")
        if resolved:
            self.assertNotIn("registry editor", resolved.lower())
            self.assertNotIn("regedit", resolved.lower())

        # ArcEngine level: must trigger clarification
        engine = ArcEngine()
        engine.app_resolver = self.resolver
        engine.planner.app_resolver = self.resolver
        engine.state = ArcEngine.STATE_ACTIVE
        res = engine.process_command("open editor")
        self.assertIn("Which editor would you like to open?", str(res))
        self.assertNotIn("regedit", str(res).lower())

    def test_02_registry_editor_explicit_target(self):
        """
        Test 2 — Registry Editor explicit target:
        Explicit target 'Registry Editor' or 'regedit' must not be blocked by generic editor safety fix.
        """
        resolved = self.resolver.resolve("registry editor")
        self.assertIsNotNone(resolved)
        self.assertTrue("regedit" in resolved.lower() or "registry editor" in resolved.lower())

        resolved_short = self.resolver.resolve("regedit")
        self.assertIsNotNone(resolved_short)
        self.assertTrue("regedit" in resolved_short.lower())

    def test_03_substring_collision_regression(self):
        """
        Test 3 — Substring collision regression:
        Mocked application names that contain queried word as substring must not be selected.
        """
        mock_apps = [
            "Advanced Video Editor",
            "Hex Editor Professional",
            "Registry Editor.lnk"
        ]
        # Query 'editor' should return None (not select any via substring collision)
        matched = self.resolver._fuzzy_match("editor", mock_apps)
        self.assertIsNone(matched)

        # Another example: query 'scat' should not match 'scatter'
        mock_apps2 = ["scatterplot generator"]
        matched2 = self.resolver._fuzzy_match("scat", mock_apps2)
        self.assertIsNone(matched2)

    def test_04_administrative_application_safety(self):
        """
        Test 4 — Administrative application safety:
        Generic inputs like 'editor' or 'prompt' must never match administrative tools like
        Registry Editor or Command Prompt via fuzzy matching.
        """
        mock_admin_index = {
            "registry editor": "C:\\Windows\\regedit.exe",
            "command prompt": "C:\\Windows\\System32\\cmd.exe",
            "powershell": "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
            "task manager": "C:\\Windows\\System32\\taskmgr.exe"
        }
        resolver = AppResolver(
            app_index=mock_admin_index,
            start_menu_roots=[],
            install_roots=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        with patch.object(resolver, "_resolve_builtin", return_value=None):
            self.assertIsNone(resolver.resolve("editor"))
            self.assertIsNone(resolver.resolve("prompt"))
            self.assertIsNone(resolver.resolve("tool"))


class TestMilestone2B4CVerificationTarget(unittest.TestCase):
    """Verification target derivation and process mapping tests (Tests 5-8)"""

    def setUp(self):
        self.closer = AppCloser()

    def test_05_task_manager_process_identity(self):
        """
        Test 5 — Task Manager:
        Expected process identity must be Taskmgr.exe (not 'task manager.exe').
        """
        proc = self.closer.resolve_app_name_to_process("Task Manager")
        self.assertEqual(proc, "Taskmgr.exe")

        action = AppLaunchAction("Task Manager")
        action.resolved_path = "taskmgr.exe"
        exp_state = action.get_expected_state()
        self.assertEqual(exp_state.process_name, "taskmgr.exe")

    def test_06_file_explorer_process_identity(self):
        """
        Test 6 — File Explorer:
        Expected process identity must be explorer.exe (not 'file explorer.exe').
        """
        proc = self.closer.resolve_app_name_to_process("File Explorer")
        self.assertEqual(proc, "explorer.exe")

        action = AppLaunchAction("File Explorer")
        action.resolved_path = "explorer.exe"
        exp_state = action.get_expected_state()
        self.assertEqual(exp_state.process_name, "explorer.exe")

    def test_07_settings_process_identity(self):
        """
        Test 7 — Settings:
        Uses correct verification strategy for Windows Settings (SystemSettings.exe, not 'settings.exe').
        """
        proc = self.closer.resolve_app_name_to_process("settings")
        self.assertEqual(proc, "SystemSettings.exe")

        action = AppLaunchAction("settings")
        action.resolved_path = "uwp:windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel"
        exp_state = action.get_expected_state()
        self.assertEqual(exp_state.process_name, "SystemSettings.exe")

    def test_08_verification_uses_resolved_target(self):
        """
        Test 8 — Verification uses resolved target:
        Expected-state derivation uses resolved application information and does not fall back
        to fabricating a process from the raw user string.
        """
        # User entered alias 'code', resolved to Code.exe
        action = AppLaunchAction("code")
        action.resolved_path = "C:\\Users\\user\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe"
        exp_state = action.get_expected_state()
        self.assertEqual(exp_state.process_name, "Code.exe")

        # Unknown application with no reliable process mapping represents uncertainty as None
        empty_res = AppResolver(
            trusted_roots=(),
            app_index={},
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        action_unknown = AppLaunchAction("custom internal script tool", app_resolver=empty_res)
        action_unknown.resolved_path = None
        exp_state_unknown = action_unknown.get_expected_state()
        self.assertIsNone(exp_state_unknown.process_name)
        self.assertFalse(exp_state_unknown.expect_process_running)


class TestMilestone2B4CBoundedPolling(unittest.TestCase):
    """Bounded settlement observation polling tests (Tests 9-11)"""

    def setUp(self):
        # Configure fast polling for unit test isolation
        self.observer = Observer(timeout_seconds=0.1, poll_interval=0.01)

    def test_09_delayed_process_appearance(self):
        """
        Test 9 — Delayed process appearance:
        Simulate a process becoming visible after an initial delay (False, False, True).
        Verification succeeds within the settlement timeout.
        """
        call_count = 0
        def mock_check(proc):
            nonlocal call_count
            call_count += 1
            return call_count >= 3

        with patch.object(self.observer, "_check_process_running_once", side_effect=mock_check):
            running = self.observer.is_process_running("chrome.exe", timeout_seconds=0.2, poll_interval=0.01)
            self.assertTrue(running)
            self.assertEqual(call_count, 3)

    def test_10_process_never_appears_timeout(self):
        """
        Test 10 — Process never appears:
        Polling stops at timeout without infinite loop. Telemetry records timed_out = True.
        """
        with patch.object(self.observer, "_check_process_running_once", return_value=False):
            start = time.time()
            running = self.observer.is_process_running("phantom.exe", timeout_seconds=0.05, poll_interval=0.01)
            elapsed = time.time() - start

            self.assertFalse(running)
            self.assertLess(elapsed, 0.5)  # Definitely did not loop indefinitely

            # Check observe_state captures timed_out
            exp = ExpectedState(process_name="phantom.exe", expect_process_running=True)
            obs = self.observer.observe_state(exp)
            self.assertFalse(obs["process_running"])
            self.assertTrue(obs["timed_out"])

    def test_11_immediate_success_no_waiting(self):
        """
        Test 11 — Immediate success:
        When process is already running, polling terminates immediately with zero extra sleep.
        """
        with patch.object(self.observer, "_check_process_running_once", return_value=True) as mock_check:
            start = time.time()
            running = self.observer.is_process_running("msedge.exe", timeout_seconds=2.0, poll_interval=0.15)
            elapsed = time.time() - start

            self.assertTrue(running)
            self.assertEqual(mock_check.call_count, 1)
            self.assertLess(elapsed, 0.1)  # Terminated immediately


class TestMilestone2B4CContextResolver(unittest.TestCase):
    """Context resolver preemption and pronoun handling tests (Tests 12-13)"""

    def setUp(self):
        self.resolver = ContextResolver()

    def test_12_fresh_browser_resolution(self):
        """
        Test 12 — Fresh browser resolution:
        Command 'open browser' in a fresh session (empty context) resolves to default browser
        and does not fail as an unavailable contextual pronoun.
        """
        intent = Intent(
            goal="OPEN_TARGET",
            entities={"target": "browser"},
            raw_command="open browser"
        )
        ctx = Context()  # Fresh session, no last_opened_browser
        enriched, res = self.resolver.resolve(intent, ctx)

        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(enriched.entities.get("target"), "browser")

        # In ArcEngine, 'open browser' routes cleanly to default browser (Edge)
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_2b4c_br_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        with open(os.path.join(tmp_dir, "msedge.exe"), "wb") as f:
            f.write(b"MZ")
        herm_res = AppResolver(
            trusted_roots=(tmp_dir, *get_default_trusted_executable_roots()),
            app_index={
                "edge": os.path.join(tmp_dir, "msedge.exe"),
                "browser": os.path.join(tmp_dir, "msedge.exe"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        engine = ArcEngine()
        engine.app_resolver = herm_res
        engine.planner.app_resolver = herm_res
        engine.state = ArcEngine.STATE_ACTIVE
        with patch.object(engine.executor, "execute_app", return_value=(True, "Launched browser")):
            with patch.object(engine.execution_engine.observer, "is_process_running", return_value=True):
                result = engine.process_command("open browser")
                self.assertNotIn("Could not resolve reference 'browser'", str(result))

    def test_13_genuine_contextual_reference(self):
        """
        Test 13 — Genuine contextual reference:
        Command 'close it' in an empty context continues to return UNAVAILABLE.
        """
        intent = Intent(
            goal="CLOSE",
            entities={"target": "it"},
            raw_command="close it"
        )
        ctx = Context()
        enriched, res = self.resolver.resolve(intent, ctx)

        self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
        self.assertIn("unavailable", res.clarification_message.lower())


class TestMilestone2B4CExecutionSemantics(unittest.TestCase):
    """Execution vs verification status semantics & multi-action safety (Tests 14-15)"""

    def test_14_launch_initiated_verification_timeout(self):
        """
        Test 14 — Launch initiated, verification timeout:
        Execution initiation is not misrepresented as a launch failure.
        Verification timeout is explicitly recorded as FailureCategory.TIMEOUT.
        """
        mock_action = MagicMock()
        mock_action.name = "AppLaunch"
        mock_action.parameters = {"app_name": "Chrome"}
        mock_action.risk_level = MagicMock()
        mock_action.validate.return_value = (True, "Valid")
        mock_action.execute.return_value = (True, "Opening Chrome...", {"app_name": "Chrome"})
        mock_action.get_expected_state.return_value = ExpectedState(
            process_name="chrome.exe",
            expect_process_running=True
        )

        plan = Plan(intent=Intent(goal="OPEN_APP", raw_command="open chrome"))
        plan.actions = [mock_action]

        mock_observer = MagicMock()
        mock_observer.observe_state.return_value = {
            "telemetry_available": True,
            "process_checked": "chrome.exe",
            "process_running": False,
            "timed_out": True
        }

        engine = ExecutionEngine(observer=mock_observer, allow_test_doubles=True)
        res = engine.execute_plan(plan)

        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.TIMEOUT)
        self.assertIn("Launch initiated", res.message)
        self.assertIn("timed out", res.message)

    def test_15_multi_action_plan_halts_on_uncertainty(self):
        """
        Test 15 — Multi-action plan:
        When an action experiences verification timeout/uncertainty, execution halts.
        No uncontrolled continuation to subsequent actions.
        """
        action1 = MagicMock()
        action1.name = "AppLaunch"
        action1.parameters = {"app_name": "Paint"}
        action1.validate.return_value = (True, "Valid")
        action1.execute.return_value = (True, "Opening Paint...", {"app_name": "Paint"})
        action1.get_expected_state.return_value = ExpectedState(
            process_name="mspaint.exe",
            expect_process_running=True
        )

        action2 = MagicMock()
        action2.name = "AppLaunch"
        action2.parameters = {"app_name": "Calc"}
        action2.validate.return_value = (True, "Valid")

        plan = Plan(intent=Intent(goal="OPEN_APP", raw_command="open paint and open calc"))
        plan.actions = [action1, action2]

        mock_observer = MagicMock()
        # Action 1 verification times out
        mock_observer.observe_state.return_value = {
            "telemetry_available": True,
            "process_checked": "mspaint.exe",
            "process_running": False,
            "timed_out": True
        }

        engine = ExecutionEngine(observer=mock_observer, allow_test_doubles=True)
        res = engine.execute_plan(plan)

        # Action 1 ran, but timed out
        action1.execute.assert_called_once()
        # Action 2 MUST NOT be executed (no uncontrolled continuation)
        action2.execute.assert_not_called()
        self.assertEqual(res.failure_category, FailureCategory.TIMEOUT)


class TestBrowserContextContinuityRemediation(unittest.TestCase):
    """
    TG-1: Browser Context Continuity & Target Integrity Remediation Tests (Tests A-E)
    """

    def setUp(self):
        self.resolver = ContextResolver()

    def test_tg1_a_browser_launch_context(self):
        """
        Test A — Browser launch context:
        Mock application execution for 'open Chrome'.
        Verify:
        - active_app = Chrome
        - last_opened_app = Chrome
        - last_opened_browser = Chrome
        """
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_2b4c_tg1_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("chrome.exe", "notepad.exe"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        herm_res = AppResolver(
            trusted_roots=(tmp_dir, *get_default_trusted_executable_roots()),
            app_index={
                "chrome": os.path.join(tmp_dir, "chrome.exe"),
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        engine = ArcEngine()
        engine.app_resolver = herm_res
        engine.planner.app_resolver = herm_res
        engine.state = ArcEngine.STATE_ACTIVE
        with patch.dict("os.environ", {}, clear=True), \
             patch("executor.Executor.execute_app", return_value=(True, "Opening Chrome...")), \
             patch.object(engine.execution_engine.observer, "is_process_running", return_value=True), \
             patch.object(engine.execution_engine.observer, "observe_state", return_value={"telemetry_available": True, "process_running": True, "process_checked": "chrome.exe", "timed_out": False, "app_launch_outcome": {"process_telemetry_available": True, "new_pid": True, "new_pids": [9001]}}), \
             patch.object(engine.app_resolver, "resolve", return_value="C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"):
            res = engine.process_command_to_result("open Chrome")
            self.assertTrue(res.success)
            ctx = engine.context_store.get_context()
            self.assertEqual(ctx.active_app, "Chrome")
            self.assertEqual(ctx.last_opened_app, "Chrome")
            self.assertEqual(ctx.last_opened_browser, "Chrome")

    def test_tg1_b_browser_ref_not_overridden_by_notepad(self):
        """
        Test B — Browser reference is not overridden by Notepad:
        Sequence:
        1. Open Chrome
        2. Open Notepad
        3. Execute 'close browser'
        Verify:
        - Resolution target is Chrome.
        - Notepad is NOT selected.
        - Edge is NOT selected.
        - No real applications are launched.
        """
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_2b4c_tg1b_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("chrome.exe", "notepad.exe"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        herm_res = AppResolver(
            trusted_roots=(tmp_dir, *get_default_trusted_executable_roots()),
            app_index={
                "chrome": os.path.join(tmp_dir, "chrome.exe"),
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        engine = ArcEngine(allow_close=True)
        engine.app_resolver = herm_res
        engine.planner.app_resolver = herm_res
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        with patch.dict("os.environ", {}, clear=True), \
             patch("executor.Executor.execute_app", return_value=(True, "Opened")), \
             patch.object(engine.execution_engine.observer, "is_process_running", return_value=True), \
             patch.object(engine.execution_engine.observer, "observe_state", return_value={"telemetry_available": True, "process_running": True, "timed_out": False, "app_launch_outcome": {"process_telemetry_available": True, "new_pid": True, "new_pids": [9001]}}):
            
            # 1. Open Chrome
            with patch.object(engine.app_resolver, "resolve", return_value="C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"):
                res1 = engine.process_command_to_result("open Chrome")
                self.assertTrue(res1.success)

            # 2. Open Notepad
            with patch.object(engine.app_resolver, "resolve", return_value="C:\\Windows\\notepad.exe"):
                res2 = engine.process_command_to_result("open Notepad")
                self.assertTrue(res2.success)

            ctx = engine.context_store.get_context()
            self.assertEqual(ctx.active_app, "notepad")
            self.assertEqual(ctx.last_opened_browser, "Chrome")

            # 3. Execute 'close browser'
            with patch("app_closer.AppCloser.close_app", return_value=(True, "Closed Chrome")) as mock_close, \
                 patch.object(engine.execution_engine.observer, "observe_state", return_value={"telemetry_available": True, "process_running": False, "process_checked": "chrome.exe", "timed_out": False}):
                res3 = engine.process_command_to_result("close browser")
                self.assertTrue(res3.success)
                # Verify Chrome was closed, NOT Notepad and NOT Edge
                mock_close.assert_called_once()
                called_app = mock_close.call_args[0][0]
                self.assertIn("chrome", called_app.lower())
                self.assertNotIn("notepad", called_app.lower())
                self.assertNotIn("edge", called_app.lower())

    def test_tg1_c_no_browser_context(self):
        """
        Test C — No browser context:
        When no browser identity exists:
        'close browser'
        Verify:
        - ARC returns unresolved/unavailable.
        - No unrelated application is selected.
        - No default browser is silently selected.
        """
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_2b4c_tg1_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("chrome.exe", "notepad.exe"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        herm_res = AppResolver(
            trusted_roots=(tmp_dir, *get_default_trusted_executable_roots()),
            app_index={
                "chrome": os.path.join(tmp_dir, "chrome.exe"),
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        engine = ArcEngine()
        engine.app_resolver = herm_res
        engine.planner.app_resolver = herm_res
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        # Only Notepad in context
        engine.context_store.get_context().active_app = "notepad"
        engine.context_store.get_context().last_opened_app = "notepad"
        engine.context_store.get_context().last_opened_browser = None

        with patch.dict("os.environ", {}, clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_close:
            res = engine.process_command_to_result("close browser")
            self.assertFalse(res.success)
            self.assertIn("Could not resolve reference 'browser'", res.message)
            mock_close.assert_not_called()

    def test_tg1_d_explicit_browser_target(self):
        """
        Test D — Explicit browser target:
        Verify:
        - 'close chrome' resolves to Chrome.
        - 'close edge' resolves to Edge.
        """
        ctx = Context()
        intent_chrome = Intent(raw_command="close chrome", goal="CLOSE_APP", entities={"target_app": "chrome"})
        enriched_c, res_c = self.resolver.resolve(intent_chrome, ctx)
        self.assertEqual(res_c.status, ResolutionStatus.RESOLVED)
        self.assertEqual(enriched_c.entities.get("target_app"), "chrome")

        intent_edge = Intent(raw_command="close edge", goal="CLOSE_APP", entities={"target_app": "edge"})
        enriched_e, res_e = self.resolver.resolve(intent_edge, ctx)
        self.assertEqual(res_e.status, ResolutionStatus.RESOLVED)
        self.assertEqual(enriched_e.entities.get("target_app"), "edge")

    def test_tg1_e_existing_contextual_behavior(self):
        """
        Test E — Contextual close fail-closed & live foreground behavior:
        - Missing window_resolver or empty desktop -> UNAVAILABLE (never falls back to AppCloser).
        - Populated matching live foreground window -> resolves to CLOSE_WINDOW with binding.
        """
        from models import WindowDisplayState, WindowInfo
        from window_resolver import MockWindowResolver

        # Empty context without resolver
        ctx_empty = Context()
        intent_it = Intent(raw_command="close it", goal="CLOSE", entities={"target": "it"})
        _, res_empty = self.resolver.resolve(intent_it, ctx_empty)
        self.assertEqual(res_empty.status, ResolutionStatus.UNAVAILABLE)

        # Populated context without window_resolver MUST also fail closed
        ctx_populated = Context(active_app="notepad")
        _, res_no_wr = self.resolver.resolve(intent_it, ctx_populated)
        self.assertEqual(res_no_wr.status, ResolutionStatus.UNAVAILABLE)

        # With live matching Notepad foreground window -> resolves to CLOSE_WINDOW
        wr = MockWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        enriched, res_pop = self.resolver.resolve(intent_it, ctx_populated, window_resolver=wr)
        self.assertEqual(res_pop.status, ResolutionStatus.RESOLVED)
        self.assertEqual(res_pop.resolved_entity, "Untitled - Notepad")
        self.assertEqual(enriched.goal, "CLOSE_WINDOW")
        self.assertEqual(enriched.entities.get("target"), "Untitled - Notepad")


class TestMultiWordAliasResolutionRemediation(unittest.TestCase):
    """
    TG-2: Multi-Word Alias Resolution Remediation Tests (hermetic via injected indexes/roots)
    """

    def setUp(self):
        self.resolver = AppResolver(
            app_index={},
            start_menu_roots=[],
            install_roots=[],
            uwp_index={},
            enable_execution_alias=False,
        )

    def test_tg2_vs_code_alias_resolution_environment_independent(self):
        """
        Verify these all resolve to the same canonical VS Code target:
        - 'VS Code'
        - 'Visual Studio Code'
        - 'vscode'
        - 'code'
        Hermetic injected app_index without reading the host Start Menu.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            canonical_target = os.path.join(real_tmp, "Code.exe")
            with open(canonical_target, "wb") as f:
                f.write(b"MZ")
            resolver = AppResolver(
                trusted_roots=(real_tmp,),
                app_index={
                    "visual studio code": canonical_target,
                    "notepad": "notepad.exe",
                },
                start_menu_roots=[],
                install_roots=[],
                uwp_index={},
                enable_execution_alias=False,
            )

            self.assertEqual(resolver.resolve("VS Code"), canonical_target)
            self.assertEqual(resolver.resolve("Visual Studio Code"), canonical_target)
            self.assertEqual(resolver.resolve("vscode"), canonical_target)
            self.assertEqual(resolver.resolve("code"), canonical_target)

    def test_tg2_ms_edge_resolution(self):
        """
        Verify:
        - 'MS Edge' resolves to Edge.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            edge_path = os.path.join(real_tmp, "msedge.exe")
            with open(edge_path, "wb") as f:
                f.write(b"MZ")
            resolver = AppResolver(
                trusted_roots=(real_tmp,),
                app_index={},
                start_menu_roots=[],
                install_roots=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            with patch.object(resolver, "_find_browser", side_effect=lambda b: edge_path if b == "edge" else None):
                self.assertEqual(resolver.resolve("MS Edge"), edge_path)
                self.assertEqual(resolver.resolve("Edge"), edge_path)
                self.assertEqual(resolver.resolve("Microsoft Edge"), edge_path)

    def test_tg2_ms_word_resolution(self):
        """
        Verify:
        - 'MS Word' resolves to Word.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            word_path = os.path.join(real_tmp, "WINWORD.EXE")
            with open(word_path, "wb") as f:
                f.write(b"MZ")
            resolver = AppResolver(
                trusted_roots=(real_tmp,),
                app_index={"word": word_path},
                start_menu_roots=[],
                install_roots=[],
                uwp_index={},
                enable_execution_alias=False,
            )

            self.assertEqual(resolver.resolve("MS Word"), word_path)
            self.assertEqual(resolver.resolve("Word"), word_path)
            self.assertEqual(resolver.resolve("Microsoft Word"), word_path)

    def test_tg2_negative_matching_visual_studio_vs_code(self):
        """
        Verify negative matching: 'Visual Studio' does NOT resolve to 'Code.exe',
        hermetically even on machines with only VS Code installed.
        """
        code_path = "C:\\Program Files\\Microsoft VS Code\\Code.exe"
        resolver = AppResolver(
            app_index={"visual studio code": code_path},
            start_menu_roots=[],
            install_roots=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        self.assertIsNone(resolver.resolve("Visual Studio"))

    def test_tg2_ambiguous_terms_remain_ambiguous(self):
        """
        Verify ambiguous terms remain ambiguous and no unintended substring matching is introduced.
        """
        resolver = AppResolver(
            app_index={
                "registry editor": "C:\\Windows\\regedit.exe",
                "task manager": "C:\\Windows\\system32\\taskmgr.exe",
                "visual studio code": "C:\\Program Files\\Microsoft VS Code\\Code.exe",
            },
            start_menu_roots=[],
            install_roots=[],
            uwp_index={},
            enable_execution_alias=False,
        )

        self.assertIsNone(resolver.resolve("editor"))
        self.assertIsNone(resolver.resolve("terminal"))
        self.assertIsNone(resolver.resolve("tool"))
        self.assertIsNone(resolver.resolve("manager"))


if __name__ == "__main__":
    unittest.main()
