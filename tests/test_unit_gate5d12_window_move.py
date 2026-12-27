"""
ARC Gate 5D Milestone M5D.12 Unit Tests
Window Move Capability (Mock-First Implementation).

COVERS:
1. Successful Execution:
   - Valid target moves to requested coordinates.
   - Observer reports actual mock position.
   - Verifier confirms exact expected position.
   - Multi-monitor support: negative coordinates (left of / above primary monitor).
   - Zero and standard display coordinates.
2. Target Integrity:
   - Invalid HWND queries (negative, zero, empty, non-numeric).
   - Stale HWND / non-existent target.
   - Ambiguous target fails closed (no silent first match).
   - Target disappears between validation and execution.
   - Target identity changes (PID recycled) between validation and execution.
3. Coordinate Validation:
   - Missing X / Missing Y.
   - Invalid coordinate types (float, bool, str, list, None).
   - Extremely large out-of-bounds coordinates (|coord| > 100,000).
   - Malformed inputs.
4. False-Success Prevention:
   - Action reports success but mock position remains unchanged (no-op move).
   - Action reports success but position reaches wrong coordinates.
   - Observer reports stale coordinates.
   - Observation settlement timeout.
   - Resolver unavailable produces NOT_VERIFIED.
   - Application refuses movement (set_move_failure).
5. Pipeline Integration:
   - User Intent -> Plan -> Action -> Execution -> Observation -> Verification.
   - Intent synonym 'WINDOW_MOVE'.
   - ActionRegistry parameter schema validation.
   - Dependency injection enforcement (IWindowResolver required).
6. Native Safety Boundaries:
   - WindowsApiResolver allow_move=False default fails closed.
   - Zero live Win32 execution.
"""

import math
import sys
import unittest
from unittest.mock import MagicMock, patch
from dataclasses import replace
from typing import List, Optional

from models import (
    AmbiguousWindowError,
    ExecutionResult,
    ExecutionStatus,
    ExpectedState,
    ExpectedWindowState,
    FailureCategory,
    Intent,
    Plan,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import (
    IWindowResolver,
    MockWindowResolver,
    require_window_resolver,
)
from windows_resolver import WindowsApiResolver
from actions import WindowMoveAction, WindowResizeAction
from observer import Observer
from verifier import Verifier
from execution_engine import ExecutionEngine
from action_registry import ActionRegistry
from planner import Planner


class BaseMoveActionTestSetup(unittest.TestCase):
    """Shared test fixture providing standard mock windows with coordinates."""

    def setUp(self):
        self.resolver = MockWindowResolver()

        # Window 101: Normal Notepad at (100, 100)
        self.w_notepad = WindowInfo(
            hwnd=101,
            pid=1001,
            title="Untitled - Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=100,
            y=100,
        )
        # Window 201: Active Calculator at (400, 300)
        self.w_calc = WindowInfo(
            hwnd=201,
            pid=2001,
            title="Calculator",
            class_name="CalcFrame",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
            x=400,
            y=300,
        )
        # Window 301: Project Report at (50, 50)
        self.w_report1 = WindowInfo(
            hwnd=301,
            pid=3001,
            title="Project Report - Word",
            class_name="OpusApp",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=50,
            y=50,
        )
        # Window 302: Financial Report at (60, 60)
        self.w_report2 = WindowInfo(
            hwnd=302,
            pid=3002,
            title="Financial Report - Word",
            class_name="OpusApp",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=60,
            y=60,
        )

        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)
        self.resolver.add_window(self.w_report1)
        self.resolver.add_window(self.w_report2)


# =============================================================================
# 1. SUCCESSFUL EXECUTION TESTS
# =============================================================================

