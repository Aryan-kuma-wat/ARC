"""
ARC Gate 5D Milestone M5D.13 Unit Tests
Window Resize Capability (Mock-First Implementation).

COVERS:
1. Successful Execution:
   - Valid target resizes to requested dimensions.
   - Observer reports actual mock dimensions.
   - Verifier confirms exact expected width and height.
   - Standard, small, and boundary valid dimensions.
   - Targeting by explicit HWND string.
2. Target Integrity:
   - Invalid target queries (negative, zero, empty, non-numeric).
   - Stale HWND / non-existent target.
   - Ambiguous target fails closed (no silent first match).
   - Target disappears between validation and execution.
   - Target identity changes (PID recycled) between validation and execution.
   - Target disappears after dispatch.
3. Dimension Validation:
   - Missing width / Missing height / Both missing.
   - Zero width / Zero height.
   - Negative width / Negative height.
   - Float width / Float height rejected (no silent truncation/casting).
   - Boolean width / Boolean height rejected.
   - String width / String height rejected.
   - Extremely large out-of-bounds dimensions (> 50,000).
   - Valid boundary values (e.g. 1x1, 50,000x50,000).
   - ExpectedWindowState dimension constraints and pairing enforcement.
4. False-Success Prevention:
   - Action reports success but mock dimensions remain unchanged (no-op resize).
   - Action reports success but only width is changed (wrong height).
   - Action reports success but only height is changed (wrong width).
   - Both width and height wrong.
   - Observer reports stale dimensions.
   - Observation settlement timeout.
   - Resolver unavailable produces NOT_VERIFIED.
   - Application refuses resize (set_resize_failure).
5. Pipeline Integration:
   - User Intent -> Plan -> Action -> Execution -> Observation -> Verification.
   - Intent synonym 'WINDOW_RESIZE'.
   - ActionRegistry parameter schema validation.
   - Dependency injection enforcement (IWindowResolver required).
   - ExecutionEngine execution end-to-end.
6. Native Safety Boundaries:
   - WindowsApiResolver allow_resize=False default fails closed.
   - Zero live Win32 execution.
"""

import sys
import unittest
from unittest.mock import MagicMock, patch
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
from actions import WindowResizeAction
from observer import Observer
from verifier import Verifier
from execution_engine import ExecutionEngine
from action_registry import ActionRegistry
from planner import Planner


class BaseResizeActionTestSetup(unittest.TestCase):
    """Shared test fixture providing standard mock windows with dimensions."""

    def setUp(self):
        self.resolver = MockWindowResolver()

        # Window 101: Normal Notepad at (100, 100) with dimensions 800x600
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
            width=800,
            height=600,
        )
        # Window 201: Active Calculator at (400, 300) with dimensions 320x480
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
            width=320,
            height=480,
        )
        # Window 301: Project Report at (50, 50) with dimensions 1024x768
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
            width=1024,
            height=768,
        )
        # Window 302: Financial Report at (60, 60) with dimensions 1024x768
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
            width=1024,
            height=768,
        )

        self.resolver.add_window(self.w_notepad)
        self.resolver.add_window(self.w_calc)
        self.resolver.add_window(self.w_report1)
        self.resolver.add_window(self.w_report2)


# =============================================================================
# 1. SUCCESSFUL EXECUTION TESTS
# =============================================================================

