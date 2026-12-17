"""
ARC Gate 5D Milestone M5D.23 Unit & Security Audit Tests
Production Authorization Boundary & Test Isolation Audit.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.

COVERS:
- Group A: Production Default Denial (all 7 actions denied by default on ExecutionEngine & ArcEngine)
- Group B: Environment & Constructor Bypass Elimination (ARC_TEST_LEGACY_MOCK_COMPAT & _legacy_test_mock_compat cannot bypass)
- Group C: Test-Only Adapter Isolation (legacy adapter lives strictly in tests/conftest.py; never authorizes native User32)
- Group D: Direct Native Action Execution Safeguards (direct action.execute() denied by default; resolver checks enforced)
- Group E: User-Facing Entry Point & CLI Traceability (process_command, process_command_to_result, arc.main, execute_plan)
- Group F: Production vs Mock Separation & No Cross-Test Leakage
- Group G: Whole-Chain Prevalidation Atomicity (zero partial dispatch, zero mock/native mutation)
- Group H: Unknown & Malformed Action Metadata Fail-Closed
"""

import inspect
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from typing import Dict, Any

import arc
import arc_engine
import execution_engine as execution_engine_mod
from action_registry import ActionRegistry
from app_resolver import AppResolver
from executor import get_default_trusted_executable_roots
from actions import (
    Action,
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMaximizeAction,
    WindowRestoreAction,
    WindowCloseAction,
    WindowMoveAction,
    WindowResizeAction,
)
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from models import (
    ExecutionStatus,
    ExpectedState,
    FailureCategory,
    Intent,
    Plan,
    ProposalStatus,
    ReasoningProposal,
    RiskLevel,
    WindowDisplayState,
    WindowInfo,
)
from reasoner import BaseReasoner
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


class BaseGate5D23Fixture(unittest.TestCase):
    """Shared offline fixture providing deterministic mock windows and User32 spies."""

    def setUp(self):
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.registry = ActionRegistry()
        self.mock_resolver = MockWindowResolver()
        self.default_window = WindowInfo(
            hwnd=1001,
            pid=2001,
            title="Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=100,
            y=100,
            width=800,
            height=600,
        )
        self.other_window = WindowInfo(
            hwnd=1002,
            pid=2002,
            title="Calculator",
            class_name="ApplicationFrameWindow",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
            x=200,
            y=200,
            width=500,
            height=500,
        )
        self.mock_resolver.add_window(self.default_window)
        self.mock_resolver.add_window(self.other_window)

    def tearDown(self):
        self._env_patch.stop()

    def _create_all_seven_actions(self, resolver):
        return [
            WindowFocusAction("Notepad", window_resolver=resolver),
            WindowMinimizeAction("Notepad", window_resolver=resolver),
            WindowMaximizeAction("Notepad", window_resolver=resolver),
            WindowRestoreAction("Notepad", window_resolver=resolver),
            WindowCloseAction("Notepad", window_resolver=resolver),
            WindowMoveAction("Notepad", x=300, y=300, window_resolver=resolver),
            WindowResizeAction("Notepad", width=1024, height=768, window_resolver=resolver),
        ]

    def _create_native_spy_resolver(self, **kwargs) -> WindowsApiResolver:
        mock_user32 = MagicMock()
        mock_user32.IsWindow.return_value = 1
        mock_user32.IsWindowVisible.return_value = 1
        mock_user32.IsIconic.return_value = 0
        mock_user32.IsZoomed.return_value = 0
        mock_user32.IsHungAppWindow.return_value = 0

        def _fake_get_pid(h, ptr):
            if ptr:
                try:
                    ptr._obj.value = 2001
                except Exception:
                    setattr(ptr, "value", 2001)
            return 2001

        def _fake_get_title(h, buf, _maxlen):
            setattr(buf, "value", "Notepad")
            return len("Notepad")

        def _fake_enum_windows(cb, _lparam):
            cb(1001, 0)
            return True

        mock_user32.GetWindowThreadProcessId.side_effect = _fake_get_pid
        mock_user32.GetWindowTextLengthW.return_value = 32
        mock_user32.GetWindowTextW.side_effect = _fake_get_title
        mock_user32.GetClassNameW.side_effect = lambda h, buf, _l: setattr(buf, "value", "Notepad") or len("Notepad")
        mock_user32.EnumWindows.side_effect = _fake_enum_windows
        mock_user32.GetForegroundWindow.return_value = 1002
        mock_user32.SetForegroundWindow.return_value = 1
        mock_user32.BringWindowToTop.return_value = 1
        mock_user32.ShowWindow.return_value = 1
        mock_user32.CloseWindow.return_value = 1
        mock_user32.PostMessageW.return_value = 1
        mock_user32.SetWindowPos.return_value = 1

        mock_kernel32 = MagicMock()
        mock_kernel32.OpenProcess.side_effect = lambda _acc, _inh, pid: 100 if pid == 2001 else 0

        def _fake_query_img(handle, _flags, buf, _plen):
            if handle == 100 and buf is not None:
                buf.value = r"C:\Windows\System32\notepad.exe"
                return 1
            return 0

        mock_kernel32.QueryFullProcessImageNameW.side_effect = _fake_query_img
        mock_kernel32.CloseHandle.return_value = 1

        resolver = WindowsApiResolver(user32=mock_user32, kernel32=mock_kernel32, **kwargs)
        resolver._spy_user32 = mock_user32
        return resolver

    def _assert_zero_native_dispatches(self, spy_user32: MagicMock):
        self.assertEqual(spy_user32.SetForegroundWindow.call_count, 0)
        self.assertEqual(spy_user32.BringWindowToTop.call_count, 0)
        self.assertEqual(spy_user32.ShowWindow.call_count, 0)
        self.assertEqual(spy_user32.CloseWindow.call_count, 0)
        self.assertEqual(spy_user32.PostMessageW.call_count, 0)
        self.assertEqual(spy_user32.SetWindowPos.call_count, 0)