class TestWindowMoveSuccessfulExecution(BaseMoveActionTestSetup):
    """Verify clean execution, observation, and verification of window movement."""

    def test_successful_move_to_positive_coordinates(self):
        """Window moves to requested positive coordinates and is verified."""
        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=500, y=400, window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["x"], 500)
        self.assertEqual(data["y"], 400)

        # Observer independently inspects position
        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertEqual(telemetry["window"]["x"], 500)
        self.assertEqual(telemetry["window"]["y"], 400)

        # Verifier confirms exact expected coordinates
        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowMove")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIn("Window HWND 101 X position is 500", res.matched_conditions)
        self.assertIn("Window HWND 101 Y position is 400", res.matched_conditions)

    def test_successful_move_to_zero_coordinates(self):
        """Moving to (0, 0) (top-left primary monitor origin) succeeds."""
        action = WindowMoveAction(target="Calculator", x=0, y=0, window_resolver=self.resolver)
        self.assertTrue(action.validate()[0])
        succ, _, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["x"], 0)
        self.assertEqual(data["y"], 0)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertEqual(telemetry["window"]["x"], 0)
        self.assertEqual(telemetry["window"]["y"], 0)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowMove")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)

    def test_successful_move_to_negative_coordinates_multi_monitor(self):
        """Negative coordinates (monitors left of or above primary) are permitted and verified."""
        # Screen positioned left of primary: x=-1920, y=100
        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=-1920, y=100, window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid, f"Negative coordinates should be valid for multi-monitor: {val_msg}")

        succ, _, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["x"], -1920)
        self.assertEqual(data["y"], 100)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertEqual(telemetry["window"]["x"], -1920)
        self.assertEqual(telemetry["window"]["y"], 100)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowMove")
        self.assertTrue(res.verified)
        self.assertIn("Window HWND 101 X position is -1920", res.matched_conditions)

    def test_move_by_explicit_hwnd_string(self):
        """Targeting by explicit HWND string ('101') resolves and moves correctly."""
        action = WindowMoveAction(target="101", x=250, y=350, window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, _, _ = action.execute()
        self.assertTrue(succ)

        updated = self.resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(updated)
        self.assertEqual(updated.x, 250)
        self.assertEqual(updated.y, 350)


# =============================================================================
# 2. TARGET INTEGRITY TESTS
# =============================================================================

class TestWindowMoveTargetIntegrity(BaseMoveActionTestSetup):
    """Verify target validation, handle recycling, stale targets, and ambiguity."""

    def test_invalid_target_fails_closed(self):
        """Invalid target queries (empty, negative, non-existent) fail validation."""
        for inv in ("", "   ", "0", "-1", "999999"):
            action = WindowMoveAction(target=inv, x=100, y=100, window_resolver=self.resolver)
            valid, msg = action.validate()
            self.assertFalse(valid)
            succ, msg, data = action.execute()
            self.assertFalse(succ)
            self.assertIn(data["status"], ("INVALID_TARGET", "WINDOW_NOT_FOUND"))

    def test_ambiguous_target_fails_closed(self):
        """Ambiguous target title fails closed and reports candidate HWNDs."""
        action = WindowMoveAction(target="Report", match_mode="title", x=100, y=100, window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous target", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        self.assertEqual(sorted(data["candidates"]), [301, 302])

    def test_stale_hwnd_disappears_before_execution(self):
        """Target window closes or disappears between validate() and execute()."""
        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=300, y=300, window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        # Window closes before execute is dispatched
        self.resolver.remove_window(101)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "STALE_TARGET")
        self.assertIn("stale or closed", msg)

    def test_target_identity_change_detected_and_refused(self):
        """Target PID changes between validate() and execute() (handle recycling)."""
        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=300, y=300, window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.validated_pid, 1001)

        # HWND 101 is reused by another process (PID 9999)
        self.resolver._windows[101] = WindowInfo(
            hwnd=101,
            pid=9999,
            title="Untitled - Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=100,
            y=100,
        )

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "IDENTITY_CHANGED")
        self.assertIn("identity changed", msg)

    def test_target_disappears_after_dispatch(self):
        """Target window moves, but closes before observer inspects it."""
        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=500, y=500, window_resolver=self.resolver)
        action.validate()
        succ, _, _ = action.execute()
        self.assertTrue(succ)

        # Window destroyed immediately after move dispatch
        self.resolver.remove_window(101)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertFalse(telemetry["window"]["exists"])

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowMove")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)


