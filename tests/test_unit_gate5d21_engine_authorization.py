"""
ARC Gate 5D Milestone M5D.21 Unit Tests
Engine-Level Window Action Authorization Barrier.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.

COVERS:
- Group A: Unauthorized Execution (Default Denial & Strict Enforcement)
- Group B: Authorized Execution & Success Verification
- Group C: Permission Isolation & Orthogonality Matrix (All 7 Actions)
- Group D: Malformed Configuration & Fail-Closed Robustness
- Group E: Whole-Chain Prevalidation Safety (All-or-Nothing Atomicity)
- Group F: Coexistence with Resolver Security Boundaries (WindowsApiResolver)
- Group G: ArcEngine Wiring & Lifecycle Tracing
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


class BaseGate5D21Fixture(unittest.TestCase):
    """Shared test fixture providing standard mock desktop environment."""

    def setUp(self):
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.resolver = MockWindowResolver()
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
        self.resolver.add_window(self.default_window)

    def tearDown(self):
        self._env_patch.stop()


class TestGroupA_UnauthorizedExecution(BaseGate5D21Fixture):
    """
    Group A: Unauthorized execution must be rejected before mutation dispatch.
    Zero calls must reach the resolver.
    """

    def test_focus_unauthorized_blocked(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=False,
        )
        action = WindowFocusAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        self.assertIsNone(self.resolver.get_foreground_window())

    def test_minimize_unauthorized_blocked(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_minimize=False,
        )
        action = WindowMinimizeAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="MINIMIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.NORMAL)

    def test_maximize_unauthorized_blocked(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_maximize=False,
        )
        action = WindowMaximizeAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="MAXIMIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.NORMAL)

    def test_restore_unauthorized_blocked(self):
        self.resolver.set_window_display_state(1001, WindowDisplayState.MINIMIZED)
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_restore=False,
        )
        action = WindowRestoreAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="RESTORE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.MINIMIZED)

    def test_close_unauthorized_blocked(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_close=False,
        )
        action = WindowCloseAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertIsNotNone(w)

    def test_move_unauthorized_blocked(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_move=False,
        )
        action = WindowMoveAction("notepad", x=300, y=400, window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="MOVE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.x, 100)
        self.assertEqual(w.y, 100)

    def test_resize_unauthorized_blocked(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_resize=False,
        )
        action = WindowResizeAction("notepad", width=1024, height=768, window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="RESIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized by the engine policy", res.error)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.width, 800)
        self.assertEqual(w.height, 600)

    def test_default_denial_when_unauthorized_resolver(self):
        """Engine with unmapped or custom resolver without authorization fails closed."""
        class UnmappedResolver(IWindowResolver):
            def find_windows_by_title(self, *a, **k): return []
            def find_windows_for_process(self, *a, **k): return []
            def get_window_by_hwnd(self, *a, **k): return None
            def enumerate_windows(self, *a, **k): return []
            def get_foreground_window(self, *a, **k): return None
            def is_window_responsive(self, *a, **k): return True
            def set_foreground_window(self, *a, **k): return True
            def set_window_display_state(self, *a, **k): return True

        unmapped = UnmappedResolver()
        engine = ExecutionEngine(window_resolver=unmapped, action_registry=self.registry)
        action = WindowFocusAction("notepad", window_resolver=unmapped)
        auth_ok, auth_msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("not authorized by the engine policy", auth_msg)

    def test_empty_collection_denies_all_actions(self):
        """Passing authorized_window_actions=set() denies all window actions even with mock resolver."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            authorized_window_actions=set(),
        )
        actions = [
            WindowFocusAction("notepad", window_resolver=self.resolver),
            WindowMinimizeAction("notepad", window_resolver=self.resolver),
            WindowMaximizeAction("notepad", window_resolver=self.resolver),
            WindowRestoreAction("notepad", window_resolver=self.resolver),
            WindowCloseAction("notepad", window_resolver=self.resolver),
            WindowMoveAction("notepad", 200, 200, window_resolver=self.resolver),
            WindowResizeAction("notepad", 900, 700, window_resolver=self.resolver),
        ]
        for a in actions:
            auth_ok, _ = engine.is_action_authorized(a)
            self.assertFalse(auth_ok, f"Action {a.name} should be denied under empty collection")