# ==============================================================================
# Group A — Production Default Denial (All 7 Window Actions)
# ==============================================================================
class TestGroupA_ProductionDefaultDenial(BaseGate5D23Fixture):
    """All seven Gate 5D actions must be denied by default in production configuration."""

    def test_default_execution_engine_denies_all_seven_mock_and_native(self):
        native_spy = self._create_native_spy_resolver(
            allow_focus=True,
            allow_minimize=True,
            allow_maximize=True,
            allow_restore=True,
            allow_close=True,
            allow_move=True,
            allow_resize=True,
        )
        for label, resolver in [("mock", self.mock_resolver), ("native_all_enabled", native_spy)]:
            engine = ExecutionEngine(window_resolver=resolver, action_registry=self.registry)
            # Prepare minimized state for restore test on mock
            for act in self._create_all_seven_actions(resolver):
                if isinstance(act, WindowRestoreAction) and isinstance(resolver, MockWindowResolver):
                    resolver.set_window_display_state(1001, WindowDisplayState.MINIMIZED)
                plan = Plan(intent=Intent(goal=act.name.upper()), actions=[act])
                res = engine.execute_plan(plan)
                self.assertEqual(
                    res.status,
                    ExecutionStatus.FAILED,
                    f"Default ExecutionEngine ({label}) must fail closed for {act.name}",
                )
                self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
                self.assertIn("not authorized by the engine policy", res.error)

        self._assert_zero_native_dispatches(native_spy._spy_user32)
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertIsNotNone(w)
        self.assertEqual((w.x, w.y, w.width, w.height), (100, 100, 800, 600))
        self.assertEqual(self.mock_resolver.get_foreground_window().hwnd, 1002)

    def test_default_arc_engine_denies_all_seven_actions(self):
        arc_eng = ArcEngine(window_resolver=self.mock_resolver)
        for act in self._create_all_seven_actions(self.mock_resolver):
            auth_ok, msg = arc_eng.execution_engine.is_action_authorized(act)
            self.assertFalse(auth_ok, f"Default ArcEngine must deny {act.name}")
            self.assertIn("not authorized by the engine policy", msg)

    def test_arc_engine_use_real_windows_resolver_keeps_native_flags_disabled_by_default(self):
        """ArcEngine(use_real_windows_resolver=True) must not silently pre-enable native mutation flags."""
        arc_eng = ArcEngine(use_real_windows_resolver=True)
        res = arc_eng.window_resolver
        self.assertIsInstance(res, WindowsApiResolver)
        self.assertFalse(res._allow_focus)
        self.assertFalse(res._allow_minimize)
        self.assertFalse(res._allow_maximize)
        self.assertFalse(res._allow_restore)
        self.assertFalse(res._allow_close)
        self.assertFalse(res._allow_move)
        self.assertFalse(res._allow_resize)