# =============================================================================
# 3. COORDINATE VALIDATION TESTS
# =============================================================================

class TestWindowMoveCoordinateValidation(BaseMoveActionTestSetup):
    """Verify strict integer coordinate enforcement and boundary limits."""

    def test_missing_coordinates_fail_closed(self):
        """Missing x or y parameter fails validation."""
        # Missing x
        a1 = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=None, y=100, window_resolver=self.resolver)
        valid, msg = a1.validate()
        self.assertFalse(valid)
        self.assertIn("Missing required coordinate 'x'", msg)

        # Missing y
        a2 = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=100, y=None, window_resolver=self.resolver)
        valid, msg = a2.validate()
        self.assertFalse(valid)
        self.assertIn("Missing required coordinate 'y'", msg)

        # Both missing
        a3 = WindowMoveAction(target="Untitled - Notepad", match_mode="title", window_resolver=self.resolver)
        valid, msg = a3.validate()
        self.assertFalse(valid)

    def test_float_coordinates_rejected(self):
        """Float coordinates are not silently accepted or cast."""
        a1 = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=100.5, y=200, window_resolver=self.resolver)
        valid, msg = a1.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

        a2 = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=100, y=200.75, window_resolver=self.resolver)
        valid, msg = a2.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

    def test_bool_coordinates_rejected(self):
        """Boolean True/False are rejected despite being int subclasses in Python."""
        a1 = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=True, y=100, window_resolver=self.resolver)
        valid, msg = a1.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

        a2 = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=100, y=False, window_resolver=self.resolver)
        valid, msg = a2.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

    def test_string_coordinates_rejected(self):
        """String coordinates are not silently cast; must be explicit ints."""
        for inv_coord in ("100", "top-left", "center", "auto"):
            a = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=inv_coord, y=100, window_resolver=self.resolver)
            valid, msg = a.validate()
            self.assertFalse(valid)
            self.assertIn("must be an integer", msg)

    def test_extremely_large_coordinates_rejected(self):
        """Absurd/extreme coordinates outside bounded desktop range (|coord| > 100,000) fail."""
        for extreme in (100_001, 1_000_000, -100_001, -999_999):
            a_x = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=extreme, y=100, window_resolver=self.resolver)
            valid_x, msg_x = a_x.validate()
            self.assertFalse(valid_x)
            self.assertIn("out of bounded virtual desktop range", msg_x)

            a_y = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=100, y=extreme, window_resolver=self.resolver)
            valid_y, msg_y = a_y.validate()
            self.assertFalse(valid_y)
            self.assertIn("out of bounded virtual desktop range", msg_y)

    def test_expected_window_state_coordinate_validation(self):
        """ExpectedWindowState enforces pairing and integer constraints on expected_x and expected_y."""
        # Unpaired expected_x without expected_y raises ValueError
        with self.assertRaises(ValueError) as ctx:
            ExpectedWindowState(target_hwnd=101, expected_x=100, expected_y=None)
        self.assertIn("Both expected_x and expected_y must be specified together", str(ctx.exception))

        # Non-integer expected_x raises ValueError
        with self.assertRaises(ValueError) as ctx2:
            ExpectedWindowState(target_hwnd=101, expected_x=100.5, expected_y=200)
        self.assertIn("expected_x must be an integer", str(ctx2.exception))

        # Extreme expected_x raises ValueError
        with self.assertRaises(ValueError) as ctx3:
            ExpectedWindowState(target_hwnd=101, expected_x=200_000, expected_y=100)
        self.assertIn("within bounded virtual desktop coordinates", str(ctx3.exception))


# =============================================================================
# 4. FALSE-SUCCESS PREVENTION TESTS
# =============================================================================

