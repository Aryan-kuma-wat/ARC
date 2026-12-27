"""
ARC Gate 5C.10 — Execution Dependency Injection & Isolation Verification Tests (ARC-SEC-01)

Verifies:
1. Engine injection reaches action execution.
2. Action uses the exact instance injected into the engine.
3. Actions do not instantiate an Executor or other execution helper if one is not provided.
4. AppCloser injection works identically.
5. OS boundary isolation (verify zero subprocess/real execution calls).
6. Missing dependency fail-closed behavior (action fails closed if dependency is missing).
7. Action registry and planner correctly propagate dependencies.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from actions import (
    AppLaunchAction,
    FileOpenAction,
    WebOpenAction,
    AppCloseAction,
    CreateFilePrepareAction,
)
from action_registry import ActionRegistry
from app_closer import AppCloser
from app_resolver import AppResolver
from arc_engine import ArcEngine
from executor import Executor, validate_trusted_executable_path
from models import Intent, Plan, ExecutionStatus
from planner import Planner


class TestGate5C10ExecutionDIIsolation(unittest.TestCase):
    """Offline unit test suite for ARC-SEC-01 Execution Dependency Injection Isolation"""

    def setUp(self):
        # Offline mock execution dependencies
        self.mock_executor = MagicMock(spec=Executor)
        self.mock_executor.execute_app.return_value = (True, "Mock launch successful")
        self.mock_executor.execute_file.return_value = (True, "Mock file open successful")
        self.mock_executor.execute_website.return_value = (True, "Mock web open successful")

        self.mock_app_closer = MagicMock(spec=AppCloser)
        self.mock_app_closer.close_app.return_value = (True, "Mock close successful")
        self.mock_app_closer.resolve_app_name_to_process.return_value = "notepad.exe"
        self.mock_app_closer.is_process_running.return_value = False

        # Clean environment without development safety freeze
        self.clean_env = {k: v for k, v in os.environ.items() if k != "ANTIGRAVITY_AGENT"}

        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c10_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("notepad.exe", "WINWORD.EXE", "chrome.exe"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        # M6.9: Phase 1 now asks the executor to check the resolved path against ITS roots. The spec'd
        # mock answers with the real validator over the same temp roots the resolver trusts.
        self.mock_executor.prevalidate_launch_path.side_effect = (
            lambda p: validate_trusted_executable_path(p, trusted_roots=(tmp_dir,))
        )
        self.hermetic_app_resolver = AppResolver(
            trusted_roots=(tmp_dir,),
            app_index={
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
                "word": os.path.join(tmp_dir, "WINWORD.EXE"),
                "chrome": os.path.join(tmp_dir, "chrome.exe"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )

    # -------------------------------------------------------------------------
    # Test 1: Engine injection reaches action execution
    # -------------------------------------------------------------------------
    def test_01_engine_injection_reaches_action_execution(self):
        """Verify that an executor injected into ArcEngine is invoked during command execution"""
        with patch.dict(os.environ, self.clean_env, clear=True), \
             patch.object(AppCloser, "is_process_running", return_value=False), \
             patch("observer.Observer.is_process_running", return_value=True), \
             patch("observer.Observer._get_running_processes", side_effect=[[(4, "system")], [(4, "system"), (9001, "notepad.exe")], [(4, "system"), (9001, "notepad.exe")]]):
            engine = ArcEngine(executor=self.mock_executor, app_closer=self.mock_app_closer, allow_close=True)
            engine.state = ArcEngine.STATE_ACTIVE
            engine.app_resolver = self.hermetic_app_resolver
            engine.planner.app_resolver = self.hermetic_app_resolver
            result = engine.process_command_to_result("open notepad")

            self.assertEqual(result.status, ExecutionStatus.SUCCESS)
            self.mock_executor.execute_app.assert_called_once()
            called_path = self.mock_executor.execute_app.call_args[0][0]
            self.assertTrue(called_path.endswith("notepad.exe") or "notepad" in called_path.lower())

    # -------------------------------------------------------------------------
    # Test 2: Dependency identity
    # -------------------------------------------------------------------------
    def test_02_dependency_identity(self):
        """Verify exact instance identity across Engine -> Planner -> ActionRegistry -> Action"""
        with patch.dict(os.environ, self.clean_env, clear=True):
            engine = ArcEngine(executor=self.mock_executor, app_closer=self.mock_app_closer, allow_close=True)
            engine.state = ArcEngine.STATE_ACTIVE
            engine.app_resolver = self.hermetic_app_resolver
            engine.planner.app_resolver = self.hermetic_app_resolver

            # Engine level identity
            self.assertIs(engine.executor, self.mock_executor)
            self.assertIs(engine.app_closer, self.mock_app_closer)

            # Planner level identity
            self.assertIs(engine.planner.executor, self.mock_executor)
            self.assertIs(engine.planner.app_closer, self.mock_app_closer)

            # Plan level action identity (AppLaunch)
            plan_launch = engine.planner.create_plan(Intent(goal="OPEN_APP", entities={"target_app": "notepad"}))
            self.assertTrue(plan_launch.is_valid)
            self.assertEqual(len(plan_launch.actions), 1)
            action_launch = plan_launch.actions[0]
            self.assertIsInstance(action_launch, AppLaunchAction)
            self.assertIs(action_launch.executor, self.mock_executor)
            self.assertIs(action_launch.app_closer, self.mock_app_closer)

            # Plan level action identity (AppClose)
            plan_close = engine.planner.create_plan(Intent(goal="CLOSE_APP", entities={"target_app": "notepad"}))
            self.assertTrue(plan_close.is_valid)
            self.assertEqual(len(plan_close.actions), 1)
            action_close = plan_close.actions[0]
            self.assertIsInstance(action_close, AppCloseAction)
            self.assertIs(action_close.app_closer, self.mock_app_closer)

    # -------------------------------------------------------------------------
    # Test 3: Actions do not instantiate an Executor or other execution helper
    # -------------------------------------------------------------------------
    def test_03_no_independent_executor_or_closer_creation(self):
        """Verify that action constructors and planning do not create fallback Executor or AppCloser"""
        def forbid_executor_init(self, *args, **kwargs):
            raise AssertionError("Forbidden independent Executor instantiation detected!")

        def forbid_closer_init(self, *args, **kwargs):
            raise AssertionError("Forbidden independent AppCloser instantiation detected!")

        with patch.object(Executor, "__init__", side_effect=forbid_executor_init), \
             patch.object(AppCloser, "__init__", side_effect=forbid_closer_init):

            # Constructing actions without dependencies must NOT trigger fallback instantiations
            a1 = AppLaunchAction("notepad", app_resolver=self.hermetic_app_resolver)
            self.assertIsNone(a1.executor)
            self.assertIsNone(a1.app_closer)

            a2 = FileOpenAction("test.txt")
            self.assertIsNone(a2.executor)

            a3 = WebOpenAction("https://example.com", app_resolver=self.hermetic_app_resolver)
            self.assertIsNone(a3.executor)

            a4 = AppCloseAction("notepad")
            self.assertIsNone(a4.app_closer)

            a5 = CreateFilePrepareAction("word", app_resolver=self.hermetic_app_resolver)
            self.assertIsNone(a5.executor)
            self.assertIsNone(a5.app_closer)

            # Planning using an injected planner must NOT trigger new Executor or AppCloser instantiations
            planner = Planner(app_resolver=self.hermetic_app_resolver, executor=self.mock_executor, app_closer=self.mock_app_closer)
            plan = planner.create_plan(Intent(goal="OPEN_APP", entities={"target_app": "notepad"}))
            self.assertTrue(plan.is_valid)
            self.assertIs(plan.actions[0].executor, self.mock_executor)

    # -------------------------------------------------------------------------
    # Test 4: AppCloser injection works identically
    # -------------------------------------------------------------------------
    def test_04_app_closer_injection(self):
        """Verify that an app closer injected into ArcEngine is invoked during close execution"""
        with patch.dict(os.environ, self.clean_env, clear=True), \
             patch.object(AppCloser, "is_process_running", return_value=False), \
             patch("observer.Observer.is_process_running", return_value=False):
            engine = ArcEngine(executor=self.mock_executor, app_closer=self.mock_app_closer, allow_close=True)
            engine.state = ArcEngine.STATE_ACTIVE
            engine.app_resolver = self.hermetic_app_resolver
            engine.planner.app_resolver = self.hermetic_app_resolver
            result = engine.process_command_to_result("close notepad")

            self.assertEqual(result.status, ExecutionStatus.SUCCESS)
            self.mock_app_closer.close_app.assert_called_once_with("notepad")

    # -------------------------------------------------------------------------
    # Test 5: OS boundary isolation (verify zero subprocess/real execution calls)
    # -------------------------------------------------------------------------
    def test_05_os_boundary_isolation(self):
        """Verify zero subprocess, os.startfile, or os.system calls during execution with injected dependencies"""
        with patch.dict(os.environ, self.clean_env, clear=True), \
             patch("subprocess.Popen") as mock_popen, \
             patch("subprocess.run") as mock_run, \
             patch("os.startfile", create=True) as mock_startfile, \
             patch("os.system") as mock_system, \
             patch.object(AppCloser, "is_process_running", return_value=False):

            engine = ArcEngine(executor=self.mock_executor, app_closer=self.mock_app_closer, allow_close=True)
            engine.state = ArcEngine.STATE_ACTIVE
            engine.app_resolver = self.hermetic_app_resolver
            engine.planner.app_resolver = self.hermetic_app_resolver

            # Execute launch command with Observer reporting process active
            with patch("observer.Observer.is_process_running", return_value=True), \
                 patch("observer.Observer._get_running_processes", side_effect=[[(4, "system")], [(4, "system"), (9001, "notepad.exe")], [(4, "system"), (9001, "notepad.exe")]]):
                res_launch = engine.process_command_to_result("open notepad")
                self.assertEqual(res_launch.status, ExecutionStatus.SUCCESS)

            # Execute close command with Observer reporting process terminated
            with patch("observer.Observer.is_process_running", return_value=False):
                res_close = engine.process_command_to_result("close notepad")
                self.assertEqual(res_close.status, ExecutionStatus.SUCCESS)

            # Verify zero real OS execution primitives were invoked
            mock_popen.assert_not_called()
            mock_run.assert_not_called()
            mock_startfile.assert_not_called()
            mock_system.assert_not_called()

    # -------------------------------------------------------------------------
    # Test 6: Missing dependency fail-closed behavior
    # -------------------------------------------------------------------------
    def test_06_missing_dependency_fail_closed(self):
        """Verify that every execution-capable action fails closed deterministically when dependencies are omitted"""
        # AppLaunchAction without executor
        action_app = AppLaunchAction("notepad", app_resolver=self.hermetic_app_resolver, executor=None)
        success, msg, data = action_app.execute()
        self.assertFalse(success)
        self.assertIn("Missing execution dependency", msg)
        self.assertEqual(data, {})

        # FileOpenAction without executor
        action_file = FileOpenAction("test.txt", executor=None)
        success, msg, data = action_file.execute()
        self.assertFalse(success)
        self.assertIn("Missing execution dependency", msg)
        self.assertEqual(data, {})

        # WebOpenAction without executor
        action_web = WebOpenAction("https://example.com", executor=None)
        success, msg, data = action_web.execute()
        self.assertFalse(success)
        self.assertIn("Missing execution dependency", msg)
        self.assertEqual(data, {})

        # AppCloseAction without app_closer
        action_close = AppCloseAction("notepad", app_closer=None)
        success, msg, data = action_close.execute()
        self.assertFalse(success)
        self.assertIn("Missing execution dependency", msg)
        self.assertEqual(data, {})

        # CreateFilePrepareAction without executor
        action_prep = CreateFilePrepareAction("word", app_resolver=self.hermetic_app_resolver, executor=None)
        success, msg, data = action_prep.execute()
        self.assertFalse(success)
        self.assertIn("Missing execution dependency", msg)
        self.assertEqual(data, {})

    # -------------------------------------------------------------------------
    # Test 7: Action registry and planner correctly propagate dependencies
    # -------------------------------------------------------------------------
    def test_07_action_registry_and_planner_propagation(self):
        """Verify ActionRegistry.create_action and Planner.create_plan faithfully propagate injected dependencies"""
        registry = ActionRegistry()

        # Check propagation for all intent goals via ActionRegistry
        intent_goals = [
            Intent(goal="OPEN_APP", entities={"target_app": "notepad"}),
            Intent(goal="OPEN_FILE", entities={"path_ref": "test.txt"}),
            Intent(goal="OPEN_WEBSITE", entities={"website": "https://example.com"}),
            Intent(goal="OPEN_IN_BROWSER", entities={"website": "https://example.com", "browser": "chrome"}),
            Intent(goal="CREATE_NEW_FILE", entities={"target_app": "notepad"}),
            Intent(goal="CLOSE_APP", entities={"target_app": "notepad"}),
            Intent(goal="OPEN_TARGET", entities={"target": "notepad"}),
        ]

        for intent in intent_goals:
            actions = registry.create_action(
                intent,
                app_resolver=self.hermetic_app_resolver,
                executor=self.mock_executor,
                app_closer=self.mock_app_closer
            )
            self.assertTrue(len(actions) > 0, f"Expected actions for goal {intent.goal}")
            for a in actions:
                if hasattr(a, "executor"):
                    self.assertIs(a.executor, self.mock_executor, f"Executor not propagated for {a.name}")
                if hasattr(a, "app_closer"):
                    self.assertIs(a.app_closer, self.mock_app_closer, f"AppCloser not propagated for {a.name}")

        # Check propagation when dependencies are None (no silent fallback creation)
        for intent in intent_goals:
            actions_none = registry.create_action(
                intent,
                app_resolver=self.hermetic_app_resolver,
                executor=None,
                app_closer=None
            )
            self.assertTrue(len(actions_none) > 0)
            for a in actions_none:
                if hasattr(a, "executor"):
                    self.assertIsNone(a.executor)
                if hasattr(a, "app_closer"):
                    self.assertIsNone(a.app_closer)

        # Check Planner propagation
        planner = Planner(app_resolver=self.hermetic_app_resolver, executor=self.mock_executor, app_closer=self.mock_app_closer)
        plan = planner.create_plan(intent_goals)
        self.assertEqual(len(plan.actions), len(intent_goals))
        for a in plan.actions:
            if hasattr(a, "executor"):
                self.assertIs(a.executor, self.mock_executor)
            if hasattr(a, "app_closer"):
                self.assertIs(a.app_closer, self.mock_app_closer)


if __name__ == "__main__":
    unittest.main()