# ==============================================================================
# Group B — Environment & Constructor Bypass Elimination
# ==============================================================================
class TestGroupB_ProductionBypassElimination(BaseGate5D23Fixture):
    """Production code must ignore test environment variables and reject compat kwargs."""

    def test_env_var_does_not_grant_authorization_in_production_execution_engine(self):
        with patch.dict(os.environ, {"ARC_TEST_LEGACY_MOCK_COMPAT": "1"}):
            engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
            for act in self._create_all_seven_actions(self.mock_resolver):
                auth_ok, msg = engine.is_action_authorized(act)
                self.assertFalse(auth_ok, f"ARC_TEST_LEGACY_MOCK_COMPAT=1 must NOT authorize {act.name}")
                self.assertIn("not authorized by the engine policy", msg)
                plan = Plan(intent=Intent(goal=act.name), actions=[act])
                res = engine.execute_plan(plan)
                self.assertEqual(res.status, ExecutionStatus.FAILED)

        # Mock state strictly unchanged
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.NORMAL)
        self.assertEqual((w.x, w.y, w.width, w.height), (100, 100, 800, 600))
        self.assertEqual(self.mock_resolver.get_foreground_window().hwnd, 1002)

    def test_env_var_does_not_grant_authorization_in_arc_engine(self):
        with patch.dict(os.environ, {"ARC_TEST_LEGACY_MOCK_COMPAT": "1"}):
            arc_eng = ArcEngine(window_resolver=self.mock_resolver)
            for act in self._create_all_seven_actions(self.mock_resolver):
                auth_ok, _ = arc_eng.execution_engine.is_action_authorized(act)
                self.assertFalse(auth_ok)

    def test_legacy_compat_constructor_kwarg_removed_from_production_classes(self):
        self.assertNotIn("_legacy_test_mock_compat", inspect.signature(ExecutionEngine.__init__).parameters)
        self.assertNotIn("_legacy_test_mock_compat", inspect.signature(ArcEngine.__init__).parameters)

        with self.assertRaises(TypeError):
            ExecutionEngine(window_resolver=self.mock_resolver, _legacy_test_mock_compat=True)

        with self.assertRaises(TypeError):
            ArcEngine(window_resolver=self.mock_resolver, _legacy_test_mock_compat=True)

    def test_production_execution_engine_module_has_no_mock_resolver_or_env_compat_references(self):
        src = inspect.getsource(execution_engine_mod)
        self.assertNotIn("ARC_TEST_LEGACY_MOCK_COMPAT", src)
        self.assertNotIn("_legacy_test_mock_compat", src)
        self.assertNotIn("MockWindowResolver", src)