class TestWindowMoveFalseSuccessPrevention(BaseMoveActionTestSetup):
    """Ensure verifier and observer detect unchanged or mismatched positions."""

    def test_no_op_move_detected_as_verification_failure(self):
        """Resolver reports move success, but window remains at old position."""
        # Window 101 initial position is (100, 100)
        self.resolver.set_no_op_move(101, enable=True)

        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=800, y=600, window_resolver=self.resolver)
        action.validate()
        succ, _, _ = action.execute()
        self.assertTrue(succ, "Dispatch reports True under simulated no-op")

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        exp.window_state.timeout_seconds = 0.05
        telemetry = obs.observe_state(exp)

        # Observer reads true mock coordinates (100, 100), not requested (800, 600)
        self.assertEqual(telemetry["window"]["x"], 100)
        self.assertEqual(telemetry["window"]["y"], 100)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowMove")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("Window HWND 101 X position is 100, expected 800", res.unmatched_conditions)
        self.assertIn("Window HWND 101 Y position is 100, expected 600", res.unmatched_conditions)

    def test_partial_wrong_position_detected(self):
        """Window moves to wrong coordinates; Verifier rejects outcome."""
        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=500, y=500, window_resolver=self.resolver)
        action.validate()
        action.execute()

        # Simulate external drift or incorrect placement
        self.resolver.set_window_position(101, x=500, y=499)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        exp.window_state.timeout_seconds = 0.05
        telemetry = obs.observe_state(exp)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowMove")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("Window HWND 101 X position is 500", res.matched_conditions)
        self.assertIn("Window HWND 101 Y position is 499, expected 500", res.unmatched_conditions)

    def test_a_maximized_or_minimized_window_must_be_restored_first(self):
        """Windows cannot move or resize it. The reason must say so, and an earlier step may still restore it."""
        for action, change in ((WindowMoveAction, dict(x=1, y=2)), (WindowResizeAction, dict(width=300, height=200))):
            for state in (WindowDisplayState.MAXIMIZED, WindowDisplayState.MINIMIZED):
                with self.subTest(action=action.__name__, state=state):
                    self.resolver.remove_window(101)
                    self.resolver.add_window(replace(self.w_notepad, display_state=state))
                    step = action(target="Untitled - Notepad", match_mode="title", window_resolver=self.resolver,
                                  **change)
                    self.assertTrue(step.validate()[0])
                    before = (self.w_notepad.x, self.w_notepad.y, self.w_notepad.width, self.w_notepad.height)
                    ok, message, data = step.execute()
                    self.assertFalse(ok)
                    self.assertEqual(data["status"], "WINDOW_NOT_RESTORED")
                    self.assertIn(f"The window is {state.value.lower()}. Restore it first", message)
                    now = self.resolver.get_window_by_hwnd(101)
                    self.assertEqual((now.x, now.y, now.width, now.height), before)
                    self.assertTrue(self.resolver.restore_window(101))
                    self.assertTrue(step.execute()[0])

    def test_move_refusal_by_resolver(self):
        """Resolver refuses movement (e.g. permission/OS refusal)."""
        self.resolver.set_move_failure(101, fail=True)

        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=300, y=300, window_resolver=self.resolver)
        action.validate()
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "ACTION_FAILED")
        self.assertIn("Failed to dispatch move request", msg)

    def test_not_verified_when_resolver_unavailable(self):
        """Observer without window_resolver produces NOT_VERIFIED status."""
        obs = Observer(window_resolver=None)
        ver = Verifier()

        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=300, y=300, window_resolver=self.resolver)
        action.validate()
        exp = action.get_expected_state()

        telemetry = obs.observe_state(exp)
        self.assertFalse(telemetry["telemetry_available"])

        res = ver.verify(exp, telemetry, "WindowMove")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.NOT_VERIFIED)


# =============================================================================
# 5. PIPELINE INTEGRATION TESTS
# =============================================================================

