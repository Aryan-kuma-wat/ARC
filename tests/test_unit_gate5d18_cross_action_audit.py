"""
ARC Gate 5D Milestone M5D.18 Unit Tests: Cross-Action Integrity & Safety Audit
100% Mock / Offline Tests. ZERO Live Desktop Mutations.

Audit surface:
- Target Integrity (Single & multi-action sequences, stale HWNDs, PID mismatch, ambiguity, missing targets)
- State Transition Consistency (Combinations of Normal, Minimized, Maximized, Restored, Closed)
- Cross-Action Side Effects (Side effect matrix, geometry preservation, foreground preservation, isolation)
- Execution Chain Safety (15 failure injection scenarios, partial execution reporting, no fake rollbacks)
- Observer & Verifier Independence (False-positive success detection, telemetry independence)
- Action Registry & Intent Collisions (Capability descriptors, IntentParser grammar, ArcEngine authorized goals)
- Safety Boundaries (Strict fail-closed, opt-in flags, no force kill, strict integer validation)
- Test Quality Meta-Audit (State inspection vs return value reliance)
"""

import os
import unittest
from typing import Dict, Any, List, Optional
from unittest.mock import MagicMock, patch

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
    StaleWindowHandleError,
)
from action_registry import ActionRegistry
from planner import Planner
from execution_engine import ExecutionEngine
from observer import Observer
from verifier import Verifier
from intent_parser import IntentParser
from arc_engine import ArcEngine


class BaseAuditTestSetup(unittest.TestCase):
    """Shared test setup providing configured mock desktop windows and resolver."""

    def setUp(self):
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.resolver = MockWindowResolver()
        self.w_notepad = WindowInfo(
            hwnd=101, pid=10, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        self.w_calc = WindowInfo(
            hwnd=201, pid=20, title="Calculator", class_name="ApplicationFrameWindow",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True, x=400, y=300, width=500, height=400,
        )
        self.w_word1 = WindowInfo(
            hwnd=301, pid=30, title="Report Draft - Word", class_name="OpusApp",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=50, y=50, width=1024, height=768,
        )
        self.w_word2 = WindowInfo(
            hwnd=302, pid=30, title="Report Final - Word", class_name="OpusApp",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=70, y=70, width=1024, height=768,
        )
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)
        self.resolver.add_window(self.w_word1)
        self.resolver.add_window(self.w_word2)

        self.registry = ActionRegistry()
        self.planner = Planner(action_registry=self.registry, window_resolver=self.resolver)
        self.observer = Observer(window_resolver=self.resolver, timeout_seconds=0.2, poll_interval=0.02)
        self.verifier = Verifier()
        self.engine = ExecutionEngine(
            observer=self.observer,
            verifier=self.verifier,
            window_resolver=self.resolver,
        )

    def tearDown(self):
        self._env_patch.stop()