class TestGroupB_AuthorizedExecution(BaseGate5D21Fixture):
    """
    Group B: Explicitly authorized window actions proceed through the full pipeline.
    """

    def test_authorized_focus_succeeds(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=True,
        )
        action = WindowFocusAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        fg = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 1001)

    def test_authorized_minimize_succeeds(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_minimize=True,
        )
        action = WindowMinimizeAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="MINIMIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.MINIMIZED)

    def test_authorized_maximize_succeeds(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_maximize=True,
        )
        action = WindowMaximizeAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="MAXIMIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.MAXIMIZED)

    def test_authorized_restore_succeeds(self):
        self.resolver.set_window_display_state(1001, WindowDisplayState.MINIMIZED)
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_restore=True,
        )
        action = WindowRestoreAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="RESTORE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.display_state, WindowDisplayState.NORMAL)

    def test_authorized_close_succeeds(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_close=True,
        )
        action = WindowCloseAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertIsNone(w)

    def test_authorized_move_succeeds(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_move=True,
        )
        action = WindowMoveAction("notepad", x=350, y=450, window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="MOVE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.x, 350)
        self.assertEqual(w.y, 450)

    def test_authorized_resize_succeeds(self):
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_resize=True,
        )
        action = WindowResizeAction("notepad", width=1280, height=720, window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="RESIZE_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.width, 1280)
        self.assertEqual(w.height, 720)

    def test_authorized_via_collection_types(self):
        """Verify authorization via set, list, and dictionary."""
        # Set
        engine_set = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            authorized_window_actions={"focus", "move"},
        )
        self.assertTrue(engine_set.is_action_authorized(WindowFocusAction("n", window_resolver=self.resolver))[0])
        self.assertTrue(engine_set.is_action_authorized(WindowMoveAction("n", 10, 10, window_resolver=self.resolver))[0])
        self.assertFalse(engine_set.is_action_authorized(WindowResizeAction("n", 10, 10, window_resolver=self.resolver))[0])

        # List
        engine_list = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            authorized_window_actions=["WindowResize", "WindowClose"],
        )
        self.assertTrue(engine_list.is_action_authorized(WindowResizeAction("n", 10, 10, window_resolver=self.resolver))[0])
        self.assertTrue(engine_list.is_action_authorized(WindowCloseAction("n", window_resolver=self.resolver))[0])
        self.assertFalse(engine_list.is_action_authorized(WindowFocusAction("n", window_resolver=self.resolver))[0])

        # Dict
        engine_dict = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            authorized_window_actions={"focus": True, "minimize": False, "maximize": True},
        )
        self.assertTrue(engine_dict.is_action_authorized(WindowFocusAction("n", window_resolver=self.resolver))[0])
        self.assertFalse(engine_dict.is_action_authorized(WindowMinimizeAction("n", window_resolver=self.resolver))[0])
        self.assertTrue(engine_dict.is_action_authorized(WindowMaximizeAction("n", window_resolver=self.resolver))[0])