class TestWindowResizeSuccessfulExecution(BaseResizeActionTestSetup):
    """Verify clean execution, observation, and verification of window resizing."""

    def test_successful_resize_to_valid_dimensions(self):
        """Window resizes to requested valid dimensions and is verified."""
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1280, height=720, window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, msg, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["width"], 1280)
        self.assertEqual(data["height"], 720)

        # Observer independently inspects dimensions
        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertEqual(telemetry["window"]["width"], 1280)
        self.assertEqual(telemetry["window"]["height"], 720)

        # Verifier confirms exact expected dimensions
        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)
        self.assertIn("Window HWND 101 width is 1280", res.matched_conditions)
        self.assertIn("Window HWND 101 height is 720", res.matched_conditions)

    def test_successful_resize_to_boundary_minimum(self):
        """Window resizes to smallest valid positive dimension (1x1)."""
        action = WindowResizeAction(target="Calculator", width=1, height=1, window_resolver=self.resolver)
        self.assertTrue(action.validate()[0])
        succ, _, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["width"], 1)
        self.assertEqual(data["height"], 1)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertEqual(telemetry["window"]["width"], 1)
        self.assertEqual(telemetry["window"]["height"], 1)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertTrue(res.verified)
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)

    def test_successful_resize_to_boundary_maximum(self):
        """Window resizes to maximum supported dimension (50,000 x 50,000)."""
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=50_000, height=50_000, window_resolver=self.resolver)
        self.assertTrue(action.validate()[0])
        succ, _, data = action.execute()
        self.assertTrue(succ)
        self.assertEqual(data["width"], 50_000)
        self.assertEqual(data["height"], 50_000)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertEqual(telemetry["window"]["width"], 50_000)
        self.assertEqual(telemetry["window"]["height"], 50_000)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertTrue(res.verified)

    def test_resize_by_explicit_hwnd_string(self):
        """Targeting by explicit HWND string ('101') resolves and resizes correctly."""
        action = WindowResizeAction(target="101", width=900, height=500, window_resolver=self.resolver)
        valid, _ = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.resolved_hwnd, 101)

        succ, _, _ = action.execute()
        self.assertTrue(succ)

        updated = self.resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(updated)
        self.assertEqual(updated.width, 900)
        self.assertEqual(updated.height, 500)


# =============================================================================
# 2. TARGET INTEGRITY TESTS
# =============================================================================

class TestWindowResizeTargetIntegrity(BaseResizeActionTestSetup):
    """Verify target validation, handle recycling, stale targets, and ambiguity."""

    def test_invalid_target_fails_closed(self):
        """Invalid target queries (empty, negative, non-existent) fail validation."""
        for inv in ("", "   ", "0", "-1", "999999"):
            action = WindowResizeAction(target=inv, width=800, height=600, window_resolver=self.resolver)
            valid, msg = action.validate()
            self.assertFalse(valid)
            succ, msg, data = action.execute()
            self.assertFalse(succ)
            self.assertIn(data["status"], ("INVALID_TARGET", "WINDOW_NOT_FOUND"))

    def test_ambiguous_target_fails_closed(self):
        """Ambiguous target title fails closed and reports candidate HWNDs."""
        action = WindowResizeAction(target="Report", match_mode="title", width=800, height=600, window_resolver=self.resolver)
        valid, val_msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Ambiguous target", val_msg)

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "AMBIGUOUS_TARGET")
        self.assertEqual(sorted(data["candidates"]), [301, 302])

    def test_stale_hwnd_disappears_before_execution(self):
        """Target window closes or disappears between validate() and execute()."""
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1024, height=768, window_resolver=self.resolver)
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
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1024, height=768, window_resolver=self.resolver)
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
            width=800,
            height=600,
        )

        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "IDENTITY_CHANGED")
        self.assertIn("identity changed", msg)

    def test_target_disappears_after_dispatch(self):
        """Target window resizes, but closes before observer inspects it."""
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1024, height=768, window_resolver=self.resolver)
        action.validate()
        succ, _, _ = action.execute()
        self.assertTrue(succ)

        # Window destroyed immediately after resize dispatch
        self.resolver.remove_window(101)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        telemetry = obs.observe_state(exp)
        self.assertFalse(telemetry["window"]["exists"])

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)


# =============================================================================
# 3. DIMENSION VALIDATION TESTS
# =============================================================================