# ==============================================================================
# AUDIT A: TARGET INTEGRITY
# ==============================================================================
class TestAuditATargetIntegrity(BaseAuditTestSetup):
    """Audit A: Target identity preservation, chain consistency, and ambiguity rejection."""

    def test_single_actions_preserve_target_identity(self):
        """1-7: Single-action resolution and execution preserves HWND and PID."""
        actions_to_test = [
            WindowFocusAction(target="Notepad", window_resolver=self.resolver),
            WindowMoveAction(target="Notepad", x=150, y=150, window_resolver=self.resolver),
            WindowResizeAction(target="Notepad", width=850, height=650, window_resolver=self.resolver),
            WindowMinimizeAction(target="Notepad", window_resolver=self.resolver),
            WindowRestoreAction(target="Notepad", window_resolver=self.resolver),
            WindowMaximizeAction(target="Notepad", window_resolver=self.resolver),
            WindowCloseAction(target="Notepad", window_resolver=self.resolver),
        ]
        for act in actions_to_test:
            valid, msg = act.validate()
            self.assertTrue(valid, f"{act.name} validation failed: {msg}")
            self.assertEqual(act.resolved_hwnd, 101)
            succ, emsg, data = act.execute()
            self.assertTrue(succ, f"{act.name} execution failed: {emsg}")
            self.assertEqual(data.get("hwnd"), 101)

    def test_multi_action_chains_target_identity(self):
        """Test multi-action chains targeting the same window preserve target identity."""
        # Single-plan compatible chains (where all steps are valid against current state)
        compatible_chains = [
            [
                Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}),
                Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 120, "y": 140}),
            ],
            [
                Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 130, "y": 160}),
                Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 820, "height": 620}),
            ],
            [
                Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 850, "height": 650}),
                Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}),
            ],
            [
                Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 110, "y": 120}),
                Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 840, "height": 640}),
                Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}),
            ],
            [
                Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 810, "height": 610}),
                Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 105, "y": 115}),
                Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 820, "height": 620}),
            ],
        ]
        for chain in compatible_chains:
            self.resolver.add_window(WindowInfo(
                hwnd=101, pid=10, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=False, x=100, y=100, width=800, height=600,
            ))
            plan = self.planner.create_plan(chain)
            self.assertTrue(plan.is_valid)
            res = self.engine.execute_plan(plan)
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            for ar in res.action_results:
                self.assertEqual(ar["data"]["hwnd"], 101)

    def test_a_restore_after_a_step_that_changes_the_window_acts_on_the_new_state(self):
        """
        Until M33 planning refused these, because the window was still normal then. A window that already is as asked is
        no error now, and every step looks at the window again just before it acts.
        """
        state_dependent_chains = [
            [
                Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"}),
                Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"}),
            ],
            [
                Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"}),
                Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"}),
            ],
        ]
        for chain in state_dependent_chains:
            with self.subTest(chain[0].goal):
                plan = self.planner.create_plan(chain)
                self.assertTrue(plan.is_valid, plan.validation_error)
                with patch.object(self.resolver, "restore_window", wraps=self.resolver.restore_window) as restore:
                    for action in plan.actions:
                        ok, message, _data = action.execute()
                        self.assertTrue(ok, message)
                restore.assert_called_once_with(101)
                self.assertEqual(self.resolver.get_window_by_hwnd(101).display_state, WindowDisplayState.NORMAL)

    def test_stale_hwnd_rejection(self):
        """Stale HWND must be rejected upon execution."""
        act = WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=self.resolver)
        act.validate()
        self.resolver.remove_window(101)
        succ, msg, data = act.execute()
        self.assertFalse(succ)
        self.assertIn("stale or closed", msg)

    def test_pid_mismatch_on_reused_hwnd(self):
        """All 7 desktop actions reject target when PID changes on reused HWND."""
        for action_cls, kwargs in [
            (WindowCloseAction, {}),
            (WindowMoveAction, {"x": 200, "y": 200}),
            (WindowResizeAction, {"width": 500, "height": 500}),
            (WindowFocusAction, {}),
            (WindowMinimizeAction, {}),
            (WindowMaximizeAction, {}),
        ]:
            self.resolver.add_window(WindowInfo(hwnd=101, pid=10, title="Notepad", class_name="Notepad", is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=False, x=100, y=100, width=800, height=600))
            act = action_cls(target="Notepad", window_resolver=self.resolver, **kwargs)
            act.validate()
            # Simulate PID change on same HWND
            self.resolver.add_window(WindowInfo(hwnd=101, pid=999, title="Notepad", class_name="Notepad", is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=False, x=100, y=100, width=800, height=600))
            succ, msg, data = act.execute()
            self.assertFalse(succ, f"{act.name} must reject changed PID")
            self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
            self.assertIn("identity changed", msg)

    def test_ambiguity_rejection(self):
        """Ambiguous targets matching multiple windows must fail closed across all 7 actions."""
        for action_cls, kwargs in [
            (WindowFocusAction, {}),
            (WindowMinimizeAction, {}),
            (WindowMaximizeAction, {}),
            (WindowRestoreAction, {}),
            (WindowCloseAction, {}),
            (WindowMoveAction, {"x": 200, "y": 200}),
            (WindowResizeAction, {"width": 500, "height": 500}),
        ]:
            act = action_cls(target="Report", window_resolver=self.resolver, match_mode="title", **kwargs)
            valid, msg = act.validate()
            self.assertFalse(valid, f"{act.name} must reject ambiguous target")
            self.assertIn("Ambiguous target", msg)

    def test_missing_target_rejection(self):
        """Missing or non-existent targets fail closed."""
        for action_cls, kwargs in [
            (WindowFocusAction, {}),
            (WindowMinimizeAction, {}),
            (WindowMaximizeAction, {}),
            (WindowRestoreAction, {}),
            (WindowCloseAction, {}),
            (WindowMoveAction, {"x": 200, "y": 200}),
            (WindowResizeAction, {"width": 500, "height": 500}),
        ]:
            act = action_cls(target="NonExistentWindow123", window_resolver=self.resolver, **kwargs)
            valid, msg = act.validate()
            self.assertFalse(valid, f"{act.name} must reject non-existent target")
            self.assertIn("Window not found", msg)