class TestWindowMovePipelineIntegration(BaseMoveActionTestSetup):
    """Verify End-to-End integration through Planner, ActionRegistry, and ExecutionEngine."""

    def test_planner_creates_validated_move_plan(self):
        """Planner creates and validates WindowMoveAction from structured Intent."""
        registry = ActionRegistry()
        actions = registry.create_action(
            Intent(goal="MOVE_WINDOW", entities={"target": "Untitled - Notepad", "x": 600, "y": 700}, match_mode="title"),
            window_resolver=self.resolver,
        )
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], WindowMoveAction)
        self.assertEqual(actions[0].parameters["x"], 600)
        self.assertEqual(actions[0].parameters["y"], 700)

        # Plan creation via Planner
        planner = Planner(window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="MOVE_WINDOW", entities={"target": "Untitled - Notepad", "x": 600, "y": 700}, match_mode="title"))
        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)

    def test_intent_synonym_window_move(self):
        """Intent goal 'WINDOW_MOVE' creates WindowMoveAction identically to 'MOVE_WINDOW'."""
        registry = ActionRegistry()
        actions = registry.create_action(
            Intent(goal="WINDOW_MOVE", entities={"target": "Calculator", "x": 150, "y": 250}),
            window_resolver=self.resolver,
        )
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], WindowMoveAction)

    def test_action_registry_schema_validation(self):
        """ActionRegistry validates schema parameters for WindowMove."""
        registry = ActionRegistry()
        spec = registry.get_spec("WindowMove")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.param_schema, {"target": str, "x": int, "y": int})

        # Missing required parameter fails schema validation
        valid, msg = registry.validate_schema("WindowMove", {"target": "Notepad"})
        self.assertFalse(valid)
        self.assertIn("Missing required parameter 'x'", msg)

    def test_dependency_injection_enforcement(self):
        """WindowMoveAction strictly requires IWindowResolver injection."""
        with self.assertRaises(ValueError) as ctx:
            WindowMoveAction(target="Notepad", x=100, y=100, window_resolver=None)
        self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))

    def test_execution_engine_end_to_end(self):
        """ExecutionEngine executes, observes, and verifies WindowMoveAction end-to-end."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            observer=Observer(window_resolver=self.resolver),
            verifier=Verifier(),
        )

        plan = Plan(intent=Intent(goal="MOVE_WINDOW", entities={"target": "Untitled - Notepad", "x": 350, "y": 450}))
        action = WindowMoveAction(target="Untitled - Notepad", match_mode="title", x=350, y=450, window_resolver=self.resolver)
        plan.actions = [action]

        exec_res = engine.execute_plan(plan)
        self.assertTrue(exec_res.success)
        self.assertEqual(exec_res.status, ExecutionStatus.SUCCESS)

        # Verify underlying mock window position was updated
        w = self.resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(w)
        self.assertEqual(w.x, 350)
        self.assertEqual(w.y, 450)


# =============================================================================
# 6. NATIVE SAFETY BOUNDARY TESTS
# =============================================================================

class TestWindowMoveNativeSafety(unittest.TestCase):
    """Verify that WindowsApiResolver defaults to disabled allow_move and fails closed."""

    def test_windows_api_resolver_default_allow_move_false(self):
        """WindowsApiResolver defaults allow_move to False."""
        resolver = WindowsApiResolver()
        self.assertFalse(resolver._allow_move)

    def test_windows_api_resolver_move_window_fails_closed(self):
        """WindowsApiResolver.move_window fails closed and returns False without authorization."""
        resolver = WindowsApiResolver()
        # Even with valid dummy handle and coordinates, fails closed
        res = resolver.move_window(1234, 100, 100)
        self.assertFalse(res)

    def test_windows_api_resolver_invalid_coordinates_fail_closed(self):
        """WindowsApiResolver rejects invalid handle and coordinate arguments."""
        resolver = WindowsApiResolver(allow_move=True)
        # Invalid handles
        self.assertFalse(resolver.move_window(0, 100, 100))
        self.assertFalse(resolver.move_window(-1, 100, 100))
        # Non-integer coordinates
        self.assertFalse(resolver.move_window(101, 100.5, 100)) # type: ignore
        self.assertFalse(resolver.move_window(101, 100, True))  # type: ignore
        self.assertFalse(resolver.move_window(101, "100", 100)) # type: ignore


if __name__ == "__main__":
    unittest.main()
