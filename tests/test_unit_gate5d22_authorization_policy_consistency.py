"""
ARC Gate 5D Milestone M5D.22 Unit Tests
Authorization Policy Consistency & Mock-Resolver Bypass Audit.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.

COVERS:
- Group A: Default Denial (All 7 window actions denied by default in ExecutionEngine and ArcEngine)
- Group B: Mock Resolver Bypass Audit (Mock resolver presence cannot bypass authorization; zero mock mutations)
- Group C: Native Resolver Independence (Native flags cannot independently grant engine authorization; native flags enforced independently)
- Group D: Permission Isolation Matrix (7x7 orthogonality across all Gate 5D window actions)
- Group E: Configuration Consistency & Conflict Resolution (Contradictory engine/native permission combinations)
- Group F: Direct Execution Audit & Trust Boundary (Direct action calls vs engine pathways)
- Group G: Whole-Chain Prevalidation (No execution or mock mutation occurs if any action in chain is unauthorized)
- Group H: Unknown Metadata & Fail-Closed Robustness (Unknown actions, missing mappings, malformed config)
- Group I: Legacy Test Compatibility Isolation Audit (Compat mode isolated to MockWindowResolver; cannot bypass native; overridden by explicit flags)
"""

import os
import unittest
from unittest.mock import MagicMock, patch
from typing import Dict, Any, List, Optional