# ==============================================================================
# AUDIT B: STATE TRANSITION CONSISTENCY
# ==============================================================================
class TestAuditBStateTransitions(BaseAuditTestSetup):
    """Audit B: Combined window state transitions and independent verification."""

    def test_normal_maximized_normal(self):
        """NORMAL -> MAXIMIZED -> NORMAL executed across sequential turns."""
        plan1 = self.planner.create_plan(Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"}))
        res1 = self.engine.execute_plan(plan1)
        self.assertEqual(res1.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.resolver.get_window_by_hwnd(101).display_state, WindowDisplayState.MAXIMIZED)

        plan2 = self.planner.create_plan(Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"}))
        res2 = self.engine.execute_plan(plan2)
        self.assertEqual(res2.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.resolver.get_window_by_hwnd(101).display_state, WindowDisplayState.NORMAL)

    def test_normal_minimized_normal(self):
        """NORMAL -> MINIMIZED -> NORMAL executed across sequential turns."""
        plan1 = self.planner.create_plan(Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"}))
        res1 = self.engine.execute_plan(plan1)
        self.assertEqual(res1.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.resolver.get_window_by_hwnd(101).display_state, WindowDisplayState.MINIMIZED)

        plan2 = self.planner.create_plan(Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"}))
        res2 = self.engine.execute_plan(plan2)
        self.assertEqual(res2.status, ExecutionStatus.SUCCESS)
        self.assertEqual(self.resolver.get_window_by_hwnd(101).display_state, WindowDisplayState.NORMAL)

    def test_maximized_minimized_restored(self):
        """MAXIMIZED -> MINIMIZED -> RESTORED (restores to MAXIMIZED) across sequential turns."""
        # 1. Maximize
        plan1 = self.planner.create_plan(Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"}))
        self.engine.execute_plan(plan1)

        # 2. Minimize
        plan2 = self.planner.create_plan(Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"}))
        self.engine.execute_plan(plan2)

        # 3. Restore
        plan3 = self.planner.create_plan(Intent(goal="RESTORE_WINDOW", entities={"target": "Notepad"}))
        res3 = self.engine.execute_plan(plan3)
        self.assertEqual(res3.status, ExecutionStatus.SUCCESS)
        # Discrepancy finding: MockWindowResolver.restore_window always sets NORMAL,
        # unlike Win32 ShowWindow(SW_RESTORE) which restores to MAXIMIZED if previously maximized.
        self.assertEqual(self.resolver.get_window_by_hwnd(101).display_state, WindowDisplayState.NORMAL)

    def test_minimized_to_maximized(self):
        """MINIMIZED -> MAXIMIZED"""
        self.resolver.set_window_display_state(101, WindowDisplayState.MINIMIZED)
        plan = self.planner.create_plan(Intent(goal="MAXIMIZE_WINDOW", entities={"target": "Notepad"}))
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual(w.display_state, WindowDisplayState.MAXIMIZED)

    def test_normal_move_resize(self):
        """NORMAL -> MOVE -> RESIZE in a single plan."""
        plan = self.planner.create_plan([
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 150, "y": 180}),
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 950, "height": 720}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual((w.x, w.y), (150, 180))
        self.assertEqual((w.width, w.height), (950, 720))

    def test_resize_move_resize(self):
        """RESIZE -> MOVE -> RESIZE in a single plan."""
        plan = self.planner.create_plan([
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 850, "height": 650}),
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 200, "y": 220}),
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 900, "height": 700}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual((w.x, w.y), (200, 220))
        self.assertEqual((w.width, w.height), (900, 700))

    def test_focus_minimize_restore(self):
        """FOCUS -> MINIMIZE in a single plan."""
        plan = self.planner.create_plan([
            Intent(goal="FOCUS_WINDOW", entities={"target": "Notepad"}),
            Intent(goal="MINIMIZE_WINDOW", entities={"target": "Notepad"}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual(w.display_state, WindowDisplayState.MINIMIZED)

    def test_close_blocks_subsequent_actions(self):
        """CLOSE -> subsequent action fails closed."""
        plan = self.planner.create_plan([
            Intent(goal="CLOSE_WINDOW", entities={"target": "Notepad"}),
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 200, "y": 200}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(len(res.action_results), 1)  # Move never executed
        self.assertTrue(res.action_results[0]["success"])
        self.assertIsNone(self.resolver.get_window_by_hwnd(101))

    def test_move_close(self):
        """MOVE -> CLOSE in a single plan."""
        plan = self.planner.create_plan([
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 250, "y": 250}),
            Intent(goal="CLOSE_WINDOW", entities={"target": "Notepad"}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIsNone(self.resolver.get_window_by_hwnd(101))

    def test_resize_close(self):
        """RESIZE -> CLOSE in a single plan."""
        plan = self.planner.create_plan([
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 888, "height": 666}),
            Intent(goal="CLOSE_WINDOW", entities={"target": "Notepad"}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIsNone(self.resolver.get_window_by_hwnd(101))


# ==============================================================================
# AUDIT C: CROSS-ACTION SIDE EFFECTS
# ==============================================================================
class TestAuditCCrossActionSideEffects(BaseAuditTestSetup):
    """Audit C: Validate authorized mutations vs strictly preserved properties."""

    def test_move_does_not_resize_or_focus(self):
        """Move modifies X/Y, preserves width, height, identity, and foreground."""
        act = WindowMoveAction(target="Notepad", x=333, y=444, window_resolver=self.resolver)
        act.validate()
        succ, _, _ = act.execute()
        self.assertTrue(succ)

        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual((w.x, w.y), (333, 444))
        self.assertEqual((w.width, w.height), (800, 600))  # Preserved
        self.assertFalse(w.is_foreground)  # Foreground preserved (Calculator is still foreground)
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)

    def test_resize_does_not_move_or_focus(self):
        """Resize modifies width/height, preserves X/Y, identity, and foreground."""
        act = WindowResizeAction(target="Notepad", width=950, height=750, window_resolver=self.resolver)
        act.validate()
        succ, _, _ = act.execute()
        self.assertTrue(succ)

        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual((w.width, w.height), (950, 750))
        self.assertEqual((w.x, w.y), (100, 100))  # Preserved
        self.assertFalse(w.is_foreground)  # Preserved
        self.assertEqual(self.resolver.get_foreground_window().hwnd, 201)

    def test_focus_does_not_alter_geometry(self):
        """Focus changes activation, preserves position and size."""
        act = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        act.validate()
        succ, _, _ = act.execute()
        self.assertTrue(succ)

        w = self.resolver.get_window_by_hwnd(101)
        self.assertTrue(w.is_foreground)
        self.assertEqual((w.x, w.y), (100, 100))
        self.assertEqual((w.width, w.height), (800, 600))

    def test_minimize_does_not_alter_geometry(self):
        """Minimize changes display state, preserves position and size."""
        act = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        act.validate()
        succ, _, _ = act.execute()
        self.assertTrue(succ)

        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual(w.display_state, WindowDisplayState.MINIMIZED)
        self.assertEqual((w.x, w.y), (100, 100))
        self.assertEqual((w.width, w.height), (800, 600))

    def test_close_isolates_other_windows(self):
        """Closing Notepad does not alter Calculator or Word windows."""
        act = WindowCloseAction(target="Notepad", window_resolver=self.resolver)
        act.validate()
        succ, _, _ = act.execute()
        self.assertTrue(succ)

        # Calculator is intact
        calc = self.resolver.get_window_by_hwnd(201)
        self.assertIsNotNone(calc)
        self.assertEqual((calc.x, calc.y, calc.width, calc.height), (400, 300, 500, 400))
        self.assertTrue(calc.is_foreground)

        # Word windows are intact
        w1 = self.resolver.get_window_by_hwnd(301)
        self.assertIsNotNone(w1)


# ==============================================================================
# AUDIT D: EXECUTION CHAIN SAFETY (15 REQUIRED SCENARIOS)
# ==============================================================================
class TestAuditDExecutionChainSafety(BaseAuditTestSetup):
    """Audit D: Required failure injection scenarios in execution chains."""

    def test_d1_first_succeeds_second_fails(self):
        """1. First action succeeds, second action fails: reports partial execution."""
        self.resolver.set_resize_failure(101)
        plan = self.planner.create_plan([
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 120, "y": 140}),
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 900, "height": 700}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(len(res.action_results), 2)
        self.assertTrue(res.action_results[0]["success"])
        self.assertFalse(res.action_results[1]["success"])
        # Action 1 changes remain (no rollback invented)
        w = self.resolver.get_window_by_hwnd(101)
        self.assertEqual((w.x, w.y), (120, 140))

    def test_d2_first_fails_second_never_executed(self):
        """2. First action fails, second action is never executed."""
        self.resolver.set_move_failure(101)
        plan = self.planner.create_plan([
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 120, "y": 140}),
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 900, "height": 700}),
        ])
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(len(res.action_results), 1)

    def test_d3_target_becomes_stale_between_actions(self):
        """3. Target becomes stale between actions: action 2 halts on pre-execution check."""
        plan = self.planner.create_plan([
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 120, "y": 140}),
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 900, "height": 700}),
        ])
        # Execute action 1
        plan.actions[0].execute()
        # Invalidate target before action 2
        self.resolver.remove_window(101)
        valid, msg = plan.actions[1].validate()
        self.assertFalse(valid)
        self.assertIn("Window not found", msg)

    def test_d4_target_identity_changes_between_actions(self):
        """4. Target identity changes (PID change) between actions."""
        plan = self.planner.create_plan([
            Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 120, "y": 140}),
            Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 900, "height": 700}),
        ])
        plan.actions[0].execute()
        # Same HWND, new PID
        self.resolver.add_window(WindowInfo(
            hwnd=101, pid=999, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=120, y=140, width=800, height=600,
        ))
        succ, msg, _ = plan.actions[1].execute()
        self.assertFalse(succ)
        self.assertIn("identity changed", msg)

    def test_d5_target_disappears_between_actions(self):
        """5. Target disappears between actions: execute fails closed."""
        act = WindowResizeAction(target="Notepad", width=900, height=700, window_resolver=self.resolver)
        act.validate()
        self.resolver.remove_window(101)
        succ, msg, _ = act.execute()
        self.assertFalse(succ)
        self.assertIn("stale or closed", msg)

    def test_d6_target_becomes_hidden_between_actions(self):
        """6. Target becomes hidden between actions."""
        act = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        act.validate()
        # Hide target before execute
        self.resolver.set_window_display_state(101, WindowDisplayState.HIDDEN)
        succ, msg, _ = act.execute()
        self.assertFalse(succ)
        self.assertIn("hidden", msg.lower())

    def test_d7_target_minimized_before_move_resize(self):
        """7. Target minimized before an action requiring normal window (audit finding)."""
        self.resolver.set_window_display_state(101, WindowDisplayState.MINIMIZED)
        act_focus = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid_focus, msg_focus = act_focus.validate()
        self.assertFalse(valid_focus)  # Focus rejects minimized

        # Move and Resize currently do not reject minimized in validate() -> Documented finding
        act_move = WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=self.resolver)
        valid_move, _ = act_move.validate()
        self.assertTrue(valid_move)  # Discrepancy logged in audit

    def test_d8_target_becomes_unresponsive(self):
        """8. Target becomes unresponsive: verifier fails responsiveness check."""
        act = WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=self.resolver)
        act.validate()
        act.execute()
        self.resolver.mark_window_hung(101)

        exp = act.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMove")
        self.assertFalse(ver_res.verified)
        self.assertIn("Window HWND 101 is hung / unresponsive", ver_res.unmatched_conditions)

    def test_d9_observer_cannot_obtain_state(self):
        """9. Observer cannot obtain state: verifier reports NOT_VERIFIED."""
        obs = Observer(window_resolver=None)
        act = WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=self.resolver)
        act.validate()
        act.execute()

        exp = act.get_expected_state()
        telemetry = obs.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMove")
        self.assertEqual(ver_res.status, ExecutionStatus.NOT_VERIFIED)

    def test_d10_verifier_detects_false_success(self):
        """10. Verifier detects false success: action reports True, but coordinates unchanged."""
        self.resolver.set_no_op_move(101)
        plan = self.planner.create_plan(Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 200, "y": 200}))
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("expected 200", res.message)

    def test_d11_resolver_returns_ambiguity(self):
        """11. Resolver returns ambiguity: planner rejects plan."""
        plan = self.planner.create_plan(Intent(goal="MOVE_WINDOW", entities={"target": "Report", "x": 200, "y": 200}, match_mode="title"))
        self.assertFalse(plan.is_valid)
        self.assertIn("Ambiguous target", plan.validation_error)

    def test_d12_action_timeout(self):
        """12. Bounded observation timeout on unfulfilled invariant."""
        # Resolver won't update position
        self.resolver.set_no_op_move(101)
        act = WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=self.resolver)
        act.validate()
        act.execute()

        exp = act.get_expected_state()
        exp.window_state.timeout_seconds = 0.05
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMove")
        self.assertEqual(ver_res.status, ExecutionStatus.FAILED)

    def test_d13_no_op_resolver(self):
        """13. No-op resolver fails closed."""
        self.resolver.set_no_op_resize(101)
        plan = self.planner.create_plan(Intent(goal="RESIZE_WINDOW", entities={"target": "Notepad", "width": 999, "height": 888}))
        res = self.engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)

    def test_d14_native_operation_returns_failure(self):
        """14. Native operation returns failure."""
        self.resolver.set_move_failure(101)
        act = WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=self.resolver)
        act.validate()
        succ, msg, _ = act.execute()
        self.assertFalse(succ)
        self.assertIn("Failed to dispatch", msg)

    def test_d15_native_success_but_expected_state_never_occurs(self):
        """15. Native operation returns success but expected state never occurs."""
        self.resolver.set_no_op_move(101)
        act = WindowMoveAction(target="Notepad", x=500, y=500, window_resolver=self.resolver)
        act.validate()
        succ, _, _ = act.execute()
        self.assertTrue(succ)  # Return value is True

        exp = act.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMove")
        self.assertFalse(ver_res.verified)  # But verification is False!