class TestGroupC_PermissionIsolationMatrix(BaseGate5D21Fixture):
    """
    Group C: Permission isolation matrix.
    Testing 7x7 orthogonality across all Gate 5D window actions.
    """

    ACTIONS_MAP = {
        "focus": lambda r: WindowFocusAction("notepad", window_resolver=r),
        "minimize": lambda r: WindowMinimizeAction("notepad", window_resolver=r),
        "maximize": lambda r: WindowMaximizeAction("notepad", window_resolver=r),
        "restore": lambda r: WindowRestoreAction("notepad", window_resolver=r),
        "close": lambda r: WindowCloseAction("notepad", window_resolver=r),
        "move": lambda r: WindowMoveAction("notepad", 100, 100, window_resolver=r),
        "resize": lambda r: WindowResizeAction("notepad", 800, 600, window_resolver=r),
    }

    def test_complete_7x7_orthogonality_matrix(self):
        """Enabling exactly 1 permission must authorize that action and deny all 6 others."""
        action_keys = list(self.ACTIONS_MAP.keys())

        for target_key in action_keys:
            kwargs = {f"allow_{k}": (k == target_key) for k in action_keys}
            engine = ExecutionEngine(
                window_resolver=self.resolver,
                action_registry=self.registry,
                **kwargs,
            )

            for check_key, factory in self.ACTIONS_MAP.items():
                action = factory(self.resolver)
                auth_ok, msg = engine.is_action_authorized(action)
                if check_key == target_key:
                    self.assertTrue(
                        auth_ok,
                        f"Expected action '{check_key}' to be authorized when allow_{target_key}=True",
                    )
                else:
                    self.assertFalse(
                        auth_ok,
                        f"Action '{check_key}' must NOT be authorized when only allow_{target_key}=True. Msg: {msg}",
                    )

    def test_multi_permission_subsets(self):
        """Enabling subsets [focus, move] authorizes only focus and move."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_move=True,
        )
        self.assertTrue(engine.is_action_authorized(self.ACTIONS_MAP["focus"](self.resolver))[0])
        self.assertTrue(engine.is_action_authorized(self.ACTIONS_MAP["move"](self.resolver))[0])

        denied = ["minimize", "maximize", "restore", "close", "resize"]
        for k in denied:
            auth_ok, _ = engine.is_action_authorized(self.ACTIONS_MAP[k](self.resolver))
            self.assertFalse(auth_ok, f"Action '{k}' should be denied")


class TestGroupD_MalformedConfigAndRobustness(BaseGate5D21Fixture):
    """
    Group D: Malformed configuration, invalid types, and unknown capabilities fail closed.
    """

    def test_non_boolean_kwarg_fails_closed(self):
        """Non-boolean flag values fail closed with explicit config error."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus="yes",  # invalid
        )
        action = WindowFocusAction("notepad", window_resolver=self.resolver)
        auth_ok, msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("malformed", msg.lower())

    def test_string_authorized_window_actions_fails_closed(self):
        """Passing a raw string instead of a collection fails closed."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            authorized_window_actions="focus",  # string type is rejected
        )
        action = WindowFocusAction("notepad", window_resolver=self.resolver)
        auth_ok, msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("malformed", msg.lower())

    def test_unknown_action_in_collection_fails_closed(self):
        """Unknown action in authorized collection invalidates configuration and fails closed."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            authorized_window_actions={"focus", "delete_system32"},
        )
        action = WindowFocusAction("notepad", window_resolver=self.resolver)
        auth_ok, msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("unknown window action capability", msg.lower())

    def test_malformed_dict_value_fails_closed(self):
        """Dictionary with non-boolean value fails closed."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            authorized_window_actions={"focus": "true"},
        )
        action = WindowFocusAction("notepad", window_resolver=self.resolver)
        auth_ok, msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("must be bool", msg.lower())

    def test_unknown_window_action_object_fails_closed(self):
        """An action claiming to be a window action but unmapped fails closed."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=True,
        )

        class WindowFakeAction(Action):
            def __init__(self):
                super().__init__(name="WindowFake", parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return {"status": "ok"}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        action = WindowFakeAction()
        auth_ok, msg = engine.is_action_authorized(action)
        self.assertFalse(auth_ok)
        self.assertIn("cannot be mapped", msg.lower())

    def test_null_or_nameless_action_fails_closed(self):
        engine = ExecutionEngine(window_resolver=self.resolver, action_registry=self.registry)
        auth_ok, msg = engine.is_action_authorized(None)
        self.assertFalse(auth_ok)

        class BrokenAction:
            pass

        auth_ok2, msg2 = engine.is_action_authorized(BrokenAction())
        self.assertFalse(auth_ok2)

    def test_non_window_action_passes_barrier(self):
        """Non-window actions are not subject to the window mutation barrier."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=False,
        )

        class AppLaunchActionMock(Action):
            def __init__(self):
                super().__init__(name="AppLaunch", parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return {"status": "ok"}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        action = AppLaunchActionMock()
        auth_ok, msg = engine.is_action_authorized(action)
        self.assertTrue(auth_ok)
        self.assertIn("not a window or close mutation", msg)


class TestGroupE_WholeChainPrevalidation(BaseGate5D21Fixture):
    """
    Group E: Whole-chain prevalidation halts before step 1 if any step in the plan is unauthorized.
    Zero mutations must occur.
    """

    def test_chain_halt_before_step_one(self):
        """Plan with [Focus (authorized), Move (unauthorized)] must NOT execute Focus."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_move=False,
        )
        focus_act = WindowFocusAction("notepad", window_resolver=self.resolver)
        move_act = WindowMoveAction("notepad", 250, 250, window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="FOCUS_AND_MOVE"), actions=[focus_act, move_act])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("WindowMove", res.error)

        # Confirm step 1 (focus) was NEVER executed
        self.assertIsNone(self.resolver.get_foreground_window())
        # Confirm step 2 (move) was NEVER executed
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.x, 100)
        self.assertEqual(w.y, 100)

    def test_chain_halt_when_unauthorized_is_first(self):
        """Plan with [Move (unauthorized), Focus (authorized)] halts at step 1."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_move=False,
        )
        focus_act = WindowFocusAction("notepad", window_resolver=self.resolver)
        move_act = WindowMoveAction("notepad", 250, 250, window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="MOVE_AND_FOCUS"), actions=[move_act, focus_act])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("WindowMove", res.error)
        self.assertIsNone(self.resolver.get_foreground_window())

    def test_fully_authorized_chain_executes_all_steps(self):
        """Plan where all actions are authorized executes and verifies all steps."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_move=True,
        )
        focus_act = WindowFocusAction("notepad", window_resolver=self.resolver)
        move_act = WindowMoveAction("notepad", 300, 300, window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="FOCUS_AND_MOVE"), actions=[focus_act, move_act])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        fg = self.resolver.get_foreground_window()
        self.assertIsNotNone(fg)
        self.assertEqual(fg.hwnd, 1001)
        w = self.resolver.get_window_by_hwnd(1001)
        self.assertEqual(w.x, 300)
        self.assertEqual(w.y, 300)