class TestWindowResizeDimensionValidation(BaseResizeActionTestSetup):
    """Verify strict dimension validation rules (types, bounds, positivity)."""

    def test_missing_dimensions_fail_closed(self):
        """Missing width, height, or both fails validation."""
        # Missing width
        a1 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=None, height=600, window_resolver=self.resolver)
        valid, msg = a1.validate()
        self.assertFalse(valid)
        self.assertIn("Missing required dimension 'width'", msg)

        # Missing height
        a2 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=800, height=None, window_resolver=self.resolver)
        valid, msg = a2.validate()
        self.assertFalse(valid)
        self.assertIn("Missing required dimension 'height'", msg)

        # Both missing
        a3 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", window_resolver=self.resolver)
        valid, msg = a3.validate()
        self.assertFalse(valid)

    def test_zero_and_negative_dimensions_rejected(self):
        """Zero or negative dimensions are strictly rejected."""
        # Zero width
        a1 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=0, height=600, window_resolver=self.resolver)
        valid, msg = a1.validate()
        self.assertFalse(valid)
        self.assertIn("positive integer", msg)

        # Zero height
        a2 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=800, height=0, window_resolver=self.resolver)
        valid, msg = a2.validate()
        self.assertFalse(valid)
        self.assertIn("positive integer", msg)

        # Negative width
        a3 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=-800, height=600, window_resolver=self.resolver)
        valid, msg = a3.validate()
        self.assertFalse(valid)
        self.assertIn("positive integer", msg)

        # Negative height
        a4 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=800, height=-600, window_resolver=self.resolver)
        valid, msg = a4.validate()
        self.assertFalse(valid)
        self.assertIn("positive integer", msg)

    def test_float_dimensions_rejected(self):
        """Float dimensions are rejected and never silently cast."""
        a1 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=800.5, height=600, window_resolver=self.resolver)
        valid, msg = a1.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

        a2 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=800, height=600.75, window_resolver=self.resolver)
        valid, msg = a2.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

    def test_bool_dimensions_rejected(self):
        """Boolean True/False are rejected despite being integer subtypes."""
        a1 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=True, height=600, window_resolver=self.resolver)
        valid, msg = a1.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

        a2 = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=800, height=False, window_resolver=self.resolver)
        valid, msg = a2.validate()
        self.assertFalse(valid)
        self.assertIn("must be an integer", msg)

    def test_string_dimensions_rejected(self):
        """String dimensions are not silently cast; must be explicit ints."""
        for inv_dim in ("800", "max", "full", "default"):
            a = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=inv_dim, height=600, window_resolver=self.resolver)
            valid, msg = a.validate()
            self.assertFalse(valid)
            self.assertIn("must be an integer", msg)

    def test_extremely_large_dimensions_rejected(self):
        """Absurd dimensions exceeding maximum upper bound (> 50,000) are rejected."""
        for extreme in (50_001, 100_000, 1_000_000):
            a_w = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=extreme, height=600, window_resolver=self.resolver)
            valid_w, msg_w = a_w.validate()
            self.assertFalse(valid_w)
            self.assertIn("exceeds maximum supported dimension", msg_w)

            a_h = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=800, height=extreme, window_resolver=self.resolver)
            valid_h, msg_h = a_h.validate()
            self.assertFalse(valid_h)
            self.assertIn("exceeds maximum supported dimension", msg_h)

    def test_expected_window_state_dimension_validation(self):
        """ExpectedWindowState enforces pairing, positivity, and upper bounds on expected_width and expected_height."""
        # Unpaired expected_width without expected_height raises ValueError
        with self.assertRaises(ValueError) as ctx:
            ExpectedWindowState(target_hwnd=101, expected_width=800, expected_height=None)
        self.assertIn("Both expected_width and expected_height must be specified together", str(ctx.exception))

        # Non-integer expected_width raises ValueError
        with self.assertRaises(ValueError) as ctx2:
            ExpectedWindowState(target_hwnd=101, expected_width=800.5, expected_height=600)
        self.assertIn("expected_width must be an integer", str(ctx2.exception))

        # Negative expected_width raises ValueError
        with self.assertRaises(ValueError) as ctx3:
            ExpectedWindowState(target_hwnd=101, expected_width=-100, expected_height=600)
        self.assertIn("positive integer", str(ctx3.exception))

        # Extreme expected_height raises ValueError
        with self.assertRaises(ValueError) as ctx4:
            ExpectedWindowState(target_hwnd=101, expected_width=800, expected_height=99_999)
        self.assertIn("exceeds maximum supported dimension", str(ctx4.exception))


# =============================================================================
# 4. FALSE-SUCCESS PREVENTION TESTS
# =============================================================================

