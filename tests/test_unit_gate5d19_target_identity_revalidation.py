"""
ARC Gate 5D Milestone M5D.19 Unit Tests: Uniform HWND/PID Target Identity Revalidation
Remediates HIGH-severity finding from M5D.18.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.

Audit and Remediation Surface:
- Test Group A: PID changes between validation and execution for all 4 remediated actions.
- Test Group B: HWND reuse with identical title and different PID.
- Test Group C: Target disappearance between validation and execution.
- Test Group D: Stale or invalid HWND and resolver failure.
- Test Group E: Correct identity (stable HWND, PID, title) executes and verifies.
- Dispatch-Count Verification: Proves ZERO mutation dispatches on all rejected identity scenarios.
- Regression Coverage: Confirms WindowCloseAction, WindowMoveAction, WindowResizeAction remain protected.
"""

import os
import unittest
from typing import Dict, Any, List, Optional, Set
from unittest.mock import patch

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
from observer import Observer
from verifier import Verifier


class CountingMockWindowResolver(MockWindowResolver):
    """
    Instrumented mock window resolver that counts every mutation dispatch attempt.
    Enforces Section 6: dispatch-count verification for rejected identity scenarios.
    """

    def __init__(self):
        super().__init__()
        self.focus_dispatch_count = 0
        self.minimize_dispatch_count = 0
        self.maximize_dispatch_count = 0
        self.restore_dispatch_count = 0
        self.close_dispatch_count = 0
        self.move_dispatch_count = 0
        self.resize_dispatch_count = 0

    def set_foreground_window(self, hwnd: int) -> bool:
        self.focus_dispatch_count += 1
        return super().set_foreground_window(hwnd)

    def minimize_window(self, hwnd: int) -> bool:
        self.minimize_dispatch_count += 1
        return super().minimize_window(hwnd)

    def maximize_window(self, hwnd: int) -> bool:
        self.maximize_dispatch_count += 1
        return super().maximize_window(hwnd)

    def restore_window(self, hwnd: int) -> bool:
        self.restore_dispatch_count += 1
        return super().restore_window(hwnd)

    def close_window(self, hwnd: int) -> bool:
        self.close_dispatch_count += 1
        return super().close_window(hwnd)

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        self.move_dispatch_count += 1
        return super().move_window(hwnd, x, y)

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        self.resize_dispatch_count += 1
        return super().resize_window(hwnd, width, height)

    def total_dispatches(self) -> int:
        return (
            self.focus_dispatch_count
            + self.minimize_dispatch_count
            + self.maximize_dispatch_count
            + self.restore_dispatch_count
            + self.close_dispatch_count
            + self.move_dispatch_count
            + self.resize_dispatch_count
        )


class BaseM5D19TestSetup(unittest.TestCase):
    """Shared test setup with counting mock resolver and test windows."""

    def setUp(self):
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        self._env_patch = patch.dict(os.environ, clean_env, clear=True)
        self._env_patch.start()
        self.resolver = CountingMockWindowResolver()
        self.w_notepad = WindowInfo(
            hwnd=101, pid=1001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        self.w_calc = WindowInfo(
            hwnd=201, pid=2001, title="Calculator", class_name="ApplicationFrameWindow",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True, x=400, y=300, width=500, height=400,
        )
        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)

        self.observer = Observer(window_resolver=self.resolver, timeout_seconds=0.1, poll_interval=0.01)
        self.verifier = Verifier()

    def tearDown(self):
        self._env_patch.stop()


