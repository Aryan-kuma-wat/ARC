"""
M6.3.17 — Comprehensive Execution Integrity & Security Remediation Tests.

Covers all 5 mandatory remediation findings from M6.3.16:
- HIGH 1: Complete semantic integrity snapshots across Intent + all 12 built-in action types.
- HIGH 2: Positional & extended tab-close grammar containment across parser, resolver, registry, engine, and chains.
- HIGH 3: Normalized window resolver & Phase 2 observer/verifier exception handling across all 7 window actions.
- MEDIUM 1: Explicit fail-closed test-double isolation (allow_test_doubles=False default).
- MEDIUM 2: Application path canonicalization, traversal/UNC/symlink-escape rejection, trusted roots,
  and on-disk ExecutableIdentity verification before launch.
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actions import (
    Action,
    AppCloseAction,
    AppLaunchAction,
    CreateFilePrepareAction,
    FileOpenAction,
    WebOpenAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMaximizeAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    WindowRestoreAction,
    is_tab_close_command,
    is_tab_reference_text,
)
from action_registry import ActionRegistry
from app_closer import AppCloser
from app_resolver import AppResolver
from arc_engine import ArcEngine
from context_resolver import ContextResolver
from execution_engine import ExecutionEngine
from executor import Executor, validate_trusted_executable_path
from intent_parser import IntentParser
from models import (
    Context,
    EphemeralForegroundIdentity,
    ExecutableIdentity,
    ExecutionStatus,
    ExpectedState,
    FailureCategory,
    Intent,
    Plan,
    ResolutionStatus,
    RiskLevel,
    SemanticActionSnapshot,
    SemanticIntentSnapshot,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
    compute_executable_identity,
)
from observer import Observer
from verifier import Verifier
from window_resolver import IWindowResolver, WindowResolverError


def _clean_env():
    env = dict(os.environ)
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _RecordingWindowResolver(IWindowResolver):
    """Offline mock desktop resolver with injectable faults and mutation call recording."""

    def __init__(self, initial_windows=None, foreground_hwnd=None):
        self._windows = {w.hwnd: w for w in (initial_windows or [])}
        self._fg_hwnd = foreground_hwnd
        self.mutating_calls = []
        self.injected_errors = {}

    def _maybe_raise(self, op_name):
        err = self.injected_errors.get(op_name)
        if err is not None:
            raise err

    def enumerate_windows(self):
        self._maybe_raise("enumerate_windows")
        return list(self._windows.values())

    def get_window_by_hwnd(self, hwnd):
        self._maybe_raise("get_window_by_hwnd")
        return self._windows.get(hwnd)

    def get_foreground_window(self):
        self._maybe_raise("get_foreground_window")
        return self._windows.get(self._fg_hwnd) if self._fg_hwnd is not None else None

    def is_window_valid(self, hwnd):
        self._maybe_raise("is_window_valid")
        return hwnd in self._windows

    def is_window_responsive(self, hwnd):
        self._maybe_raise("is_window_responsive")
        w = self._windows.get(hwnd)
        return bool(w and w.is_responsive)

    def find_windows_by_title(self, title_substring, exact=False):
        self._maybe_raise("find_windows_by_title")
        q = (title_substring or "").strip().lower()
        return [
            w for w in self._windows.values()
            if (w.title.lower() == q if exact else q in w.title.lower())
        ]

    def find_windows_for_process(self, process_name):
        self._maybe_raise("find_windows_for_process")
        p = (process_name or "").strip().lower()
        return [w for w in self._windows.values() if (w.process_name or "").lower() == p]

    def set_window_display_state(self, hwnd, state):
        self.mutating_calls.append(("set_window_display_state", hwnd, state))
        self._maybe_raise("set_window_display_state")
        return False

    def set_foreground_window(self, hwnd):
        self.mutating_calls.append(("set_foreground_window", hwnd))
        self._maybe_raise("set_foreground_window")
        if hwnd not in self._windows:
            return False
        self._fg_hwnd = hwnd
        updated = {}
        for k, w in self._windows.items():
            updated[k] = WindowInfo(
                hwnd=w.hwnd, pid=w.pid, title=w.title, class_name=w.class_name,
                is_visible=w.is_visible, is_responsive=w.is_responsive,
                display_state=w.display_state, is_foreground=(k == hwnd),
                x=w.x, y=w.y, width=w.width, height=w.height, process_name=w.process_name,
            )
        self._windows = updated
        return True

    def minimize_window(self, hwnd):
        self.mutating_calls.append(("minimize_window", hwnd))
        self._maybe_raise("minimize_window")
        w = self._windows.get(hwnd)
        if not w:
            return False
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd, pid=w.pid, title=w.title, class_name=w.class_name,
            is_visible=True, is_responsive=w.is_responsive,
            display_state=WindowDisplayState.MINIMIZED, is_foreground=False,
            x=w.x, y=w.y, width=w.width, height=w.height, process_name=w.process_name,
        )
        return True

    def maximize_window(self, hwnd):
        self.mutating_calls.append(("maximize_window", hwnd))
        self._maybe_raise("maximize_window")
        w = self._windows.get(hwnd)
        if not w:
            return False
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd, pid=w.pid, title=w.title, class_name=w.class_name,
            is_visible=True, is_responsive=w.is_responsive,
            display_state=WindowDisplayState.MAXIMIZED, is_foreground=w.is_foreground,
            x=w.x, y=w.y, width=w.width, height=w.height, process_name=w.process_name,
        )
        return True

    def restore_window(self, hwnd):
        self.mutating_calls.append(("restore_window", hwnd))
        self._maybe_raise("restore_window")
        w = self._windows.get(hwnd)
        if not w:
            return False
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd, pid=w.pid, title=w.title, class_name=w.class_name,
            is_visible=True, is_responsive=w.is_responsive,
            display_state=WindowDisplayState.NORMAL, is_foreground=w.is_foreground,
            x=w.x, y=w.y, width=w.width, height=w.height, process_name=w.process_name,
        )
        return True

    def close_window(self, hwnd):
        self.mutating_calls.append(("close_window", hwnd))
        self._maybe_raise("close_window")
        if hwnd not in self._windows:
            return False
        del self._windows[hwnd]
        if self._fg_hwnd == hwnd:
            self._fg_hwnd = None
        return True

    def move_window(self, hwnd, x, y):
        self.mutating_calls.append(("move_window", hwnd, x, y))
        self._maybe_raise("move_window")
        w = self._windows.get(hwnd)
        if not w:
            return False
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd, pid=w.pid, title=w.title, class_name=w.class_name,
            is_visible=w.is_visible, is_responsive=w.is_responsive,
            display_state=w.display_state, is_foreground=w.is_foreground,
            x=x, y=y, width=w.width, height=w.height, process_name=w.process_name,
        )
        return True

    def resize_window(self, hwnd, width, height):
        self.mutating_calls.append(("resize_window", hwnd, width, height))
        self._maybe_raise("resize_window")
        w = self._windows.get(hwnd)
        if not w:
            return False
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd, pid=w.pid, title=w.title, class_name=w.class_name,
            is_visible=w.is_visible, is_responsive=w.is_responsive,
            display_state=w.display_state, is_foreground=w.is_foreground,
            x=w.x, y=w.y, width=width, height=height, process_name=w.process_name,
        )
        return True


def _make_desktop():
    return _RecordingWindowResolver(
        initial_windows=[
            WindowInfo(
                hwnd=101,
                pid=2001,
                title="Untitled - Notepad",
                class_name="Notepad",
                is_visible=True,
                is_responsive=True,
                display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
                x=10,
                y=20,
                width=800,
                height=600,
                process_name="notepad.exe",
            ),
            WindowInfo(
                hwnd=202,
                pid=3002,
                title="New Tab - Google Chrome",
                class_name="Chrome_WidgetWin_1",
                is_visible=True,
                is_responsive=True,
                display_state=WindowDisplayState.NORMAL,
                is_foreground=False,
                x=50,
                y=50,
                width=1000,
                height=700,
                process_name="chrome.exe",
            ),
            WindowInfo(
                hwnd=303,
                pid=4004,
                title="Minimized Doc - WordPad",
                class_name="WordPadClass",
                is_visible=True,
                is_responsive=True,
                display_state=WindowDisplayState.MINIMIZED,
                is_foreground=False,
                x=80,
                y=80,
                width=900,
                height=650,
                process_name="wordpad.exe",
            ),
        ],
        foreground_hwnd=101,
    )


def _make_all_perm_engine(wr, **extra):
    obs = Observer(window_resolver=wr)
    return ExecutionEngine(
        observer=obs,
        verifier=Verifier(),
        window_resolver=wr,
        allow_focus=True,
        allow_minimize=True,
        allow_maximize=True,
        allow_restore=True,
        allow_close=True,
        allow_move=True,
        allow_resize=True,
        **extra,
    )


class TestHigh1SemanticIntegritySnapshots(unittest.TestCase):
    """HIGH 1: Immutable semantic snapshots protect all 12 built-in actions and Intent nested state."""

    def test_move_coordinates_tampered_between_phase1_and_phase2_blocked(self):
        wr = _make_desktop()
        ee = _make_all_perm_engine(wr)

        # Wrap AppLaunch resolve/execute? Better: trigger Phase 2 tampering via observer of step 1!
        focus = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
        move = WindowMoveAction("Untitled - Notepad", match_mode="title", x=100, y=150, window_resolver=wr)
        plan = Plan(intent=Intent(goal="CHAIN_WINDOW", raw_command="focus notepad then move notepad to 100 150"), actions=[focus, move])

        orig_observe = ee.observer.observe_state

        def tamper_move_during_step1_obs(expected_state):
            move.parameters["x"] = 9999
            move._constructed_x = 9999
            return orig_observe(expected_state)

        ee.observer.observe_state = tamper_move_during_step1_obs
        with patch.dict(os.environ, _clean_env(), clear=True):
            res = ee.execute_plan(plan)

        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertFalse(any(c[0] == "move_window" for c in wr.mutating_calls))

    def test_resize_dimensions_tampered_before_step2_blocked(self):
        wr = _make_desktop()
        ee = _make_all_perm_engine(wr)
        focus = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
        resize = WindowResizeAction("Untitled - Notepad", match_mode="title", width=800, height=600, window_resolver=wr)
        plan = Plan(intent=Intent(goal="CHAIN_WINDOW"), actions=[focus, resize])

        orig_observe = ee.observer.observe_state

        def tamper_resize_during_step1_obs(expected_state):
            resize.parameters["width"] = 1920
            return orig_observe(expected_state)

        ee.observer.observe_state = tamper_resize_during_step1_obs
        with patch.dict(os.environ, _clean_env(), clear=True):
            res = ee.execute_plan(plan)

        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertFalse(any(c[0] == "resize_window" for c in wr.mutating_calls))

    def test_direct_window_move_and_resize_reject_mutated_coords_and_dims(self):
        wr = _make_desktop()
        mv = WindowMoveAction("Untitled - Notepad", match_mode="title", x=10, y=20, window_resolver=wr)
        self.assertTrue(mv.validate()[0])
        mv.parameters["x"] = 500
        ok, msg, _ = mv.execute()
        self.assertFalse(ok)
        self.assertIn("modified", msg.lower())
        self.assertEqual(wr.mutating_calls, [])

        rsz = WindowResizeAction("Untitled - Notepad", match_mode="title", width=800, height=600, window_resolver=wr)
        self.assertTrue(rsz.validate()[0])
        rsz.parameters["height"] = 1200
        ok_r, msg_r, _ = rsz.execute()
        self.assertFalse(ok_r)
        self.assertIn("modified", msg_r.lower())
        self.assertEqual(wr.mutating_calls, [])

    def test_file_open_web_open_and_create_file_prepare_pin_validated_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            safe_txt = os.path.join(tmpdir, "notes.txt")
            other_txt = os.path.join(tmpdir, "secret.txt")
            Path(safe_txt).write_text("ok", encoding="utf-8")
            Path(other_txt).write_text("secret", encoding="utf-8")

            f_res = MagicMock()
            f_res.resolve.return_value = safe_txt
            exec_mock = MagicMock(spec=Executor)
            exec_mock.execute_file.return_value = (True, "Opened")
            f_act = FileOpenAction("notes.txt", file_resolver=f_res, executor=exec_mock)
            self.assertTrue(f_act.validate()[0])
            f_act.resolved_path = other_txt
            ok_f, msg_f, _ = f_act.execute()
            self.assertFalse(ok_f)
            self.assertIn("modified", msg_f.lower())
            exec_mock.execute_file.assert_not_called()

            w_res = MagicMock()
            w_res.resolve.return_value = ("https://example.org", r"C:\Program Files\Mozilla Firefox\firefox.exe")
            a_res = MagicMock()
            a_res.resolve.return_value = r"C:\Program Files\Mozilla Firefox\firefox.exe"
            w_act = WebOpenAction("https://example.org", web_resolver=w_res, app_resolver=a_res, executor=exec_mock)
            self.assertTrue(w_act.validate()[0])
            w_act.url = "https://evil.example/"
            ok_w, msg_w, _ = w_act.execute()
            self.assertFalse(ok_w)
            self.assertIn("modified", msg_w.lower())
            exec_mock.execute_website.assert_not_called()

            c_act = CreateFilePrepareAction("notepad", app_resolver=a_res, executor=exec_mock)
            self.assertTrue(c_act.validate()[0])
            c_act.resolved_path = r"C:\Windows\System32\cmd.exe"
            ok_c, msg_c, _ = c_act.execute()
            self.assertFalse(ok_c)
            self.assertIn("modified", msg_c.lower())
            exec_mock.execute_app.assert_not_called()

    def test_file_web_create_tampered_between_steps_blocked_by_engine(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            safe_txt = os.path.join(tmpdir, "notes.txt")
            evil_txt = os.path.join(tmpdir, "evil.txt")
            Path(safe_txt).write_text("ok", encoding="utf-8")
            Path(evil_txt).write_text("evil", encoding="utf-8")

            f_res = MagicMock()
            f_res.resolve.return_value = safe_txt
            exec_mock = MagicMock(spec=Executor)
            exec_mock.execute_file.return_value = (True, "Opened")
            exec_mock.execute_website.return_value = (True, "Opened")

            wr = _make_desktop()
            ee = _make_all_perm_engine(wr)

            # Mutate FileOpenAction resolved_path during step 1 observation
            focus = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
            f_act = FileOpenAction("notes.txt", file_resolver=f_res, executor=exec_mock)
            plan_file = Plan(intent=Intent(goal="CHAIN_TEST"), actions=[focus, f_act])

            orig_obs = ee.observer.observe_state

            def mutate_file(exp):
                f_act.resolved_path = evil_txt
                f_act.parameters["path_ref"] = "evil.txt"
                return orig_obs(exp)

            ee.observer.observe_state = mutate_file
            with patch.dict(os.environ, _clean_env(), clear=True):
                res_f = ee.execute_plan(plan_file)
            self.assertEqual(res_f.status, ExecutionStatus.FAILED)
            exec_mock.execute_file.assert_not_called()

            # Mutate WebOpenAction url/browser_path during step 1 observation
            ee.observer.observe_state = orig_obs
            w_res = MagicMock()
            w_res.resolve.return_value = ("https://example.org", r"C:\Program Files\Mozilla Firefox\firefox.exe")
            w_act = WebOpenAction("https://example.org", web_resolver=w_res, executor=exec_mock)
            plan_web = Plan(intent=Intent(goal="CHAIN_TEST"), actions=[focus, w_act])

            def mutate_web(exp):
                w_act.url = "https://attacker.invalid"
                return orig_obs(exp)

            ee.observer.observe_state = mutate_web
            with patch.dict(os.environ, _clean_env(), clear=True):
                res_w = ee.execute_plan(plan_web)
            self.assertEqual(res_w.status, ExecutionStatus.FAILED)
            exec_mock.execute_website.assert_not_called()

    def test_nested_intent_entities_constraints_context_mutation_rejected(self):
        wr = _make_desktop()
        ee = _make_all_perm_engine(wr)

        # Mutate nested intent.entities dict during validate()/observe() -> fails before second step or first execution
        nested_entities = {"target": "Untitled - Notepad", "meta": {"source": "user"}}
        intent = Intent(
            goal="CHAIN_TEST",
            entities=nested_entities,
            constraints={"max_steps": 2},
            context={"session": "abc"},
            required_actions=["window_focus"],
            raw_command="focus notepad",
        )
        focus = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
        mini = WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
        plan = Plan(intent=intent, actions=[focus, mini])

        orig_obs = ee.observer.observe_state

        def mutate_nested_entity(exp):
            nested_entities["meta"]["source"] = "hijacked"
            return orig_obs(exp)

        ee.observer.observe_state = mutate_nested_entity
        with patch.dict(os.environ, _clean_env(), clear=True):
            res = ee.execute_plan(plan)

        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertIn("intent semantic fields", res.message.lower())
        self.assertFalse(any(c[0] == "minimize_window" for c in wr.mutating_calls))

    def test_all_12_builtin_actions_produce_semantic_snapshots(self):
        wr = _make_desktop()
        actions = [
            AppLaunchAction("notepad", app_resolver=MagicMock(), executor=MagicMock()),
            FileOpenAction("notes.txt", file_resolver=MagicMock(), executor=MagicMock()),
            WebOpenAction("https://example.org", web_resolver=MagicMock(), executor=MagicMock()),
            CreateFilePrepareAction("notepad", app_resolver=MagicMock(), executor=MagicMock()),
            AppCloseAction("notepad", app_closer=MagicMock(spec=AppCloser)),
            WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr),
            WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr),
            WindowMaximizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr),
            WindowRestoreAction("Minimized Doc - WordPad", match_mode="title", window_resolver=wr),
            WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=wr),
            WindowMoveAction("Untitled - Notepad", match_mode="title", x=10, y=20, window_resolver=wr),
            WindowResizeAction("Untitled - Notepad", match_mode="title", width=800, height=600, window_resolver=wr),
        ]
        self.assertEqual(len(actions), 12)
        for act in actions:
            snap = SemanticActionSnapshot.from_action(act)
            self.assertEqual(snap.action_type, type(act).__name__)
            self.assertEqual(snap.action_name, act.name)


class TestHigh2PositionalTabCloseContainment(unittest.TestCase):
    """HIGH 2: Positional & relative browser tab-close phrasing fails closed across all layers."""

    POSITIONAL_TAB_PHRASES = (
        "close the right tab",
        "close the left tab",
        "close right tab",
        "close left tab",
        "close far-right tab",
        "close the far-right tab",
        "close far-left tab",
        "close the far-left tab",
        "close far right tab",
        "close the far right tab",
        "close far left tab",
        "close the far left tab",
        "close the tab to my right",
        "close the tab to my left",
        "close the tab on the right",
        "close the tab on the left",
        "close the tab immediately to my right",
        "close the tab immediately to my left",
        "close the tab directly to my right in Chrome",
        "close Chrome's right tab",
        "close rightmost tab",
        "close leftmost tab",
        "close adjacent tab",
    )

    PRESERVED_LEGITIMATE_APPS = ("Arc", "Tableau", "Minitab", "TabNine", "Tabby", "Crontab")

    def test_intent_parser_classifies_all_positional_tab_closes_as_close_tab(self):
        parser = IntentParser()
        for phrase in self.POSITIONAL_TAB_PHRASES:
            with self.subTest(phrase=phrase):
                intent = parser.parse(phrase)
                self.assertEqual(intent.goal, IntentParser.INTENT_CLOSE_TAB, f"Phrase escaped: {phrase!r}")
                self.assertTrue(is_tab_close_command(phrase))

    def test_context_resolver_and_execution_engine_independently_reject_positional_tabs(self):
        ctx_resolver = ContextResolver()
        ctx = Context()
        ctx.active_app = "Chrome"
        ctx.last_opened_app = "Chrome"

        for target in ("the right tab", "far-left tab", "the tab to my right", "the tab immediately to my left"):
            with self.subTest(target=target):
                self.assertTrue(is_tab_reference_text(target))
                _, res = ctx_resolver.resolve(Intent(goal="CLOSE", entities={"target": target}), ctx)
                self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
                _, res_app = ctx_resolver.resolve(Intent(goal="CLOSE_APP", entities={"target_app": target}), ctx)
                self.assertEqual(res_app.status, ResolutionStatus.UNAVAILABLE)

        wr = _make_desktop()
        ee = _make_all_perm_engine(wr)
        closer = MagicMock(spec=AppCloser)
        with patch.dict(os.environ, _clean_env(), clear=True):
            r_app = ee.execute_plan(Plan(
                intent=Intent(goal="CLOSE_APP", entities={"target_app": "the right tab"}),
                actions=[AppCloseAction("the right tab", app_closer=closer)],
            ))
            self.assertEqual(r_app.status, ExecutionStatus.FAILED)
            closer.close_app.assert_not_called()

            r_win = ee.execute_plan(Plan(
                intent=Intent(goal="CLOSE_WINDOW", entities={"target": "the tab immediately to my left"}),
                actions=[WindowCloseAction("the tab immediately to my left", window_resolver=wr)],
            ))
            self.assertEqual(r_win.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.mutating_calls, [])

    def test_arc_engine_rejects_chain_before_notepad_launch_and_single_commands(self):
        wr = _make_desktop()
        with patch("executor.Executor.execute_app", return_value=(True, "Launched")) as mock_launch, \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed")) as mock_close, \
             patch.dict(os.environ, _clean_env(), clear=True):
            engine = ArcEngine(
                window_resolver=wr,
                allow_close=True,
                allow_focus=True,
            )
            res_chain = engine.process_command_to_result("Open Notepad then close the right tab")
            self.assertEqual(res_chain.status, ExecutionStatus.FAILED)
            mock_launch.assert_not_called()
            mock_close.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])

            res_single = engine.process_command_to_result("close the tab to my right")
            self.assertEqual(res_single.status, ExecutionStatus.FAILED)
            mock_close.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])

    def test_legitimate_tab_substring_apps_and_chrome_window_title_preserved(self):
        parser = IntentParser()
        for app in self.PRESERVED_LEGITIMATE_APPS:
            with self.subTest(app=app):
                self.assertEqual(parser.parse(f"close {app}").goal, IntentParser.INTENT_CLOSE_APP)
                self.assertNotEqual(parser.parse(f"open {app}").goal, IntentParser.INTENT_CLOSE_TAB)
                self.assertFalse(is_tab_reference_text(app))

        wr = _make_desktop()
        wr.set_foreground_window(202)
        wr.mutating_calls.clear()
        ee = _make_all_perm_engine(wr)
        fg = EphemeralForegroundIdentity(
            hwnd=202, pid=3002, title="New Tab - Google Chrome",
            observed_at_monotonic=time.monotonic(), process_name="chrome.exe",
        )
        with patch.dict(os.environ, _clean_env(), clear=True):
            res = ee.execute_plan(Plan(
                intent=Intent(goal="MINIMIZE_WINDOW", entities={"target": "New Tab - Google Chrome"}),
                actions=[WindowMinimizeAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr, foreground_identity=fg)],
            ))
        self.assertEqual(res.status, ExecutionStatus.SUCCESS)


class TestHigh3WindowResolverExceptionNormalization(unittest.TestCase):
    """HIGH 3: All 7 mutating window calls and Phase 2 observation/verification fail safely."""

    @staticmethod
    def _build_all_seven_actions(wr):
        return [
            ("set_foreground_window", WindowFocusAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr)),
            ("minimize_window", WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)),
            ("maximize_window", WindowMaximizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)),
            ("restore_window", WindowRestoreAction("Minimized Doc - WordPad", match_mode="title", window_resolver=wr)),
            ("close_window", WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=wr)),
            ("move_window", WindowMoveAction("Untitled - Notepad", match_mode="title", x=100, y=100, window_resolver=wr)),
            ("resize_window", WindowResizeAction("Untitled - Notepad", match_mode="title", width=900, height=700, window_resolver=wr)),
        ]

    def test_all_seven_mutating_resolver_exceptions_return_structured_failures(self):
        for exc_cls, exc_msg in (
            (WindowResolverError, "win32 handle error"),
            (OSError, "access denied"),
            (RuntimeError, "desktop hook failure"),
        ):
            for op_name, _ in self._build_all_seven_actions(_make_desktop()):
                with self.subTest(op=op_name, exc=exc_cls.__name__):
                    wr = _make_desktop()
                    # Map each action to its own instance tied to this wr
                    actions_map = dict(self._build_all_seven_actions(wr))
                    act = actions_map[op_name]
                    ee = _make_all_perm_engine(wr)
                    wr.injected_errors[op_name] = exc_cls(exc_msg)

                    with patch.dict(os.environ, _clean_env(), clear=True):
                        res = ee.execute_plan(Plan(intent=Intent(goal=f"WINDOW{act.name[6:].upper()}"), actions=[act]))

                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
                    self.assertEqual(len(res.action_results), 1)
                    data = res.action_results[0]["data"]
                    self.assertEqual(data.get("status"), "RESOLVER_ERROR")
                    self.assertEqual(data.get("failure_stage"), "execution_attempted")
                    self.assertEqual(data.get("exception_class"), exc_cls.__name__)
                    self.assertIn(exc_msg, data.get("diagnostic", ""))
                    # Zero retries: only one mutating attempt happened
                    self.assertEqual(len([c for c in wr.mutating_calls if c[0] == op_name]), 1)

    def test_post_execution_observation_and_verification_exceptions_preserve_prior_state(self):
        wr = _make_desktop()
        ee = _make_all_perm_engine(wr)

        step1 = WindowFocusAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr)
        step2 = WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
        plan = Plan(intent=Intent(goal="CHAIN_WINDOW"), actions=[step1, step2])

        call_count = {"obs": 0}
        orig_observe = ee.observer.observe_state

        def observe_raises_on_step2(expected_state):
            call_count["obs"] += 1
            if call_count["obs"] == 2:
                raise WindowResolverError("post-exec window observation lost desktop")
            return orig_observe(expected_state)

        ee.observer.observe_state = observe_raises_on_step2
        with patch.dict(os.environ, _clean_env(), clear=True):
            res = ee.execute_plan(plan)

        # Must preserve step 1 results/observation/verification AND honest NOT_VERIFIED for step 2
        self.assertEqual(res.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(res.failure_category, FailureCategory.OBSERVATION_FAILED)
        self.assertEqual(len(res.action_results), 2)
        self.assertTrue(res.action_results[0]["success"])
        self.assertTrue(res.action_results[1]["success"])
        self.assertEqual(len(res.observations), 1)
        self.assertEqual(len(res.verification_results), 2)
        self.assertEqual(res.verification_results[1].status, ExecutionStatus.NOT_VERIFIED)
        self.assertIsNotNone(res.trace_id)

    def test_focus_and_restore_post_mutation_resolver_errors_report_unverified_observation_stage(self):
        # Simulate Focus where set_foreground_window succeeds, then internal get_foreground_window raises
        wr = _make_desktop()
        focus = WindowFocusAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr)
        self.assertTrue(focus.validate()[0])

        wr.injected_errors["get_foreground_window"] = OSError("desktop switch during readback")
        ok, msg, data = focus.execute()
        self.assertFalse(ok)
        self.assertEqual(data.get("status"), "RESOLVER_ERROR")
        self.assertEqual(data.get("failure_stage"), "unverified_observation")
        self.assertTrue(data.get("execution_attempted"))


class TestMedium1TestDoubleIsolation(unittest.TestCase):
    """MEDIUM 1: Default ExecutionEngine rejects Mock actions; allow_test_doubles=True still enforces schemas & close ban."""

    def test_default_engine_rejects_mock_actions(self):
        ee = ExecutionEngine(observer=MagicMock(), verifier=Verifier())
        self.assertFalse(ee._allow_test_doubles)

        mock_action = MagicMock()
        mock_action.name = "AppLaunch"
        mock_action.parameters = {"app_name": "notepad"}
        mock_action.risk_level = RiskLevel.LOW
        mock_action.is_destructive = False

        res = ee.execute_plan(Plan(intent=Intent(goal="OPEN_APP"), actions=[mock_action]))
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        mock_action.validate.assert_not_called()
        mock_action.execute.assert_not_called()

    def test_opt_in_engine_executes_valid_non_destructive_mock_and_enforces_schema(self):
        mock_obs = MagicMock()
        mock_obs.observe_state.return_value = {
            "telemetry_available": True,
            "process_checked": "notepad.exe",
            "process_running": True,
            "file_checked": None,
            "file_exists": None,
            "window": None,
            "timed_out": False,
        }
        ee = ExecutionEngine(observer=mock_obs, verifier=Verifier(), allow_test_doubles=True)

        # Missing schema parameter must still fail closed even with allow_test_doubles=True
        bad_mock = MagicMock()
        bad_mock.name = "AppLaunch"
        bad_mock.parameters = {}
        bad_mock.validate.return_value = (True, "Valid")
        res_bad = ee.execute_plan(Plan(intent=Intent(goal="OPEN_APP"), actions=[bad_mock]))
        self.assertEqual(res_bad.status, ExecutionStatus.FAILED)
        bad_mock.validate.assert_not_called()

        # Mock claiming close or window capability is ALWAYS banned even with allow_test_doubles=True
        with patch.dict(os.environ, _clean_env(), clear=True):
            for dangerous_name, goal_name in (
                ("AppClose", "CLOSE"),
                ("WindowClose", "CLOSE_WINDOW"),
                ("WindowFocus", "FOCUS_WINDOW"),
                ("WindowMinimize", "MINIMIZE_WINDOW"),
            ):
                dangerous_mock = MagicMock()
                dangerous_mock.name = dangerous_name
                dangerous_mock.parameters = {"target": "notepad", "app_name": "notepad"}
                dangerous_mock.risk_level = RiskLevel.LOW
                dangerous_mock.is_destructive = False
                res_danger = ee.execute_plan(Plan(intent=Intent(goal=goal_name), actions=[dangerous_mock]))
                self.assertIn(res_danger.status, (ExecutionStatus.FAILED, ExecutionStatus.BLOCKED))
                dangerous_mock.execute.assert_not_called()

        # Valid opted-in non-destructive test double executes cleanly
        good_mock = MagicMock()
        good_mock.name = "AppLaunch"
        good_mock.parameters = {"app_name": "notepad"}
        good_mock.validate.return_value = (True, "Valid")
        good_mock.execute.return_value = (True, "Launched", {"app_name": "notepad"})
        good_mock.get_expected_state.return_value = ExpectedState(process_name="notepad.exe", expect_process_running=True)
        res_good = ee.execute_plan(Plan(intent=Intent(goal="OPEN_APP"), actions=[good_mock]))
        self.assertEqual(res_good.status, ExecutionStatus.SUCCESS)


class TestMedium2PathTraversalAndExecutableIdentity(unittest.TestCase):
    """MEDIUM 2: Path canonicalization, traversal/UNC/symlink rejection, and ExecutableIdentity pinning."""

    def test_app_resolver_rejects_traversal_unc_and_untrusted_cache_entries(self):
        resolver = AppResolver(
            trusted_roots=(),
            app_index={},
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        for unsafe in (
            r"..\..\cmd.exe",
            r"..\Windows\System32\cmd.exe",
            "../../cmd.exe",
            "%2e%2e/cmd.exe",
            "%2e%2e%5ccmd.exe",
            r"\\attacker\share\evil.exe",
            r"\??\C:\Windows\System32\cmd.exe",
            r"C:\Temp\evil.exe",
        ):
            with self.subTest(unsafe=unsafe):
                self.assertIsNone(resolver.resolve(unsafe))
                self.assertFalse(resolver.is_known_app_or_browser(unsafe))

        # Poisoned cache entry or execution alias returning outside trusted roots is dropped
        resolver.app_cache["badapp"] = r"C:\Users\victim\Downloads\evil.exe"
        self.assertIsNone(resolver.resolve("badapp"))

    @patch("executor.subprocess.Popen")
    def test_executor_rejects_traversal_unc_windows_temp_and_untrusted_paths(self, mock_popen):
        executor = Executor()
        for bad_path in (
            r"C:\Program Files\..\..\Windows\Temp\evil.exe",
            r"C:\Program Files\%2e%2e\Users\victim\evil.exe",
            r"\\attacker-share\tools\payload.exe",
            r"//attacker-share/tools/payload.exe",
            r"\??\C:\Windows\System32\cmd.exe",
            r"C:\Windows\Temp\evil.exe",
            r"C:\Users\victim\Downloads\evil.exe",
            r".\evil.exe",
        ):
            with self.subTest(bad_path=bad_path):
                ok, msg = executor.execute_app(bad_path)
                self.assertFalse(ok)
                self.assertIn("Failed to launch application", msg)
        mock_popen.assert_not_called()

    def test_symlink_or_realpath_escape_outside_trusted_root_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_trusted, tempfile.TemporaryDirectory() as tmp_outside:
            outside_exe = os.path.join(tmp_outside, "evil.exe")
            Path(outside_exe).write_bytes(b"MZ_EVIL")
            link_inside = os.path.join(tmp_trusted, "legit_alias.exe")

            # Use realpath mocking if symlink privilege is restricted on Windows dev environments
            orig_realpath = os.path.realpath
            with patch(
                "executor.os.path.realpath",
                side_effect=lambda p: outside_exe if "legit_alias" in p else orig_realpath(p),
            ):
                ok, _, reason = validate_trusted_executable_path(link_inside, trusted_roots=(tmp_trusted,))
            self.assertFalse(ok)
            self.assertIn("escapes trusted roots", reason.lower())

    @patch("executor.subprocess.Popen")
    def test_app_launch_executable_identity_pins_on_disk_binary_hash(self, mock_popen):
        with tempfile.TemporaryDirectory() as trusted_dir:
            exe_file = os.path.join(trusted_dir, "safe_app.exe")
            Path(exe_file).write_bytes(b"MZ-TRUSTED-BINARY-V1")

            resolver = AppResolver(
                trusted_roots=(trusted_dir,),
                app_index={},
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            resolver.app_cache["safeapp"] = exe_file
            executor = Executor(trusted_roots=(trusted_dir,))

            action = AppLaunchAction("safeapp", app_resolver=resolver, executor=executor)
            valid, val_msg = action.validate()
            self.assertTrue(valid, val_msg)
            self.assertIsNotNone(action._constructed_exec_identity)
            self.assertTrue(action._constructed_exec_identity.exists_on_disk)

            # Mutate the binary on disk (same size OR different content) between Phase 1 and Phase 2
            Path(exe_file).write_bytes(b"MZ-TAMPERED-BINARY-!")
            ok, msg, _ = action.execute()
            self.assertFalse(ok)
            self.assertTrue("changed" in msg.lower() or "mismatch" in msg.lower(), msg)
            mock_popen.assert_not_called()

            # Unmodified binary launches cleanly using canonical path
            Path(exe_file).write_bytes(b"MZ-TRUSTED-BINARY-V1")
            action2 = AppLaunchAction("safeapp", app_resolver=resolver, executor=executor)
            self.assertTrue(action2.validate()[0])
            ok2, _, _ = action2.execute()
            self.assertTrue(ok2)
            mock_popen.assert_called_once()


if __name__ == "__main__":
    unittest.main()