# ==============================================================================
# Group C — Test-Only Adapter Cannot Authorize Native User32 Dispatch
# ==============================================================================
class TestGroupC_TestCompatibilityIsolation(BaseGate5D23Fixture):
    """Test-only adapter in tests/conftest.py cannot authorize WindowsApiResolver or native calls."""

    def test_test_adapter_cannot_authorize_windows_api_resolver(self):
        from tests.conftest import legacy_mock_authorize

        native_spy = self._create_native_spy_resolver(
            allow_focus=True,
            allow_minimize=True,
            allow_maximize=True,
            allow_restore=True,
            allow_close=True,
            allow_move=True,
            allow_resize=True,
        )
        engine = ExecutionEngine(window_resolver=native_spy, action_registry=self.registry)

        for act in self._create_all_seven_actions(native_spy):
            allowed, msg = legacy_mock_authorize(engine, act, ExecutionEngine.is_action_authorized)
            self.assertFalse(allowed, f"Legacy mock adapter must NEVER authorize native resolver for {act.name}")
            self.assertIn("not authorized by the engine policy", msg)

        self._assert_zero_native_dispatches(native_spy._spy_user32)

    def test_test_adapter_respects_explicit_denial_and_unknown_actions(self):
        from tests.conftest import legacy_mock_authorize

        # Explicit allow_focus=False overrides test adapter
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=False,
        )
        act = WindowFocusAction("Notepad", window_resolver=self.mock_resolver)
        allowed, _ = legacy_mock_authorize(engine, act, ExecutionEngine.is_action_authorized)
        self.assertFalse(allowed)

        # Unmapped unknown action fails closed even with MockWindowResolver
        class GhostWindowAction(Action):
            def __init__(self):
                super().__init__(name="WindowGhost", parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return {}
            def rollback(self): return True, ""
            def get_expected_state(self): return ExpectedState()

        unconfigured_engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        allowed_ghost, _ = legacy_mock_authorize(unconfigured_engine, GhostWindowAction(), ExecutionEngine.is_action_authorized)
        self.assertFalse(allowed_ghost)


# ==============================================================================
# Group D — Direct Native Action Execution Safeguards
# ==============================================================================
class TestGroupD_DirectNativeActionExecution(BaseGate5D23Fixture):
    """Direct action.execute() calls cannot bypass WindowsApiResolver opt-ins or validation safeguards."""

    def test_direct_native_execution_all_seven_denied_when_opt_in_false(self):
        native_spy = self._create_native_spy_resolver()  # All 7 allow_* flags default to False
        actions = [
            WindowFocusAction("Notepad", window_resolver=native_spy),
            WindowMinimizeAction("Notepad", window_resolver=native_spy),
            WindowMaximizeAction("Notepad", window_resolver=native_spy),
            WindowRestoreAction("Notepad", window_resolver=native_spy),
            WindowCloseAction("Notepad", window_resolver=native_spy),
            WindowMoveAction("Notepad", x=250, y=250, window_resolver=native_spy),
            WindowResizeAction("Notepad", width=900, height=700, window_resolver=native_spy),
        ]

        # Ensure restore passes action precheck when simulating iconic state in User32
        for act in actions:
            if isinstance(act, WindowRestoreAction):
                native_spy._spy_user32.IsIconic.return_value = 1
            else:
                native_spy._spy_user32.IsIconic.return_value = 0

            succ, msg, data = act.execute()
            self.assertFalse(succ, f"Direct native execute() for {act.name} must fail when opt-in is False")
            if isinstance(act, WindowCloseAction):
                self.assertIn(data.get("status"), ("ACTION_FAILED", "AUTHORIZATION_REQUIRED"))
            else:
                self.assertEqual(data.get("status"), "ACTION_FAILED")

        self._assert_zero_native_dispatches(native_spy._spy_user32)

    def test_direct_action_cannot_instantiate_hidden_resolver(self):
        for cls, kwargs in [
            (WindowFocusAction, {"target": "Notepad"}),
            (WindowMinimizeAction, {"target": "Notepad"}),
            (WindowMaximizeAction, {"target": "Notepad"}),
            (WindowRestoreAction, {"target": "Notepad"}),
            (WindowCloseAction, {"target": "Notepad"}),
            (WindowMoveAction, {"target": "Notepad", "x": 100, "y": 100}),
            (WindowResizeAction, {"target": "Notepad", "width": 800, "height": 600}),
        ]:
            with self.assertRaises(ValueError):
                cls(window_resolver=None, **kwargs)
            with self.assertRaises(TypeError):
                cls(window_resolver="not_a_resolver", **kwargs)

    def test_direct_native_safeguards_enforce_pid_identity_and_hidden_state(self):
        native_spy = self._create_native_spy_resolver(allow_move=True, allow_resize=True)
        move_act = WindowMoveAction("Notepad", x=300, y=300, window_resolver=native_spy)
        valid, _ = move_act.validate()
        self.assertTrue(valid)

        # Simulate PID change (HWND recycled by OS before execute)
        def _mutated_pid(h, ptr):
            if ptr:
                ptr._obj.value = 9999
            return 9999

        native_spy._spy_user32.GetWindowThreadProcessId.side_effect = _mutated_pid
        succ, msg, data = move_act.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self._assert_zero_native_dispatches(native_spy._spy_user32)

        # Hidden window rejected directly by WindowsApiResolver even with allow_resize=True
        native_spy._spy_user32.IsWindowVisible.return_value = 0
        self.assertFalse(native_spy.resize_window(1001, 800, 600))
        self.assertEqual(native_spy._spy_user32.SetWindowPos.call_count, 0)


# ==============================================================================
# Group E — User-Facing Entry Point Audit
# ==============================================================================
class TestGroupE_UserFacingEntryPointAudit(BaseGate5D23Fixture):
    """Every public user-facing entry point routes through safety checks & ExecutionEngine authorization."""

    def test_arc_engine_has_no_unprotected_execute_plan_bypass(self):
        # Verify ArcEngine does not expose a side-door execute_plan method that skips policy
        self.assertFalse(hasattr(ArcEngine, "execute_plan"))

    def test_process_command_and_process_command_to_result_block_window_mutations(self):
        class WindowProposingReasoner(BaseReasoner):
            def propose(self, request):
                return ReasoningProposal(
                    status=ProposalStatus.PROPOSED,
                    proposed_intents=[
                        Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}),
                    ],
                )

        native_spy = self._create_native_spy_resolver(allow_focus=True)
        with patch.dict(os.environ, {"ARC_TEST_LEGACY_MOCK_COMPAT": "1"}):
            tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5d23_")
            self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
            with open(os.path.join(tmp_dir, "notepad.exe"), "wb") as f:
                f.write(b"MZ")
            herm_res = AppResolver(
                trusted_roots=(tmp_dir, *get_default_trusted_executable_roots()),
                app_index={"notepad": os.path.join(tmp_dir, "notepad.exe")},
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            engine = ArcEngine(
                reasoner=WindowProposingReasoner(),
                window_resolver=native_spy,
            )
            engine.app_resolver = herm_res
            engine.planner.app_resolver = herm_res
            engine.state = ArcEngine.STATE_ACTIVE

            res_str = engine.process_command("focus Notepad")
            self.assertIn("not authorized", res_str.lower())

            res_obj = engine.process_command_to_result("focus Notepad")
            self.assertEqual(res_obj.status, ExecutionStatus.FAILED)
            self.assertFalse(res_obj.success)

            # Compound chains with window mutations cannot slip past ExecutionEngine default-deny
            chain_res = engine.process_command_to_result("focus Notepad then maximize Notepad")
            self.assertEqual(chain_res.status, ExecutionStatus.FAILED)
            self.assertFalse(chain_res.success)
            self.assertIn("not authorized", chain_res.message.lower())

            # Mixed open + window chain (offline mocked app launch, zero real launch, zero native mutations)
            with patch.object(engine.app_resolver, "resolve", return_value="C:\\Windows\\System32\\notepad.exe"), \
                 patch.object(engine.executor, "execute_app", return_value=(True, "Launched")) as mock_exec_app, \
                 patch.object(engine.execution_engine.observer, "observe_state", return_value={
                     "telemetry_available": True, "process_running": True, "process_checked": "notepad.exe", "timed_out": False,
                     "app_launch_outcome": {"process_telemetry_available": True, "new_pid": True, "new_pids": [9001]},
                 }):
                mixed_res = engine.process_command_to_result("open notepad then focus Notepad")
                # M8.1: whole-chain authorization rejects the chain before step 1 runs, so Notepad is
                # never launched (M8 launched it first and reported PARTIAL).
                self.assertEqual(mixed_res.status, ExecutionStatus.FAILED)
                self.assertFalse(mixed_res.success)
                self.assertEqual(mixed_res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                self.assertIn("not authorized", mixed_res.message.lower())
                self.assertIn("Nothing was run", mixed_res.message)
                self.assertNotIn("Already done", mixed_res.message)
                self.assertEqual(mock_exec_app.call_count, 0)

            # M6.3 integrates the 7 window goals at goal-validation level (still denied at ExecutionEngine),
            # while unintegrated goals remain rejected at _validate_intents_supported.
            for goal in [
                "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW",
                "RESTORE_WINDOW", "CLOSE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
            ]:
                ok, _ = engine._validate_intents_supported([Intent(goal=goal, entities={"target": "Notepad"})])
                self.assertTrue(ok)
            for goal in ["SAVE_FILE", "NEW_TAB", "COPY", "PASTE", "UNDO", "REDO"]:
                ok, goal_err = engine._validate_intents_supported([Intent(goal=goal, entities={"target": "Notepad"})])
                self.assertFalse(ok)
                self.assertIn("Unsupported action goal", goal_err)

        self._assert_zero_native_dispatches(native_spy._spy_user32)

    def test_if_reasoner_and_goal_allowlist_bypassed_execution_engine_still_blocks(self):
        """Defense-in-depth: even if valid Plans with window actions reach ExecutionEngine, all 7 are denied."""
        native_spy = self._create_native_spy_resolver(
            allow_focus=True,
            allow_minimize=True,
            allow_maximize=True,
            allow_restore=True,
            allow_close=True,
            allow_move=True,
            allow_resize=True,
        )
        engine = ArcEngine(window_resolver=native_spy)
        engine.state = ArcEngine.STATE_ACTIVE

        window_goals = [
            ("FOCUS_WINDOW", {"target": "Notepad"}),
            ("MINIMIZE_WINDOW", {"target": "Notepad"}),
            ("MAXIMIZE_WINDOW", {"target": "Notepad"}),
            ("RESTORE_WINDOW", {"target": "Notepad"}),
            ("CLOSE_WINDOW", {"target": "Notepad"}),
            ("MOVE_WINDOW", {"target": "Notepad", "x": 300, "y": 300}),
            ("RESIZE_WINDOW", {"target": "Notepad", "width": 900, "height": 700}),
        ]
        for goal, entities in window_goals:
            intent = Intent(goal=goal, entities=entities, raw_command=f"{goal} Notepad")
            actions = engine.action_registry.create_action(intent, window_resolver=native_spy)
            self.assertEqual(len(actions), 1)
            plan = Plan(intent=intent, actions=actions, is_valid=True)
            res = engine.execution_engine.execute_plan(plan)
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("not authorized by the engine policy", res.error)

        self._assert_zero_native_dispatches(native_spy._spy_user32)

    def test_cli_entry_point_delegates_strictly_to_arc_engine_process_command(self):
        """CLI arc.main() creates default ArcEngine (no compat bypass) and calls process_command."""
        created_engines = []

        class SpyArcEngine(ArcEngine):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                created_engines.append(self)

            def process_command(self, command: str) -> str:
                # Verify authorization barrier is strictly fail-closed on the engine instance
                for act in self._test_actions:
                    ok, _ = self.execution_engine.is_action_authorized(act)
                    if ok:
                        raise AssertionError(f"CLI engine authorized {act.name} by default!")
                return super().process_command(command)

        SpyArcEngine._test_actions = self._create_all_seven_actions(self.mock_resolver)

        with patch.dict(os.environ, {"ARC_TEST_LEGACY_MOCK_COMPAT": "1"}):
            with patch.object(arc, "ArcEngine", SpyArcEngine):
                with patch.object(sys, "argv", ["arc.py", "minimize", "Notepad"]):
                    arc.main()

        self.assertEqual(len(created_engines), 1)
        self.assertIsNone(created_engines[0].window_resolver)


# ==============================================================================
# Group F — Production vs Mock Separation & Zero Cross-Test Leakage
# ==============================================================================
class TestGroupF_TestIsolationAndNoLeakage(BaseGate5D23Fixture):
    """Verify legacy test adapter does not leak into non-legacy tests or production state."""

    def test_execution_engine_method_is_unpatched_production_method_in_m5d23(self):
        """In M5D.23 suite, ExecutionEngine.is_action_authorized must be original production function."""
        from tests.conftest import LEGACY_PRE_M5D21_TEST_FILES
        self.assertNotIn("test_unit_gate5d23_production_authorization_boundary.py", LEGACY_PRE_M5D21_TEST_FILES)
        self.assertNotIn("test_unit_gate5d22_authorization_policy_consistency.py", LEGACY_PRE_M5D21_TEST_FILES)
        self.assertNotIn("test_unit_gate5d21_engine_authorization.py", LEGACY_PRE_M5D21_TEST_FILES)
        self.assertEqual(ExecutionEngine.is_action_authorized.__name__, "is_action_authorized")
        self.assertEqual(ExecutionEngine.is_action_authorized.__qualname__, "ExecutionEngine.is_action_authorized")

    def test_mock_resolver_does_not_enable_engine_authorization_in_production_flow(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        for act in self._create_all_seven_actions(self.mock_resolver):
            auth_ok, _ = engine.is_action_authorized(act)
            self.assertFalse(auth_ok)


# ==============================================================================
# Group G — Whole-Chain Prevalidation Atomicity
# ==============================================================================
class TestGroupG_WholeChainPrevalidation(BaseGate5D23Fixture):
    """Whole-chain prevalidation prevents any execution or mutation if any action is unauthorized."""

    def test_whole_chain_halts_with_zero_partial_dispatch_under_env_compat_attempt(self):
        step1_ran = False

        class DummySafeAction(Action):
            def __init__(self):
                super().__init__(name="AppLaunch", parameters={"app_name": "calc"}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self):
                nonlocal step1_ran
                step1_ran = True
                return True, "ok", {}
            def observe(self): return True, "ok"
            def rollback(self): return False, ""
            def get_expected_state(self): return ExpectedState()

        native_spy = self._create_native_spy_resolver(allow_focus=True, allow_move=True)
        with patch.dict(os.environ, {"ARC_TEST_LEGACY_MOCK_COMPAT": "1"}):
            engine = ExecutionEngine(
                window_resolver=self.mock_resolver,
                action_registry=self.registry,
                allow_focus=True,
                allow_move=False,  # Step 3 unauthorized
            )
            plan = Plan(
                intent=Intent(goal="CHAIN"),
                actions=[
                    DummySafeAction(),
                    WindowFocusAction("Notepad", window_resolver=self.mock_resolver),
                    WindowMoveAction("Notepad", 400, 400, window_resolver=self.mock_resolver),
                ],
            )
            res = engine.execute_plan(plan)
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertFalse(step1_ran)
            self.assertEqual(self.mock_resolver.get_foreground_window().hwnd, 1002)
            w = self.mock_resolver.get_window_by_hwnd(1001)
            self.assertEqual((w.x, w.y), (100, 100))

            # Same check against native resolver with allow_move=True on resolver, False on engine
            engine_native = ExecutionEngine(
                window_resolver=native_spy,
                action_registry=self.registry,
                allow_focus=True,
            )
            plan_native = Plan(
                intent=Intent(goal="CHAIN_NATIVE"),
                actions=[
                    WindowFocusAction("Notepad", window_resolver=native_spy),
                    WindowMoveAction("Notepad", 400, 400, window_resolver=native_spy),
                ],
            )
            res_native = engine_native.execute_plan(plan_native)
            self.assertEqual(res_native.status, ExecutionStatus.FAILED)
            self._assert_zero_native_dispatches(native_spy._spy_user32)


# ==============================================================================
# Group H — Unknown & Malformed Metadata Fail-Closed
# ==============================================================================
class TestGroupH_UnknownMetadataFailClosed(BaseGate5D23Fixture):
    """Unknown, missing, or malformed action metadata and configs fail closed."""

    def test_unknown_window_action_and_empty_name_fail_closed(self):
        class UnknownWindowAction(Action):
            def __init__(self, action_name: str):
                super().__init__(name=action_name, parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return True, ""
            def rollback(self): return False, ""
            def get_expected_state(self): return ExpectedState()

        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_minimize=True,
            allow_maximize=True,
            allow_restore=True,
            allow_close=True,
            allow_move=True,
            allow_resize=True,
        )

        ok1, msg1 = engine.is_action_authorized(UnknownWindowAction("WindowTeleport"))
        self.assertFalse(ok1)
        self.assertIn("cannot be mapped", msg1)

        ok2, _ = engine.is_action_authorized(None)
        self.assertFalse(ok2)

        ok3, _ = engine.is_action_authorized(object())
        self.assertFalse(ok3)

    def test_malformed_engine_authorization_configs_fail_closed(self):
        bad_configs = [
            {"allow_focus": "true"},
            {"allow_move": 1},
            {"authorized_window_actions": "WindowFocus"},
            {"authorized_window_actions": ["UnknownCapability"]},
            {"authorized_window_actions": {"WindowFocus": "yes"}},
            {"authorized_window_actions": 123},
        ]
        for cfg in bad_configs:
            engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry, **cfg)
            act = WindowFocusAction("Notepad", window_resolver=self.mock_resolver)
            ok, msg = engine.is_action_authorized(act)
            self.assertFalse(ok, f"Config {cfg!r} must fail closed")
            self.assertIn("malformed", msg)


if __name__ == "__main__":
    unittest.main()
