"""
Unit tests for ARC M6.3: Natural-Language Window Action Integration & Gemini Schemas.

All tests use offline mocks/fakes (MockWindowResolver / DummyTransport / spied user32);
zero live desktop mutations occur.
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import (
    WindowCloseAction,
    WindowFocusAction,
    WindowMaximizeAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    WindowRestoreAction,
)
from app_resolver import AppResolver
from arc_engine import ArcEngine
from gemini_reasoner import (
    GOAL_ENTITY_RULES,
    GeminiReasoner,
    SUPPORTED_GOALS,
    parse_and_validate_proposal,
)
from intent_parser import IntentParser
from models import (
    ExecutionStatus,
    FailureCategory,
    Intent,
    ProposalStatus,
    WindowDisplayState,
    WindowInfo,
)
from reasoning_transport import ReasoningTransport
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


class _StubTransport(ReasoningTransport):
    def __init__(self, response_text: str):
        self.response_text = response_text
        self.last_payload = None

    def send(self, payload):
        self.last_payload = payload
        return self.response_text


class _MutatingFakeWindowResolver(MockWindowResolver):
    """Test double that tracks actual mutations while simulating real OS display/bounds changes."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def set_foreground_window(self, hwnd: int) -> bool:
        self.calls.append(("focus", hwnd))
        return super().set_foreground_window(hwnd)

    def minimize_window(self, hwnd: int) -> bool:
        self.calls.append(("minimize", hwnd))
        return super().minimize_window(hwnd)

    def maximize_window(self, hwnd: int) -> bool:
        self.calls.append(("maximize", hwnd))
        return super().maximize_window(hwnd)

    def restore_window(self, hwnd: int) -> bool:
        self.calls.append(("restore", hwnd))
        return super().restore_window(hwnd)

    def close_window(self, hwnd: int) -> bool:
        self.calls.append(("close", hwnd))
        return super().close_window(hwnd)

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        self.calls.append(("move", hwnd, x, y))
        return super().move_window(hwnd, x, y)

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        self.calls.append(("resize", hwnd, width, height))
        return super().resize_window(hwnd, width, height)