# ==============================================================================
# TEST GROUP A: PID CHANGES BETWEEN VALIDATION AND EXECUTION
# ==============================================================================
class TestGroupAPIDChangesBetweenValidationAndExecution(BaseM5D19TestSetup):
    """Test Group A: For each of the 4 affected actions, PID changes after validation are rejected."""

    def test_focus_rejects_pid_change(self):
        """WindowFocusAction rejects dispatch when PID changes between validate() and execute()."""
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)
        self.assertEqual(action.validated_pid, 1001)

        # Mutate target identity on same HWND
        recycled = WindowInfo(
            hwnd=101, pid=2002, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        self.resolver.add_window(recycled)

        succ, exec_msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.assertIn("identity changed", exec_msg)
        self.assertIn("PID 2002 != validated 1001", exec_msg)
        # Dispatch count must remain zero
        self.assertEqual(self.resolver.focus_dispatch_count, 0)
        self.assertEqual(self.resolver.total_dispatches(), 0)

    def test_minimize_rejects_pid_change(self):
        """WindowMinimizeAction rejects dispatch when PID changes between validate() and execute()."""
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)
        self.assertEqual(action.validated_pid, 1001)

        recycled = WindowInfo(
            hwnd=101, pid=2002, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        self.resolver.add_window(recycled)

        succ, exec_msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.assertIn("identity changed", exec_msg)
        self.assertIn("PID 2002 != validated 1001", exec_msg)
        self.assertEqual(self.resolver.minimize_dispatch_count, 0)

    def test_maximize_rejects_pid_change(self):
        """WindowMaximizeAction rejects dispatch when PID changes between validate() and execute()."""
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)
        self.assertEqual(action.validated_pid, 1001)

        recycled = WindowInfo(
            hwnd=101, pid=2002, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        self.resolver.add_window(recycled)

        succ, exec_msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.assertIn("identity changed", exec_msg)
        self.assertIn("PID 2002 != validated 1001", exec_msg)
        self.assertEqual(self.resolver.maximize_dispatch_count, 0)

    def test_restore_rejects_pid_change(self):
        """WindowRestoreAction rejects dispatch when PID changes between validate() and execute()."""
        # Start Notepad as minimized so it passes restore preconditions
        minimized = WindowInfo(
            hwnd=101, pid=1001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.MINIMIZED,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        self.resolver.add_window(minimized)

        action = WindowRestoreAction(target="Notepad", window_resolver=self.resolver)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)
        self.assertEqual(action.validated_pid, 1001)

        # Recycled HWND with different PID
        recycled = WindowInfo(
            hwnd=101, pid=2002, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.MINIMIZED,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        self.resolver.add_window(recycled)

        succ, exec_msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.assertIn("identity changed", exec_msg)
        self.assertIn("PID 2002 != validated 1001", exec_msg)
        self.assertEqual(self.resolver.restore_dispatch_count, 0)


# ==============================================================================
# TEST GROUP B: HWND REUSE WITH SAME TITLE
# ==============================================================================
class TestGroupBHWNDReuseWithSameTitle(BaseM5D19TestSetup):
    """Test Group B: Same title is insufficient to establish identity when PID differs."""

    def test_all_four_actions_reject_same_title_different_pid(self):
        """Simulate original process exiting and a new process taking HWND 101 with exact same title."""
        actions_configs = [
            (WindowFocusAction, WindowDisplayState.NORMAL),
            (WindowMinimizeAction, WindowDisplayState.NORMAL),
            (WindowMaximizeAction, WindowDisplayState.NORMAL),
            (WindowRestoreAction, WindowDisplayState.MINIMIZED),
        ]
        for action_cls, initial_state in actions_configs:
            # 1. Reset resolver state to original window
            self.resolver.clear()
            self.resolver.add_window(WindowInfo(
                hwnd=101, pid=1001, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=initial_state,
                is_foreground=False, x=100, y=100, width=800, height=600,
            ))
            act = action_cls(target="Untitled - Notepad", window_resolver=self.resolver, match_mode="title")
            valid, msg = act.validate()
            self.assertTrue(valid, f"{act.name} validate failed: {msg}")

            # 2. Simulate process exit (target disappears)
            self.resolver.remove_window(101)

            # 3. New process receives HWND 101 with identical title
            self.resolver.add_window(WindowInfo(
                hwnd=101, pid=2002, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=initial_state,
                is_foreground=False, x=100, y=100, width=800, height=600,
            ))

            # 4. Execute
            succ, exec_msg, data = act.execute()
            self.assertFalse(succ, f"{act.name} must reject execution on new PID despite identical title")
            self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
            self.assertIn("identity changed", exec_msg)

        # Zero mutation dispatches across all 4 actions
        self.assertEqual(self.resolver.total_dispatches(), 0)


# ==============================================================================
# TEST GROUP C: TARGET DISAPPEARANCE
# ==============================================================================
class TestGroupCTargetDisappearance(BaseM5D19TestSetup):
    """Test Group C: Disappearance of target between validate and execute fails closed."""

    def test_all_four_actions_fail_closed_on_target_disappearance(self):
        actions_configs = [
            (WindowFocusAction, WindowDisplayState.NORMAL),
            (WindowMinimizeAction, WindowDisplayState.NORMAL),
            (WindowMaximizeAction, WindowDisplayState.NORMAL),
            (WindowRestoreAction, WindowDisplayState.MINIMIZED),
        ]
        for action_cls, initial_state in actions_configs:
            self.resolver.clear()
            self.resolver.add_window(WindowInfo(
                hwnd=101, pid=1001, title="Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=initial_state,
                is_foreground=False, x=100, y=100, width=800, height=600,
            ))
            act = action_cls(target="Notepad", window_resolver=self.resolver)
            valid, _ = act.validate()
            self.assertTrue(valid)

            # Target disappears before execution
            self.resolver.remove_window(101)

            succ, msg, data = act.execute()
            self.assertFalse(succ)
            self.assertIn(data.get("status"), ["STALE_TARGET", "WINDOW_NOT_FOUND"])
            self.assertTrue("stale" in msg or "not found" in msg.lower())

        self.assertEqual(self.resolver.total_dispatches(), 0)


# ==============================================================================
# TEST GROUP D: STALE OR INVALID HWND & RESOLVER FAILURE
# ==============================================================================
class TestGroupDStaleOrInvalidHWND(BaseM5D19TestSetup):
    """Test Group D: Edge cases around stale, invalid, or missing target criteria."""

    def test_invalid_target_strings_rejected(self):
        """Empty, whitespace, or invalid target specifications fail validation."""
        for action_cls in [WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction]:
            for invalid_target in ["", "   ", None]:
                act = action_cls(target=invalid_target, window_resolver=self.resolver)
                valid, msg = act.validate()
                self.assertFalse(valid)
                self.assertIn("cannot be empty", msg)

    def test_nonexistent_hwnd_rejected(self):
        """Direct numeric HWND lookup for non-existent window fails validation."""
        for action_cls in [WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction]:
            act = action_cls(target="99999", window_resolver=self.resolver)
            valid, msg = act.validate()
            self.assertFalse(valid)
            self.assertIn("Window not found", msg)

    def test_resolver_injection_strictly_enforced(self):
        """Actions strictly reject None window_resolver during initialization."""
        for action_cls in [WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction]:
            with self.assertRaises(ValueError) as ctx:
                action_cls(target="Notepad", window_resolver=None)
            self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))