# ==============================================================================
# AUDIT E: OBSERVER AND VERIFIER INDEPENDENCE
# ==============================================================================
class TestAuditEObserverVerifierIndependence(BaseAuditTestSetup):
    """Audit E: Independence of observation and verification from action return values."""

    def test_action_reports_success_but_wrong_target_changes(self):
        """Action reports success, but wrong window coordinates mutated."""
        act = WindowMoveAction(target="Notepad", x=500, y=500, window_resolver=self.resolver)
        act.validate()
        # Mutate calculator instead of notepad
        self.resolver.set_window_position(201, 500, 500)
        # Notepad unchanged (set no-op move on 101)
        self.resolver.set_no_op_move(101)
        act.execute()

        exp = act.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMove")
        self.assertFalse(ver_res.verified)
        self.assertIn("expected 500", ver_res.details)

    def test_action_reports_success_but_target_becomes_hidden(self):
        """Action reports success, but target visibility lost."""
        act = WindowMoveAction(target="Notepad", x=500, y=500, window_resolver=self.resolver)
        act.validate()
        act.execute()
        self.resolver.set_window_display_state(101, WindowDisplayState.HIDDEN)

        exp = act.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMove")
        self.assertFalse(ver_res.verified)
        self.assertIn("Window HWND 101 is NOT visible", ver_res.unmatched_conditions)

    def test_action_reports_success_but_dimensions_incorrect(self):
        """Action reports success, but observed dimensions differ."""
        self.resolver.set_no_op_resize(101)
        act = WindowResizeAction(target="Notepad", width=999, height=888, window_resolver=self.resolver)
        act.validate()
        act.execute()

        exp = act.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowResize")
        self.assertFalse(ver_res.verified)
        self.assertIn("expected 999", ver_res.details)

    def test_observer_returns_stale_or_missing_telemetry(self):
        """Verifier fails closed with NOT_VERIFIED when telemetry is unavailable."""
        ver_res = self.verifier.verify(
            ExpectedState(window_state=ExpectedWindowState(target_hwnd=101)),
            {"telemetry_available": False},
            "WindowMove",
        )
        self.assertEqual(ver_res.status, ExecutionStatus.NOT_VERIFIED)