class TestGroupF_WindowsApiResolverCoexistence(unittest.TestCase):
    """
    Group F: Coexistence with WindowsApiResolver's native authorization flags.
    Verifying that engine barrier sits strictly in front of native dispatch.
    """

    def setUp(self):
        self.mock_user32 = MagicMock()
        self.mock_user32.IsWindow.return_value = 1
        self.mock_user32.IsWindowVisible.return_value = 1
        self.mock_user32.IsIconic.return_value = 0
        self.mock_user32.IsZoomed.return_value = 0
        self.mock_user32.IsHungAppWindow.return_value = 0
        self.mock_user32.GetWindowThreadProcessId.side_effect = lambda h, p: setattr(p, "value", 2001) or 1
        self.mock_user32.GetWindowTextLengthW.return_value = 32
        self.mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", "Test Notepad") or len("Test Notepad")
        self.mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "Notepad") or len("Notepad")

    def _create_native_resolver(self, **kwargs) -> WindowsApiResolver:
        resolver = WindowsApiResolver(**kwargs)
        resolver.user32 = self.mock_user32
        return resolver

    def test_engine_blocks_before_resolver_native_call(self):
        """When engine authorization denies an action, resolver native User32 is never called."""
        resolver = self._create_native_resolver(allow_focus=True)  # Resolver allows
        engine = ExecutionEngine(
            window_resolver=resolver,
            allow_focus=False,  # Engine strictly blocks
        )
        action = WindowFocusAction("notepad", window_resolver=resolver)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        # SetForegroundWindow or BringWindowToTop must NOT be called
        self.assertEqual(self.mock_user32.SetForegroundWindow.call_count, 0)
        self.assertEqual(self.mock_user32.BringWindowToTop.call_count, 0)

    def test_native_resolver_flags_cannot_grant_engine_permission(self):
        """
        Native resolver permissions cannot independently grant engine permission.
        When engine is initialized without allow_resize=True, resize is denied.
        When engine is explicitly authorized with allow_resize=True, only resize is authorized.
        """
        resolver = self._create_native_resolver(allow_resize=True)
        unauth_engine = ExecutionEngine(window_resolver=resolver)
        resize_act = WindowResizeAction("notepad", 800, 600, window_resolver=resolver)
        auth_ok, msg = unauth_engine.is_action_authorized(resize_act)
        self.assertFalse(auth_ok, "Native resolver permission must NOT grant engine authorization")

        auth_engine = ExecutionEngine(window_resolver=resolver, allow_resize=True)
        auth_ok2, _ = auth_engine.is_action_authorized(resize_act)
        self.assertTrue(auth_ok2)

        # Focus, Move, Close, Minimize, Maximize, Restore denied by engine
        denied_acts = [
            WindowFocusAction("notepad", window_resolver=resolver),
            WindowMoveAction("notepad", 100, 100, window_resolver=resolver),
            WindowCloseAction("notepad", window_resolver=resolver),
            WindowMinimizeAction("notepad", window_resolver=resolver),
            WindowMaximizeAction("notepad", window_resolver=resolver),
            WindowRestoreAction("notepad", window_resolver=resolver),
        ]
        for a in denied_acts:
            auth_ok, msg = auth_engine.is_action_authorized(a)
            self.assertFalse(auth_ok, f"Action {a.name} should be denied under engine policy")