class TestWindowResizeFalseSuccessPrevention(BaseResizeActionTestSetup):
    """Ensure verifier and observer reject no-op, wrong, or stale dimensions."""

    def test_no_op_resize_detected_as_verification_failure(self):
        """Resolver reports resize success, but window dimensions remain unchanged."""
        # Initial dimensions of window 101 are 800x600
        self.resolver.set_no_op_resize(101, enable=True)

        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1920, height=1080, window_resolver=self.resolver)
        action.validate()
        succ, _, _ = action.execute()
        self.assertTrue(succ, "Dispatch reports True under simulated no-op")

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        exp.window_state.timeout_seconds = 0.05
        telemetry = obs.observe_state(exp)

        # Observer reads true mock dimensions (800x600), not requested (1920x1080)
        self.assertEqual(telemetry["window"]["width"], 800)
        self.assertEqual(telemetry["window"]["height"], 600)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("Window HWND 101 width is 800, expected 1920", res.unmatched_conditions)
        self.assertIn("Window HWND 101 height is 600, expected 1080", res.unmatched_conditions)

    def test_wrong_width_detected_as_verification_failure(self):
        """Height converges correctly, but width is wrong."""
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1280, height=720, window_resolver=self.resolver)
        action.validate()
        action.execute()

        # Simulate width deviation
        self.resolver.set_window_dimensions(101, width=1279, height=720)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        exp.window_state.timeout_seconds = 0.05
        telemetry = obs.observe_state(exp)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("Window HWND 101 width is 1279, expected 1280", res.unmatched_conditions)
        self.assertIn("Window HWND 101 height is 720", res.matched_conditions)

    def test_wrong_height_detected_as_verification_failure(self):
        """Width converges correctly, but height is wrong."""
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1280, height=720, window_resolver=self.resolver)
        action.validate()
        action.execute()

        # Simulate height deviation
        self.resolver.set_window_dimensions(101, width=1280, height=719)

        obs = Observer(window_resolver=self.resolver)
        exp = action.get_expected_state()
        exp.window_state.timeout_seconds = 0.05
        telemetry = obs.observe_state(exp)

        ver = Verifier()
        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("Window HWND 101 width is 1280", res.matched_conditions)
        self.assertIn("Window HWND 101 height is 719, expected 720", res.unmatched_conditions)

    def test_resize_refusal_by_resolver(self):
        """Resolver refuses resize (e.g. min/max window constraints or OS refusal)."""
        self.resolver.set_resize_failure(101, fail=True)

        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1024, height=768, window_resolver=self.resolver)
        action.validate()
        succ, msg, data = action.execute()
        self.assertFalse(succ)
        self.assertEqual(data["status"], "ACTION_FAILED")
        self.assertIn("Failed to dispatch resize request", msg)

    def test_not_verified_when_resolver_unavailable(self):
        """Observer without window_resolver produces NOT_VERIFIED status."""
        obs = Observer(window_resolver=None)
        ver = Verifier()

        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1024, height=768, window_resolver=self.resolver)
        action.validate()
        exp = action.get_expected_state()

        telemetry = obs.observe_state(exp)
        self.assertFalse(telemetry["telemetry_available"])

        res = ver.verify(exp, telemetry, "WindowResize")
        self.assertFalse(res.verified)
        self.assertEqual(res.status, ExecutionStatus.NOT_VERIFIED)


# =============================================================================
# 5. PIPELINE INTEGRATION TESTS
# =============================================================================