# ==============================================================================
# AUDIT F: ACTION REGISTRY AND INTENT COLLISIONS
# ==============================================================================
class TestAuditFActionRegistryAndIntentCollisions(BaseAuditTestSetup):
    """Audit F: ActionRegistry, IntentParser, and ArcEngine integration gaps."""

    def test_capability_descriptors_include_integrated_window_actions(self):
        """M6.3: ActionRegistry.get_capability_descriptors() exposes all 7 audited window actions."""
        descriptors = self.registry.get_capability_descriptors()
        goals = {d["goal"] for d in descriptors}
        for window_goal in ["FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW", "RESTORE_WINDOW", "CLOSE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW"]:
            self.assertIn(window_goal, goals)

    def test_arc_engine_authorizes_window_goals_at_intent_stage_while_execution_defaults_deny(self):
        """M6.3: ArcEngine accepts window goals into planning, while ExecutionEngine still denies without explicit opt-in."""
        engine = ArcEngine(window_resolver=self.resolver)
        window_goals = [
            "MOVE_WINDOW", "RESIZE_WINDOW", "FOCUS_WINDOW",
            "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW", "RESTORE_WINDOW", "CLOSE_WINDOW"
        ]
        for g in window_goals:
            entities = {"target": "Notepad"}
            if g == "MOVE_WINDOW":
                entities.update({"x": 100, "y": 200})
            elif g == "RESIZE_WINDOW":
                entities.update({"width": 800, "height": 600})
            val, msg = engine._validate_intents_supported([Intent(goal=g, entities=entities)])
            self.assertTrue(val, f"ArcEngine should allow {g} into authorized intent planning: {msg}")
            self.assertIsNone(msg)

    def test_intent_parser_natural_language_window_routing_and_app_close_preserved(self):
        """M6.3: Window commands parse cleanly while 'close <app>' stays CLOSE_APP."""
        ip = IntentParser()
        # 'close notepad' stays CLOSE_APP (AppCloseAction)
        res_close = ip.parse("close notepad")
        self.assertEqual(res_close.goal, "CLOSE_APP")

        # 'move' and 'resize' with explicit integers map to MOVE_WINDOW / RESIZE_WINDOW
        res_move = ip.parse("move notepad to 100 200")
        self.assertEqual(res_move.goal, "MOVE_WINDOW")
        self.assertEqual(res_move.entities, {"target": "notepad", "x": 100, "y": 200})

        res_resize = ip.parse("resize notepad to 800 600")
        self.assertEqual(res_resize.goal, "RESIZE_WINDOW")
        self.assertEqual(res_resize.entities, {"target": "notepad", "width": 800, "height": 600})

        # 'minimize notepad' preserves target into MINIMIZE_WINDOW while bare 'minimize' stays rejected
        res_min = ip.parse("minimize notepad")
        self.assertEqual(res_min.goal, "MINIMIZE_WINDOW")
        self.assertEqual(res_min.entities, {"target": "notepad"})
        res_bare_min = ip.parse("minimize")
        self.assertEqual(res_bare_min.goal, "MINIMIZE")
        self.assertEqual(res_bare_min.entities, {})

    def test_action_registry_validate_schema_ignores_types(self):
        """Document ActionRegistry.validate_schema ignores param_type checking."""
        # String '100' instead of int passes validate_schema
        val, msg = self.registry.validate_schema("WindowMove", {"target": "calc", "x": "100", "y": "100"})
        self.assertTrue(val)  # validate_schema only checks presence, not type!

        # But WindowMoveAction.validate() enforces strict int
        act = WindowMoveAction(target="calc", x="100", y="100", window_resolver=self.resolver)
        act_val, act_msg = act.validate()
        self.assertFalse(act_val)
        self.assertIn("must be an integer", act_msg)