class TestGroupG_ArcEngineIntegrationAndTracing(BaseGate5D21Fixture):
    """
    Group G: ArcEngine integration, parameter pass-through, and lifecycle trace recording.
    """

    def test_arc_engine_parameter_wiring(self):
        """ArcEngine accepts and passes authorization parameters to execution_engine."""
        engine = ArcEngine(
            window_resolver=self.resolver,
            allow_focus=True,
            allow_resize=False,
        )
        self.assertTrue(engine.execution_engine._permissions["focus"])
        self.assertFalse(engine.execution_engine._permissions["resize"])

    def test_arc_engine_authorized_window_actions_wiring(self):
        """ArcEngine accepts authorized_window_actions collection."""
        engine = ArcEngine(
            window_resolver=self.resolver,
            authorized_window_actions={"move", "close"},
        )
        self.assertTrue(engine.execution_engine._permissions["move"])
        self.assertTrue(engine.execution_engine._permissions["close"])
        self.assertFalse(engine.execution_engine._permissions["focus"])

    def test_lifecycle_trace_records_authorization_failure(self):
        """Execution trace properly captures FAILED status and EXECUTION_FAILED failure category."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            action_registry=self.registry,
            allow_focus=False,
        )
        action = WindowFocusAction("notepad", window_resolver=self.resolver)
        plan = Plan(intent=Intent(goal="FOCUS_WINDOW"), actions=[action])

        res = engine.execute_plan(plan)
        trace = engine.trace_logger.get_last_trace()
        self.assertIsNotNone(trace)
        self.assertEqual(trace.status, ExecutionStatus.FAILED)
        self.assertEqual(trace.failure_category, FailureCategory.EXECUTION_FAILED)


if __name__ == "__main__":
    unittest.main()