class TestWindowResizePipelineIntegration(BaseResizeActionTestSetup):
    """Verify End-to-End integration through Planner, ActionRegistry, and ExecutionEngine."""

    def test_planner_creates_validated_resize_plan(self):
        """Planner creates and validates WindowResizeAction from structured Intent."""
        registry = ActionRegistry()
        actions = registry.create_action(
            Intent(goal="RESIZE_WINDOW", entities={"target": "Untitled - Notepad", "width": 1024, "height": 768}, match_mode="title"),
            window_resolver=self.resolver,
        )
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], WindowResizeAction)
        self.assertEqual(actions[0].parameters["width"], 1024)
        self.assertEqual(actions[0].parameters["height"], 768)

        # Plan creation via Planner
        planner = Planner(window_resolver=self.resolver)
        plan = planner.create_plan(Intent(goal="RESIZE_WINDOW", entities={"target": "Untitled - Notepad", "width": 1024, "height": 768}, match_mode="title"))
        self.assertTrue(plan.is_valid)
        self.assertEqual(len(plan.actions), 1)

    def test_intent_synonym_window_resize(self):
        """Intent goal 'WINDOW_RESIZE' creates WindowResizeAction identically to 'RESIZE_WINDOW'."""
        registry = ActionRegistry()
        actions = registry.create_action(
            Intent(goal="WINDOW_RESIZE", entities={"target": "Calculator", "width": 400, "height": 500}),
            window_resolver=self.resolver,
        )
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], WindowResizeAction)

    def test_action_registry_schema_validation(self):
        """ActionRegistry validates schema parameters for WindowResize."""
        registry = ActionRegistry()
        spec = registry.get_spec("WindowResize")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.param_schema, {"target": str, "width": int, "height": int})

        # Missing required parameter fails schema validation
        valid, msg = registry.validate_schema("WindowResize", {"target": "Notepad", "width": 800})
        self.assertFalse(valid)
        self.assertIn("Missing required parameter 'height'", msg)

    def test_dependency_injection_enforcement(self):
        """WindowResizeAction strictly requires IWindowResolver injection."""
        with self.assertRaises(ValueError) as ctx:
            WindowResizeAction(target="Notepad", width=800, height=600, window_resolver=None)
        self.assertIn("requires an explicitly injected IWindowResolver", str(ctx.exception))

    def test_execution_engine_end_to_end(self):
        """ExecutionEngine executes, observes, and verifies WindowResizeAction end-to-end."""
        engine = ExecutionEngine(
            window_resolver=self.resolver,
            observer=Observer(window_resolver=self.resolver),
            verifier=Verifier(),
        )

        plan = Plan(intent=Intent(goal="RESIZE_WINDOW", entities={"target": "Untitled - Notepad", "width": 1440, "height": 900}))
        action = WindowResizeAction(target="Untitled - Notepad", match_mode="title", width=1440, height=900, window_resolver=self.resolver)
        plan.actions = [action]

        exec_res = engine.execute_plan(plan)
        self.assertTrue(exec_res.success)
        self.assertEqual(exec_res.status, ExecutionStatus.SUCCESS)

        # Verify underlying mock window dimensions were updated
        w = self.resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(w)
        self.assertEqual(w.width, 1440)
        self.assertEqual(w.height, 900)


# =============================================================================
# 6. NATIVE SAFETY BOUNDARY TESTS
# =============================================================================

class TestWindowResizeNativeSafety(unittest.TestCase):
    """Verify that WindowsApiResolver defaults to disabled allow_resize and fails closed."""

    def test_windows_api_resolver_default_allow_resize_false(self):
        """WindowsApiResolver defaults allow_resize to False."""
        resolver = WindowsApiResolver()
        self.assertFalse(resolver._allow_resize)

    def test_windows_api_resolver_resize_window_fails_closed(self):
        """WindowsApiResolver.resize_window fails closed and returns False without authorization."""
        resolver = WindowsApiResolver()
        # Even with valid dummy handle and dimensions, fails closed
        res = resolver.resize_window(1234, 800, 600)
        self.assertFalse(res)

    def test_windows_api_resolver_invalid_dimensions_fail_closed(self):
        """WindowsApiResolver rejects invalid handle and dimension arguments."""
        resolver = WindowsApiResolver(allow_resize=True)
        # Invalid handles
        self.assertFalse(resolver.resize_window(0, 800, 600))
        self.assertFalse(resolver.resize_window(-1, 800, 600))
        # Non-integer dimensions
        self.assertFalse(resolver.resize_window(101, 800.5, 600)) # type: ignore
        self.assertFalse(resolver.resize_window(101, 800, True))  # type: ignore
        self.assertFalse(resolver.resize_window(101, "800", 600)) # type: ignore
        # Non-positive dimensions
        self.assertFalse(resolver.resize_window(101, 0, 600))
        self.assertFalse(resolver.resize_window(101, 800, -50))


if __name__ == "__main__":
    unittest.main()