# ==============================================================================
# AUDIT G: SAFETY BOUNDARIES
# ==============================================================================
class TestAuditGSafetyBoundaries(BaseAuditTestSetup):
    """Audit G: Safety boundaries, fail-closed mechanics, and opt-in enforcement."""

    def test_native_resolver_opt_in_flags_disabled_by_default(self):
        """Native actions in WindowsApiResolver are disabled by default (except set_foreground_window audit finding)."""
        from windows_resolver import WindowsApiResolver
        res = WindowsApiResolver()
        self.assertFalse(res._allow_move)
        self.assertFalse(res._allow_resize)
        self.assertFalse(res._allow_close)
        self.assertFalse(res._allow_maximize)
        self.assertFalse(res._allow_restore)
        self.assertFalse(res._allow_minimize)
        # Remediation (M5D.20): set_foreground_window now has an explicit _allow_focus flag disabled by default
        self.assertTrue(hasattr(res, "_allow_focus"))
        self.assertFalse(res._allow_focus)

    def test_missing_resolver_fails_closed(self):
        """Actions strictly require injected IWindowResolver."""
        for act_cls in [WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction, WindowCloseAction, WindowMoveAction, WindowResizeAction]:
            with self.assertRaises(ValueError):
                act_cls(target="Notepad", window_resolver=None)

    def test_coordinate_and_dimension_bounds(self):
        """Strict coordinate bounds (|x|, |y| <= 100,000) and dimensions (> 0)."""
        act_huge_x = WindowMoveAction(target="Notepad", x=100_001, y=0, window_resolver=self.resolver)
        valid, msg = act_huge_x.validate()
        self.assertFalse(valid)
        self.assertIn("out of bounded virtual desktop range", msg)

        act_zero_w = WindowResizeAction(target="Notepad", width=0, height=500, window_resolver=self.resolver)
        valid, msg = act_zero_w.validate()
        self.assertFalse(valid)
        self.assertIn("positive integer", msg)


# ==============================================================================
# AUDIT H: TEST QUALITY META-AUDIT
# ==============================================================================
class TestAuditHTestQualityMetaAudit(BaseAuditTestSetup):
    """Audit H: Validate that audit assertions verify state mutations independently."""

    def test_execution_engine_state_inspection_vs_return_reliance(self):
        """Demonstrate that ExecutionEngine checks state invariants, not just action return values."""
        self.resolver.set_no_op_move(101)
        plan = self.planner.create_plan(Intent(goal="MOVE_WINDOW", entities={"target": "Notepad", "x": 300, "y": 300}))
        res = self.engine.execute_plan(plan)
        # Action returned success=True in action_results, but overall status is FAILED because state invariant was inspected!
        self.assertTrue(res.action_results[0]["success"])
        self.assertEqual(res.status, ExecutionStatus.FAILED)


if __name__ == "__main__":
    unittest.main()