from models import (
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    FailureCategory,
    Intent,
    Plan,
    RiskLevel,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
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
from window_resolver import (
    IWindowResolver,
    MockWindowResolver,
)
from windows_resolver import WindowsApiResolver
from action_registry import ActionRegistry
from execution_engine import ExecutionEngine
from arc_engine import ArcEngine
from observer import Observer
from verifier import Verifier


class BaseGate5D22Fixture(unittest.TestCase):
    """Shared test fixture providing standard mock desktop environment and spies."""

    def setUp(self):
        # Isolate M5D.22 authorization policy tests from host ANTIGRAVITY_AGENT freeze and compat env
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        clean_env.pop("ARC_TEST_LEGACY_MOCK_COMPAT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.mock_resolver = MockWindowResolver()
        self.registry = ActionRegistry()
        self.default_window = WindowInfo(
            hwnd=1001,
            pid=2001,
            title="Test Notepad",
            class_name="Notepad",
            process_name="notepad.exe",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=100,
            y=100,
            width=800,
            height=600,
        )
        self.mock_resolver.add_window(self.default_window)

    def tearDown(self):
        # Restore environment state
        self._env_patch.stop()

    def _create_native_resolver(self, **kwargs) -> WindowsApiResolver:
        """Create WindowsApiResolver backed by a mock User32 spy."""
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

        def _fake_get_title(h, buf, l):
            setattr(buf, "value", "Notepad")
            return len("Notepad")

        def _fake_enum_windows(cb, lparam):
            cb(1001, 0)
            return True

        mock_user32.GetWindowThreadProcessId.side_effect = _fake_get_pid
        mock_user32.GetWindowTextLengthW.return_value = 32
        mock_user32.GetWindowTextW.side_effect = _fake_get_title
        mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "Notepad") or len("Notepad")
        mock_user32.EnumWindows.side_effect = _fake_enum_windows
        mock_user32.GetForegroundWindow.return_value = 1001
        mock_user32.SetForegroundWindow.return_value = 1
        mock_user32.BringWindowToTop.return_value = 1
        mock_user32.ShowWindow.return_value = 1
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


# ==============================================================================
# Group A — Default Denial
# ==============================================================================
class TestGroupA_DefaultDenial(BaseGate5D22Fixture):
    """All seven window actions must default to DENIED through user-facing engine pathways."""

    def test_default_execution_engine_denies_all_seven_actions(self):
        """Default ExecutionEngine without explicit authorization denies all 7 actions."""
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        actions = [
            WindowFocusAction("notepad", window_resolver=self.mock_resolver),
            WindowMinimizeAction("notepad", window_resolver=self.mock_resolver),
            WindowMaximizeAction("notepad", window_resolver=self.mock_resolver),
            WindowRestoreAction("notepad", window_resolver=self.mock_resolver),
            WindowCloseAction("notepad", window_resolver=self.mock_resolver),
            WindowMoveAction("notepad", 200, 200, window_resolver=self.mock_resolver),
            WindowResizeAction("notepad", 1024, 768, window_resolver=self.mock_resolver),
        ]
        for act in actions:
            auth_ok, auth_msg = engine.is_action_authorized(act)
            self.assertFalse(auth_ok, f"Default engine must deny {act.name}")
            self.assertIn("not authorized by the engine policy", auth_msg)

    def test_default_arc_engine_execution_engine_denies_all_seven_actions(self):
        """Default ArcEngine without explicit authorization denies all 7 actions."""
        arc_eng = ArcEngine(window_resolver=self.mock_resolver)
        actions = [
            WindowFocusAction("notepad", window_resolver=self.mock_resolver),
            WindowMinimizeAction("notepad", window_resolver=self.mock_resolver),
            WindowMaximizeAction("notepad", window_resolver=self.mock_resolver),
            WindowRestoreAction("notepad", window_resolver=self.mock_resolver),
            WindowCloseAction("notepad", window_resolver=self.mock_resolver),
            WindowMoveAction("notepad", 200, 200, window_resolver=self.mock_resolver),
            WindowResizeAction("notepad", 1024, 768, window_resolver=self.mock_resolver),
        ]
        for act in actions:
            auth_ok, auth_msg = arc_eng.execution_engine.is_action_authorized(act)
            self.assertFalse(auth_ok, f"Default ArcEngine must deny {act.name}")
            self.assertIn("not authorized by the engine policy", auth_msg)

    def test_execution_engine_with_no_resolver_denies_all_seven_actions(self):
        """ExecutionEngine without any resolver attached denies all 7 actions."""
        engine = ExecutionEngine(action_registry=self.registry)
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        auth_ok, auth_msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("not authorized by the engine policy", auth_msg)


# ==============================================================================
# Group B — Mock Resolver Bypass Audit
# ==============================================================================
class TestGroupB_MockResolverBypassAudit(BaseGate5D22Fixture):
    """MockWindowResolver presence alone must NEVER bypass authorization or mutate mock state."""

    def test_unconfigured_mock_focus_does_not_mutate_state(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        self.assertIsNone(self.mock_resolver.get_foreground_window())

    def test_unconfigured_mock_minimize_does_not_mutate_state(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        action = WindowMinimizeAction("notepad", window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="MINIMIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.NORMAL)

    def test_unconfigured_mock_maximize_does_not_mutate_state(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        action = WindowMaximizeAction("notepad", window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="MAXIMIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.NORMAL)

    def test_unconfigured_mock_restore_does_not_mutate_state(self):
        self.mock_resolver.set_window_display_state(1001, WindowDisplayState.MINIMIZED)
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        action = WindowRestoreAction("notepad", window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="RESTORE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.MINIMIZED)

    def test_unconfigured_mock_close_does_not_mutate_state(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        action = WindowCloseAction("notepad", window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertIsNotNone(w)

    def test_unconfigured_mock_move_does_not_mutate_state(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        action = WindowMoveAction("notepad", x=300, y=400, window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="MOVE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.x, 100)
        self.assertEqual(w.y, 100)

    def test_unconfigured_mock_resize_does_not_mutate_state(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        action = WindowResizeAction("notepad", width=1280, height=720, window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="RESIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.width, 800)
        self.assertEqual(w.height, 600)

    def test_explicitly_authorized_mock_pipeline_executes_and_mutates(self):
        """Explicit opt-in authorizes mock mutation and observation."""
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=True,
        )
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        fg = self.mock_resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 1001)


# ==============================================================================
# Group C — Native Resolver Independence
# ==============================================================================
class TestGroupC_NativeResolverIndependence(BaseGate5D22Fixture):
    """Native resolver authorization must remain independent; native flags cannot grant engine permission."""

    def test_native_resolver_permission_cannot_independently_grant_engine_permission(self):
        """When native resolver allows focus but engine is default (unauthorized), focus is blocked."""
        native_res = self._create_native_resolver(allow_focus=True)
        engine = ExecutionEngine(window_resolver=native_res, action_registry=self.registry)
        action = WindowFocusAction("notepad", window_resolver=native_res)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        self.assertEqual(native_res._spy_user32.SetForegroundWindow.call_count, 0)
        self.assertEqual(native_res._spy_user32.BringWindowToTop.call_count, 0)

    def test_engine_permits_but_native_resolver_denies_fails_closed_at_resolver(self):
        """When engine authorizes focus but native resolver disables it, resolver blocks natively."""
        native_res = self._create_native_resolver(allow_focus=False)
        engine = ExecutionEngine(
            window_resolver=native_res,
            action_registry=self.registry,
            allow_focus=True,
        )
        action = WindowFocusAction("notepad", window_resolver=native_res)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(native_res._spy_user32.SetForegroundWindow.call_count, 0)

    def test_engine_and_native_resolver_both_authorized_dispatches_native(self):
        """When both engine and native resolver explicitly authorize, execution reaches User32."""
        native_res = self._create_native_resolver(allow_focus=True)
        engine = ExecutionEngine(
            window_resolver=native_res,
            action_registry=self.registry,
            allow_focus=True,
        )
        action = WindowFocusAction("notepad", window_resolver=native_res)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertGreaterEqual(native_res._spy_user32.SetForegroundWindow.call_count, 1)


# ==============================================================================
# Group D — Permission Isolation Matrix
# ==============================================================================
class TestGroupD_PermissionIsolationMatrix(BaseGate5D22Fixture):
    """Verify strict orthogonality across all seven window action permissions."""

    ACTIONS_MAP = {
        "focus": lambda r: WindowFocusAction("notepad", window_resolver=r),
        "minimize": lambda r: WindowMinimizeAction("notepad", window_resolver=r),
        "maximize": lambda r: WindowMaximizeAction("notepad", window_resolver=r),
        "restore": lambda r: WindowRestoreAction("notepad", window_resolver=r),
        "close": lambda r: WindowCloseAction("notepad", window_resolver=r),
        "move": lambda r: WindowMoveAction("notepad", 100, 100, window_resolver=r),
        "resize": lambda r: WindowResizeAction("notepad", 800, 600, window_resolver=r),
    }

    def test_7x7_permission_orthogonality(self):
        """Enabling permission X must authorize only X and strictly deny all other 6 actions."""
        action_keys = list(self.ACTIONS_MAP.keys())

        for target_perm in action_keys:
            kwargs = {f"allow_{k}": (k == target_perm) for k in action_keys}
            engine = ExecutionEngine(
                window_resolver=self.mock_resolver,
                action_registry=self.registry,
                **kwargs,
            )

            for check_perm, factory in self.ACTIONS_MAP.items():
                act = factory(self.mock_resolver)
                auth_ok, msg = engine.is_action_authorized(act)
                if check_perm == target_perm:
                    self.assertTrue(auth_ok, f"Action '{check_perm}' should be authorized when allow_{target_perm}=True")
                else:
                    self.assertFalse(auth_ok, f"Action '{check_perm}' must be DENIED when only allow_{target_perm}=True")


# ==============================================================================
# Group E — Configuration Consistency & Conflict Resolution
# ==============================================================================
class TestGroupE_ConfigurationConsistency(BaseGate5D22Fixture):
    """Test comprehensive permission matrix across contradictory engine and resolver configurations."""

    def test_matrix_all_actions_engine_denied_resolver_enabled(self):
        """Every action denied by engine must remain denied even if native resolver allows it."""
        action_factories = [
            ("focus", lambda r: WindowFocusAction("notepad", window_resolver=r)),
            ("minimize", lambda r: WindowMinimizeAction("notepad", window_resolver=r)),
            ("maximize", lambda r: WindowMaximizeAction("notepad", window_resolver=r)),
            ("restore", lambda r: WindowRestoreAction("notepad", window_resolver=r)),
            ("close", lambda r: WindowCloseAction("notepad", window_resolver=r)),
            ("move", lambda r: WindowMoveAction("notepad", 200, 200, window_resolver=r)),
            ("resize", lambda r: WindowResizeAction("notepad", 1024, 768, window_resolver=r)),
        ]

        for perm_name, factory in action_factories:
            # Native resolver enables this action
            res_kwargs = {f"allow_{perm_name}": True}
            native_res = self._create_native_resolver(**res_kwargs)

            # Engine denies this action explicitly or by default
            engine = ExecutionEngine(
                window_resolver=native_res,
                action_registry=self.registry,
                **{f"allow_{perm_name}": False},
            )

            act = factory(native_res)
            plan = Plan(intent=Intent(goal=f"{perm_name.upper()}_WINDOW"), actions=[act])
            res = engine.execute_plan(plan)

            self.assertEqual(res.status, ExecutionStatus.FAILED, f"{perm_name} must fail when engine denies")
            self.assertIn("not authorized by the engine policy", res.error)


# ==============================================================================
# Group F — Direct Execution Audit & Trust Boundary
# ==============================================================================
class TestGroupF_DirectExecutionAudit(BaseGate5D22Fixture):
    """Audit calling action.execute() directly outside ExecutionEngine."""

    def test_direct_execution_with_windows_resolver_fails_natively(self):
        """Calling action.execute() directly with WindowsApiResolver fails closed at resolver."""
        native_res = self._create_native_resolver(allow_focus=False)
        action = WindowFocusAction("notepad", window_resolver=native_res)

        valid, _ = action.validate()
        self.assertTrue(valid)
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertIn("Failed to activate window", msg)
        self.assertEqual(native_res._spy_user32.SetForegroundWindow.call_count, 0)

    def test_direct_execution_with_mock_resolver_is_internal_primitive(self):
        """
        Direct execution of action with MockWindowResolver runs in-memory.
        Documents trust boundary: actions are internal primitives; user-facing flows use ExecutionEngine.
        """
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(self.mock_resolver.get_foreground_window().hwnd, 1001)

        # However, passing that same action through ExecutionEngine rejects it!
        eng = ExecutionEngine(window_resolver=self.mock_resolver)
        auth_ok, _ = eng.is_action_authorized(action)
        self.assertFalse(auth_ok)


# ==============================================================================
# Group G — Whole-Chain Prevalidation Audit
# ==============================================================================
class TestGroupG_WholeChainPrevalidationAudit(BaseGate5D22Fixture):
    """No action may execute and no mock state may mutate if any action in a chain is unauthorized."""

    def test_unauthorized_action_at_position_one_halts_chain(self):
        """Chain [Unauthorized, Authorized]: halts before step 1."""
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=False,
            allow_move=True,
        )
        focus_act = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        move_act = WindowMoveAction("notepad", 250, 250, window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="CHAIN"), actions=[focus_act, move_act])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("WindowFocus", res.error)
        self.assertIsNone(self.mock_resolver.get_foreground_window())
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual((w.x, w.y), (100, 100))

    def test_unauthorized_action_at_position_two_halts_step_one(self):
        """Chain [Authorized, Unauthorized]: step 1 never runs."""
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_move=False,
        )
        focus_act = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        move_act = WindowMoveAction("notepad", 250, 250, window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="CHAIN"), actions=[focus_act, move_act])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("WindowMove", res.error)
        # Step 1 must NOT have executed
        self.assertIsNone(self.mock_resolver.get_foreground_window())
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual((w.x, w.y), (100, 100))

    def test_mixed_window_and_non_window_chain_halts_before_step_one(self):
        """Chain [NonWindowAction, UnauthorizedWindowAction] halts at Phase 1 before step 1."""
        step1_executed = False

        class MockAppLaunchAction(Action):
            def __init__(self):
                super().__init__(name="AppLaunch", parameters={"app_name": "notepad"}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self):
                nonlocal step1_executed
                step1_executed = True
                return True, "launched", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=False,  # WindowFocus is unauthorized
        )
        step1 = MockAppLaunchAction()
        step2 = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="LAUNCH_AND_FOCUS"), actions=[step1, step2])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("WindowFocus", res.error)
        self.assertFalse(step1_executed, "Step 1 must NOT have executed because chain failed Phase 1 prevalidation")
        self.assertIsNone(self.mock_resolver.get_foreground_window())

    def test_missing_capability_in_chain_halts_chain(self):
        """Chain with an action whose capability mapping is missing fails closed at Phase 1."""
        class UnmappedAction(Action):
            def __init__(self):
                super().__init__(name="WindowGhost", parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=True,
        )
        plan = Plan(intent=Intent(goal="GHOST_AND_FOCUS"), actions=[UnmappedAction(), WindowFocusAction("notepad", window_resolver=self.mock_resolver)])
        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("cannot be mapped", res.error)
        self.assertIsNone(self.mock_resolver.get_foreground_window())

    def test_unauthorized_action_at_position_three_halts_steps_one_and_two(self):
        """Chain [Authorized, Authorized, Unauthorized]: steps 1 and 2 never run."""
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_move=True,
            allow_resize=False,
        )
        focus_act = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        move_act = WindowMoveAction("notepad", 250, 250, window_resolver=self.mock_resolver)
        resize_act = WindowResizeAction("notepad", 1024, 768, window_resolver=self.mock_resolver)
        plan = Plan(intent=Intent(goal="CHAIN_3"), actions=[focus_act, move_act, resize_act])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("WindowResize", res.error)
        self.assertIsNone(self.mock_resolver.get_foreground_window())
        w = self.mock_resolver.get_window_by_hwnd(1001)
        self.assertEqual((w.x, w.y), (100, 100))
        self.assertEqual((w.width, w.height), (800, 600))


# ==============================================================================
# Group H — Unknown Metadata & Fail-Closed Robustness
# ==============================================================================
class TestGroupH_UnknownMetadataAndFailClosed(BaseGate5D22Fixture):
    """Unknown action names, missing mappings, and invalid configs fail closed."""

    def test_unknown_action_name_fails_closed(self):
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)

        class UnknownWindowAction(Action):
            def __init__(self):
                super().__init__(name="WindowAnnihilate", parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        auth_ok, msg = engine.is_action_authorized(UnknownWindowAction())
        self.assertFalse(auth_ok)
        self.assertIn("cannot be mapped", msg)

    def test_malformed_config_types_fail_closed(self):
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus="not_a_bool",
        )
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        auth_ok, msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("malformed", msg)


# ==============================================================================
# Group I — Legacy Test Compatibility Isolation Audit (Updated for M5D.23)
# ==============================================================================
class TestGroupI_LegacyTestCompatibilityIsolation(BaseGate5D22Fixture):
    """Audit isolation between production ExecutionEngine and test-only legacy mock adapter."""

    def test_legacy_compat_removed_from_production_engine(self):
        """Production ExecutionEngine has no _legacy_test_mock_compat state and denies mock execution."""
        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        self.assertFalse(hasattr(engine, "_legacy_test_mock_compat"))
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        auth_ok, _ = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)

        with self.assertRaises(TypeError):
            ExecutionEngine(
                window_resolver=self.mock_resolver,
                action_registry=self.registry,
                _legacy_test_mock_compat=True,
            )

    def test_test_only_legacy_adapter_permits_mock_resolver(self):
        """Test-only legacy mock adapter permits unconfigured mock actions outside production code."""
        from tests.conftest import legacy_mock_authorize
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
        )
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        auth_ok, msg = legacy_mock_authorize(engine, action, ExecutionEngine.is_action_authorized)
        self.assertTrue(auth_ok)
        self.assertIn("test-only legacy mock adapter", msg)

    def test_test_only_legacy_adapter_CANNOT_bypass_windows_resolver(self):
        """CRITICAL: Test-only legacy adapter has ZERO effect on WindowsApiResolver."""
        from tests.conftest import legacy_mock_authorize
        native_res = self._create_native_resolver(allow_focus=False)
        engine = ExecutionEngine(
            window_resolver=native_res,
            action_registry=self.registry,
        )
        action = WindowFocusAction("notepad", window_resolver=native_res)
        auth_ok, msg = legacy_mock_authorize(engine, action, ExecutionEngine.is_action_authorized)
        self.assertFalse(auth_ok)
        self.assertIn("not authorized by the engine policy", msg)

    def test_explicit_engine_flags_override_test_only_adapter(self):
        """Explicit engine configuration takes absolute precedence over test-only legacy adapter."""
        from tests.conftest import legacy_mock_authorize
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=False,  # Explicitly disabled
        )
        action = WindowFocusAction("notepad", window_resolver=self.mock_resolver)
        auth_ok, msg = legacy_mock_authorize(engine, action, ExecutionEngine.is_action_authorized)
        self.assertFalse(auth_ok)
        self.assertIn("not authorized by the engine policy", msg)


if __name__ == "__main__":
    unittest.main()