class TestM63NLWindowParsing(unittest.TestCase):
    """1, 2, 4, 12: NL parsing of exposed window goals and fail-closed exclusions."""

    def setUp(self):
        self.parser = IntentParser()

    def test_01_natural_language_parsing_of_all_seven_window_actions(self):
        cases = [
            ("focus Notepad", "FOCUS_WINDOW", {"target": "notepad"}),
            ("switch to the Calculator window", "FOCUS_WINDOW", {"target": "calculator"}),
            ("activate window Notepad", "FOCUS_WINDOW", {"target": "notepad"}),
            ("minimize Notepad", "MINIMIZE_WINDOW", {"target": "notepad"}),
            ("minimize window Calculator", "MINIMIZE_WINDOW", {"target": "calculator"}),
            ("maximize Notepad", "MAXIMIZE_WINDOW", {"target": "notepad"}),
            ("maximize the Calculator window", "MAXIMIZE_WINDOW", {"target": "calculator"}),
            ("restore Notepad", "RESTORE_WINDOW", {"target": "notepad"}),
            ("restore window Calculator", "RESTORE_WINDOW", {"target": "calculator"}),
            ("close window Notepad", "CLOSE_WINDOW", {"target": "notepad"}),
            ("close the Calculator window", "CLOSE_WINDOW", {"target": "calculator"}),
            ("move Notepad to 150 250", "MOVE_WINDOW", {"target": "notepad", "x": 150, "y": 250}),
            ("move window Calculator to -100 300", "MOVE_WINDOW", {"target": "calculator", "x": -100, "y": 300}),
            ("resize Notepad to 1024x768", "RESIZE_WINDOW", {"target": "notepad", "width": 1024, "height": 768}),
            ("resize window Calculator to 800 600", "RESIZE_WINDOW", {"target": "calculator", "width": 800, "height": 600}),
        ]
        for cmd, expected_goal, expected_entities in cases:
            with self.subTest(cmd=cmd):
                intent = self.parser.parse(cmd)
                self.assertEqual(intent.goal, expected_goal)
                self.assertEqual(intent.entities, expected_entities)

    def test_02_targetless_minimize_maximize_and_window_commands_rejected(self):
        engine = ArcEngine()
        engine.state = ArcEngine.STATE_ACTIVE

        for bare_cmd in (
            "minimize",
            "minimize window",
            "minimize the window",
            "maximize",
            "fullscreen",
            "maximize window",
            "focus",
            "focus window",
            "restore",
            "restore window",
        ):
            with self.subTest(cmd=bare_cmd):
                res = engine.process_command_to_result(bare_cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

        # Bare "activate" must remain ACTIVATE (not confused with FOCUS_WINDOW)
        self.assertEqual(self.parser.parse("activate").goal, IntentParser.INTENT_ACTIVATE)
        # Bare "close window" stays generic CLOSE (contextual), NOT targetless CLOSE_WINDOW
        self.assertEqual(self.parser.parse("close window").goal, IntentParser.INTENT_CLOSE)

    def test_03_relative_or_malformed_move_resize_fail_closed_not_open_target(self):
        engine = ArcEngine()
        engine.state = ArcEngine.STATE_ACTIVE

        bad_cmds = [
            "move notepad left",
            "move notepad",
            "move notepad to 10.5 20",
            "resize notepad bigger",
            "resize notepad",
            "resize notepad to 800.5 600",
        ]
        for cmd in bad_cmds:
            with self.subTest(cmd=cmd):
                intent = self.parser.parse(cmd)
                self.assertNotEqual(intent.goal, IntentParser.INTENT_OPEN_TARGET)
                self.assertEqual(intent.goal, IntentParser.INTENT_UNKNOWN)

    def test_04_unsupported_editing_tab_intents_remain_unrouted(self):
        registry = ActionRegistry()
        engine = ArcEngine()
        engine.state = ArcEngine.STATE_ACTIVE

        for cmd, goal in (
            ("save file", "SAVE_FILE"),
            ("new tab", "NEW_TAB"),
            ("copy", "COPY"),
            ("paste", "PASTE"),
            ("undo", "UNDO"),
            ("redo", "REDO"),
        ):
            with self.subTest(cmd=cmd):
                parsed = self.parser.parse(cmd)
                self.assertEqual(parsed.goal, goal)
                self.assertEqual(registry.create_action(parsed), [])
                res = engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("Unsupported action goal", res.message)


class TestM63RegistryGeminiSchemaAndDispatch(unittest.TestCase):
    """5, 6, 7, 8: Registry mapping, Gemini schemas, default-deny, and authorization barriers."""

    def test_05_gemini_capability_descriptors_match_registry_and_proposal_validator(self):
        registry = ActionRegistry()
        descriptors = registry.get_capability_descriptors()
        by_goal = {d["goal"]: d for d in descriptors}

        expected_goals = {
            "FOCUS_WINDOW": ("WindowFocus", ["target"], {"target": "string"}),
            "MINIMIZE_WINDOW": ("WindowMinimize", ["target"], {"target": "string"}),
            "MAXIMIZE_WINDOW": ("WindowMaximize", ["target"], {"target": "string"}),
            "RESTORE_WINDOW": ("WindowRestore", ["target"], {"target": "string"}),
            "CLOSE_WINDOW": ("WindowClose", ["target"], {"target": "string"}),
            "MOVE_WINDOW": ("WindowMove", ["target", "x", "y"], {"target": "string", "x": "integer", "y": "integer"}),
            "RESIZE_WINDOW": ("WindowResize", ["target", "width", "height"], {"target": "string", "width": "integer", "height": "integer"}),
        }
        for goal, (action_name, req_entities, entity_types) in expected_goals.items():
            self.assertIn(goal, by_goal)
            self.assertIn(goal, SUPPORTED_GOALS)
            self.assertIn(goal, GOAL_ENTITY_RULES)
            self.assertEqual(by_goal[goal]["required_entities"], req_entities)
            self.assertEqual(by_goal[goal]["entity_types"], entity_types)

            # ActionRegistry table maps 1:1
            info = registry.classify_intent_goal(goal)
            self.assertEqual(info["classification"], "supported")
            self.assertEqual(info["action"], action_name)
            self.assertTrue(info["registered"])

    def test_06_gemini_schema_rejects_bad_types_and_out_of_bounds_parameters(self):
        bad_proposals = [
            {"goal": "FOCUS_WINDOW", "entities": {}},
            {"goal": "FOCUS_WINDOW", "entities": {"target": "Notepad", "x": 10}},
            {"goal": "MOVE_WINDOW", "entities": {"target": "Notepad", "x": "100", "y": 200}},
            {"goal": "MOVE_WINDOW", "entities": {"target": "Notepad", "x": True, "y": 200}},
            {"goal": "MOVE_WINDOW", "entities": {"target": "Notepad", "x": 200000, "y": 200}},
            {"goal": "RESIZE_WINDOW", "entities": {"target": "Notepad", "width": 0, "height": 600}},
            {"goal": "RESIZE_WINDOW", "entities": {"target": "Notepad", "width": 800, "height": "600"}},
            {"goal": "RESIZE_WINDOW", "entities": {"target": "Notepad", "width": 60000, "height": 600}},
        ]
        for item in bad_proposals:
            with self.subTest(item=item):
                payload = json.dumps({"status": "PROPOSED", "intents": [item]})
                prop = parse_and_validate_proposal(payload)
                self.assertEqual(prop.status, ProposalStatus.INVALID)

    def test_07_authorization_denial_and_default_deny_enforced_for_nl_and_gemini(self):
        win_res = _MutatingFakeWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=10, y=10, width=500, height=400,
        ))

        # Default ArcEngine has all window permissions False
        engine_default = ArcEngine(window_resolver=win_res)
        engine_default.state = ArcEngine.STATE_ACTIVE

        for cmd in (
            "focus Notepad",
            "minimize Notepad",
            "maximize Notepad",
            "move Notepad to 100 200",
            "resize Notepad to 800 600",
        ):
            res = engine_default.process_command_to_result(cmd)
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("not authorized", res.message.lower())

        # Verify restore and close also hit engine policy denial when precondition state matches
        win_res.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.MINIMIZED,
            is_foreground=False, x=10, y=10, width=500, height=400,
        ))
        res_restore = engine_default.process_command_to_result("restore Notepad")
        self.assertEqual(res_restore.status, ExecutionStatus.FAILED)
        self.assertEqual(res_restore.failure_category, FailureCategory.EXECUTION_FAILED)
        self.assertIn("not authorized", res_restore.message.lower())

        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict(os.environ, clean_env, clear=True):
            engine_no_freeze = ArcEngine(window_resolver=win_res)
            engine_no_freeze.state = ArcEngine.STATE_ACTIVE
            res_close = engine_no_freeze.process_command_to_result("close window Notepad")
            self.assertEqual(res_close.status, ExecutionStatus.FAILED)
            self.assertEqual(res_close.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("not authorized", res_close.message.lower())

        win_res.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=10, y=10, width=500, height=400,
        ))

        # Same denial when dispatched via GeminiReasoner
        gemini_payload = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "MOVE_WINDOW", "entities": {"target": "Notepad", "x": 120, "y": 140}}],
        })
        reasoner = GeminiReasoner(transport=_StubTransport(gemini_payload))
        engine_gemini = ArcEngine(reasoner=reasoner, window_resolver=win_res)
        herm_empty = AppResolver(
            trusted_roots=(),
            app_index={},
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        engine_gemini.app_resolver = herm_empty
        engine_gemini.planner.app_resolver = herm_empty
        engine_gemini.state = ArcEngine.STATE_ACTIVE

        res_gem = engine_gemini.process_command_to_result("prepare workspace at 120 140")  # R10: the numbers must be typed
        self.assertEqual(res_gem.status, ExecutionStatus.FAILED)
        self.assertIn("not authorized", res_gem.message.lower())
        self.assertEqual(win_res.calls, [])

    def test_08_native_opt_in_disabled_by_default(self):
        resolver = WindowsApiResolver()
        self.assertFalse(resolver._allow_focus)
        self.assertFalse(resolver._allow_minimize)
        self.assertFalse(resolver._allow_maximize)
        self.assertFalse(resolver._allow_restore)
        self.assertFalse(resolver._allow_close)
        self.assertFalse(resolver._allow_move)
        self.assertFalse(resolver._allow_resize)

        engine = ArcEngine()
        self.assertIsNone(engine.window_resolver)


class TestM63ExecutionIntegrityControllerAndTargetValidation(unittest.TestCase):
    """3, 9, 10: Ambiguity rejection, controller-mode freeze, and PID/HWND revalidation."""

    def test_09_ambiguous_window_target_fails_closed(self):
        win_res = _MutatingFakeWindowResolver()
        for hwnd, title in ((101, "Report One - Notepad"), (102, "Report Two - Notepad")):
            win_res.add_window(WindowInfo(
                hwnd=hwnd, pid=3000 + hwnd, title=title, class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=False,
            ))

        engine = ArcEngine(window_resolver=win_res, allow_focus=True, allow_minimize=True)
        engine.state = ArcEngine.STATE_ACTIVE

        for cmd in ("focus Notepad", "minimize Notepad"):
            res = engine.process_command_to_result(cmd)
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("Ambiguous", res.message)
        self.assertEqual(win_res.calls, [])

    def test_10_controller_mode_blocks_nl_and_gemini_close_window_while_non_destructive_works(self):
        win_res = _MutatingFakeWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=201, pid=4001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=0, y=0, width=600, height=500,
        ))

        gemini_close = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_WINDOW", "entities": {"target": "Notepad"}}],
        })
        reasoner = GeminiReasoner(transport=_StubTransport(gemini_close))

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            engine = ArcEngine(
                reasoner=reasoner,
                window_resolver=win_res,
                allow_focus=True,
                allow_close=True,
            )
            engine.state = ArcEngine.STATE_ACTIVE
            self.assertTrue(engine.controller_mode)

            # Both NL "close window Notepad" and Gemini-planned CLOSE_WINDOW are blocked by freeze
            nl_res = engine.process_command_to_result("close window Notepad")
            self.assertEqual(nl_res.status, ExecutionStatus.BLOCKED)
            self.assertEqual(nl_res.failure_category, FailureCategory.SAFETY_BLOCKED)

            prop = parse_and_validate_proposal(gemini_close, raw_command="close window Notepad")
            plan = engine.planner.create_plan(prop.proposed_intents)
            gem_res = engine.execution_engine.execute_plan(plan)
            self.assertEqual(gem_res.status, ExecutionStatus.BLOCKED)
            self.assertEqual(gem_res.failure_category, FailureCategory.SAFETY_BLOCKED)

            # Authorized non-destructive NL focus still succeeds under freeze
            focus_res = engine.process_command_to_result("focus Notepad")
            self.assertEqual(focus_res.status, ExecutionStatus.SUCCESS)
            self.assertTrue(focus_res.success)

        self.assertEqual(win_res.calls, [("focus", 201)])

    def test_11_end_to_end_authorized_nl_and_gemini_window_dispatch_with_verification(self):
        win_res = _MutatingFakeWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=301, pid=5001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=50, y=50, width=600, height=500,
        ))

        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict(os.environ, clean_env, clear=True):
            engine = ArcEngine(
                window_resolver=win_res,
                allow_focus=True,
                allow_minimize=True,
                allow_maximize=True,
                allow_restore=True,
                allow_move=True,
                allow_resize=True,
                allow_close=True,
                controller_mode=False,
            )
            engine.state = ArcEngine.STATE_ACTIVE

            for cmd in (
                "focus Notepad",
                "minimize Notepad",
                "restore Notepad",
                "maximize Notepad",
                "restore Notepad",  # Windows does not move a maximized window
                "move Notepad to 120 140",
                "resize Notepad to 900x700",
                "close window Notepad",
            ):
                res = engine.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.SUCCESS, f"Command {cmd!r} failed: {res.message}")

        self.assertEqual(
            [c[0] for c in win_res.calls],
            ["focus", "minimize", "restore", "maximize", "restore", "move", "resize", "close"],
        )

    def test_12_pid_revalidation_and_stale_hwnd_rejection_preserved(self):
        win_res = _MutatingFakeWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=401, pid=6001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))

        act = WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=win_res)
        ok, _ = act.validate()
        self.assertTrue(ok)

        # Simulate OS HWND recycling: replace same HWND with a different PID before execute()
        win_res.add_window(WindowInfo(
            hwnd=401, pid=9999, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        exec_ok, exec_msg, exec_data = act.execute()
        self.assertFalse(exec_ok)
        self.assertEqual(exec_data.get("status"), "IDENTITY_CHANGED")
        self.assertIn("identity changed", exec_msg.lower())
        self.assertEqual(win_res.calls, [])

    def test_13_gemini_open_to_window_goal_substitution_blocked_at_reconciliation(self):
        win_res = _MutatingFakeWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=501, pid=7001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        # Hijacked Gemini attempts CLOSE_WINDOW when user asked "focus Notepad" or "open notepad"
        hijack_close = json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "CLOSE_WINDOW", "entities": {"target": "Notepad"}}],
        })
        reasoner = GeminiReasoner(transport=_StubTransport(hijack_close))
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_m63_nl_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        with open(os.path.join(tmp_dir, "notepad.exe"), "wb") as f:
            f.write(b"MZ")
        herm_np = AppResolver(
            trusted_roots=(tmp_dir,),
            app_index={"notepad": os.path.join(tmp_dir, "notepad.exe")},
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        engine = ArcEngine(reasoner=reasoner, window_resolver=win_res, allow_focus=True, allow_close=True)
        engine.app_resolver = herm_np
        engine.planner.app_resolver = herm_np
        engine.state = ArcEngine.STATE_ACTIVE

        # Bypass direct fast path to test _reconcile_target_integrity directly
        prop = parse_and_validate_proposal(hijack_close, raw_command="open notepad")
        ok, msg = engine._reconcile_target_integrity("open notepad", prop)
        self.assertFalse(ok)
        self.assertIn("conflicts", msg.lower())


if __name__ == "__main__":
    unittest.main()