# ==============================================================================
# TEST GROUP E: CORRECT IDENTITY EXECUTES & VERIFIES
# ==============================================================================
class TestGroupECorrectIdentityExecutesAndVerifies(BaseM5D19TestSetup):
    """Test Group E: Legitimate execution with stable identity succeeds and verifies."""

    def test_focus_legitimate_execution(self):
        action = WindowFocusAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data.get("hwnd"), 101)
        self.assertEqual(self.resolver.focus_dispatch_count, 1)

        exp = action.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowFocus")
        self.assertTrue(ver_res.verified)
        self.assertEqual(ver_res.status, ExecutionStatus.SUCCESS)

    def test_minimize_legitimate_execution(self):
        action = WindowMinimizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data.get("hwnd"), 101)
        self.assertEqual(self.resolver.minimize_dispatch_count, 1)

        exp = action.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMinimize")
        self.assertTrue(ver_res.verified)
        self.assertEqual(ver_res.status, ExecutionStatus.SUCCESS)

    def test_maximize_legitimate_execution(self):
        action = WindowMaximizeAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data.get("hwnd"), 101)
        self.assertEqual(self.resolver.maximize_dispatch_count, 1)

        exp = action.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowMaximize")
        self.assertTrue(ver_res.verified)
        self.assertEqual(ver_res.status, ExecutionStatus.SUCCESS)

    def test_restore_legitimate_execution(self):
        # Set Notepad as minimized initially
        self.resolver.set_window_display_state(101, WindowDisplayState.MINIMIZED)

        action = WindowRestoreAction(target="Notepad", window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data.get("hwnd"), 101)
        self.assertEqual(self.resolver.restore_dispatch_count, 1)

        exp = action.get_expected_state()
        telemetry = self.observer.observe_state(exp)
        ver_res = self.verifier.verify(exp, telemetry, "WindowRestore")
        self.assertTrue(ver_res.verified)
        self.assertEqual(ver_res.status, ExecutionStatus.SUCCESS)


# ==============================================================================
# TEST GROUP F: REGRESSION COVERAGE FOR CLOSE, MOVE, RESIZE
# ==============================================================================
class TestGroupFRegressionCoverage(BaseM5D19TestSetup):
    """Test Group F: Confirm previously protected actions (Close, Move, Resize) remain intact."""

    def test_close_move_resize_preserve_pid_identity_contract(self):
        recycled = WindowInfo(
            hwnd=101, pid=9999, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        for act_cls, kwargs in [
            (WindowCloseAction, {}),
            (WindowMoveAction, {"x": 200, "y": 200}),
            (WindowResizeAction, {"width": 900, "height": 700}),
        ]:
            # Reset window
            self.resolver.add_window(self.w_notepad)
            act = act_cls(target="Notepad", window_resolver=self.resolver, **kwargs)
            act.validate()
            self.assertEqual(act.validated_pid, 1001)

            # Mutate target
            self.resolver.add_window(recycled)
            succ, msg, data = act.execute()
            self.assertFalse(succ)
            self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
            self.assertIn("identity changed", msg)

        # Zero dispatches across close, move, resize
        self.assertEqual(self.resolver.close_dispatch_count, 0)
        self.assertEqual(self.resolver.move_dispatch_count, 0)
        self.assertEqual(self.resolver.resize_dispatch_count, 0)


# ==============================================================================
# TEST GROUP G: DISPATCH-COUNT VERIFICATION AUDIT
# ==============================================================================
class TestGroupGDispatchCountAudit(BaseM5D19TestSetup):
    """Test Group G: Comprehensive audit asserting EXACTLY 0 mutation dispatches on rejected operations."""

    def test_zero_dispatches_across_all_seven_actions_on_recycled_hwnd(self):
        """Validate across all 7 desktop actions that PID change produces exactly 0 mutation calls."""
        recycled = WindowInfo(
            hwnd=101, pid=9999, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.MINIMIZED,
            is_foreground=False, x=100, y=100, width=800, height=600,
        )
        actions = [
            WindowFocusAction(target="Notepad", window_resolver=self.resolver),
            WindowMinimizeAction(target="Notepad", window_resolver=self.resolver),
            WindowMaximizeAction(target="Notepad", window_resolver=self.resolver),
            WindowRestoreAction(target="Notepad", window_resolver=self.resolver),
            WindowCloseAction(target="Notepad", window_resolver=self.resolver),
            WindowMoveAction(target="Notepad", x=300, y=300, window_resolver=self.resolver),
            WindowResizeAction(target="Notepad", width=950, height=750, window_resolver=self.resolver),
        ]
        for act in actions:
            # Set window state compatible with action validation
            initial_ds = WindowDisplayState.MINIMIZED if isinstance(act, WindowRestoreAction) else WindowDisplayState.NORMAL
            self.resolver.add_window(WindowInfo(
                hwnd=101, pid=1001, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=initial_ds,
                is_foreground=False, x=100, y=100, width=800, height=600,
            ))
            act.validate()
            self.resolver.add_window(recycled)
            succ, _, data = act.execute()
            self.assertFalse(succ)
            self.assertEqual(data.get("status"), "IDENTITY_CHANGED")

        # Invariant: ZERO dispatches across the entire test suite run for rejected actions
        self.assertEqual(self.resolver.focus_dispatch_count, 0)
        self.assertEqual(self.resolver.minimize_dispatch_count, 0)
        self.assertEqual(self.resolver.maximize_dispatch_count, 0)
        self.assertEqual(self.resolver.restore_dispatch_count, 0)
        self.assertEqual(self.resolver.close_dispatch_count, 0)
        self.assertEqual(self.resolver.move_dispatch_count, 0)
        self.assertEqual(self.resolver.resize_dispatch_count, 0)
        self.assertEqual(self.resolver.total_dispatches(), 0)


if __name__ == "__main__":
    unittest.main()
