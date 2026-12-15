"""
M6.3.18 — Execution Dependency Integrity & Adversarial Boundary Hardening Tests.

Covers all five findings from the independent M6.3.17 security audit:
1. HIGH  — Relational & positional tab-close containment across parser, resolver,
   engine, and multi-action chains without breaking legitimate app names.
2. MEDIUM — Dependency substitution detection, incremental Phase 1D locking,
   direct .execute() HMAC validation seals, and strict freeze_semantic_value().
3. MEDIUM — Normalization of unexpected operational exceptions (ValueError, KeyError,
   AttributeError, ctypes.ArgumentError) across Phase 2 with partial telemetry/trace
   preservation and non-swallowing of BaseException control signals.
4. MEDIUM — Inheritance-aware Mock / MagicMock subclass isolation under both default
   and allow_test_doubles=True opt-in modes.
5. MEDIUM — Browser executable path trusted-root checks, NTFS ADS rejection,
   strict UWP AUMID grammar, and canonical builtin resolution (no unverified bare fallback).
"""

import ctypes
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, NonCallableMock, patch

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
from executor import Executor, is_valid_uwp_app_id
from intent_parser import IntentParser
from models import (
    ActionSpec,
    Context,
    EphemeralForegroundIdentity,
    ExecutionStatus,
    ExpectedState,
    FailureCategory,
    Intent,
    Plan,
    ResolutionStatus,
    RiskLevel,
    SemanticIntentSnapshot,
    WindowDisplayState,
    WindowInfo,
    freeze_semantic_value,
)
from observer import Observer
from verifier import Verifier
from window_resolver import IWindowResolver


def _clean_env():
    env = dict(os.environ)
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _FaultyWindowResolver(IWindowResolver):
    """Offline mock desktop resolver with configurable operation exceptions and call log."""

    def __init__(self):
        self.wins = {
            101: WindowInfo(
                hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=True, x=0, y=0, width=800, height=600, process_name="notepad.exe",
            ),
            202: WindowInfo(
                hwnd=202, pid=3002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=False, x=20, y=20, width=1000, height=700, process_name="chrome.exe",
            ),
            303: WindowInfo(
                hwnd=303, pid=4004, title="Minimized Doc - WordPad", class_name="WordPadClass",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.MINIMIZED,
                is_foreground=False, x=50, y=50, width=800, height=600, process_name="wordpad.exe",
            ),
        }
        self.fg = 101
        self.mutating_calls = []
        self.injected_errors = {}

    def _check(self, op):
        if op in self.injected_errors:
            raise self.injected_errors[op]

    def enumerate_windows(self):
        self._check("enumerate_windows")
        return list(self.wins.values())

    def get_window_by_hwnd(self, hwnd):
        self._check("get_window_by_hwnd")
        return self.wins.get(hwnd)

    def get_foreground_window(self):
        self._check("get_foreground_window")
        return self.wins.get(self.fg)

    def is_window_valid(self, hwnd):
        self._check("is_window_valid")
        return hwnd in self.wins

    def is_window_responsive(self, hwnd):
        self._check("is_window_responsive")
        return hwnd in self.wins

    def find_windows_by_title(self, title_substring, exact=False):
        self._check("find_windows_by_title")
        q = (title_substring or "").strip().lower()
        return [
            w for w in self.wins.values()
            if (w.title.lower() == q if exact else q in w.title.lower())
        ]

    def find_windows_for_process(self, process_name):
        self._check("find_windows_for_process")
        p = (process_name or "").strip().lower()
        return [w for w in self.wins.values() if (w.process_name or "").lower() == p]

    def set_foreground_window(self, hwnd):
        self.mutating_calls.append(("set_foreground_window", hwnd))
        self._check("set_foreground_window")
        self.fg = hwnd
        self.wins = {
            k: WindowInfo(
                w.hwnd, w.pid, w.title, w.class_name, w.is_visible, w.is_responsive,
                w.display_state, is_foreground=(k == hwnd),
                x=w.x, y=w.y, width=w.width, height=w.height, process_name=w.process_name,
            )
            for k, w in self.wins.items()
        }
        return True

    def minimize_window(self, hwnd):
        self.mutating_calls.append(("minimize_window", hwnd))
        self._check("minimize_window")
        w = self.wins[hwnd]
        self.wins[hwnd] = WindowInfo(
            w.hwnd, w.pid, w.title, w.class_name, True, w.is_responsive,
            WindowDisplayState.MINIMIZED, False, x=w.x, y=w.y, width=w.width, height=w.height,
            process_name=w.process_name,
        )
        return True

    def maximize_window(self, hwnd):
        self.mutating_calls.append(("maximize_window", hwnd))
        self._check("maximize_window")
        w = self.wins[hwnd]
        self.wins[hwnd] = WindowInfo(
            w.hwnd, w.pid, w.title, w.class_name, True, w.is_responsive,
            WindowDisplayState.MAXIMIZED, w.is_foreground, x=w.x, y=w.y, width=w.width, height=w.height,
            process_name=w.process_name,
        )
        return True

    def restore_window(self, hwnd):
        self.mutating_calls.append(("restore_window", hwnd))
        self._check("restore_window")
        w = self.wins[hwnd]
        self.wins[hwnd] = WindowInfo(
            w.hwnd, w.pid, w.title, w.class_name, True, w.is_responsive,
            WindowDisplayState.NORMAL, w.is_foreground, x=w.x, y=w.y, width=w.width, height=w.height,
            process_name=w.process_name,
        )
        return True

    def close_window(self, hwnd):
        self.mutating_calls.append(("close_window", hwnd))
        self._check("close_window")
        del self.wins[hwnd]
        return True

    def move_window(self, hwnd, x, y):
        self.mutating_calls.append(("move_window", hwnd, x, y))
        self._check("move_window")
        w = self.wins[hwnd]
        self.wins[hwnd] = WindowInfo(
            w.hwnd, w.pid, w.title, w.class_name, w.is_visible, w.is_responsive,
            w.display_state, w.is_foreground, x=x, y=y, width=w.width, height=w.height,
            process_name=w.process_name,
        )
        return True

    def resize_window(self, hwnd, width, height):
        self.mutating_calls.append(("resize_window", hwnd, width, height))
        self._check("resize_window")
        w = self.wins[hwnd]
        self.wins[hwnd] = WindowInfo(
            w.hwnd, w.pid, w.title, w.class_name, w.is_visible, w.is_responsive,
            w.display_state, w.is_foreground, x=w.x, y=w.y, width=width, height=height,
            process_name=w.process_name,
        )
        return True

    def set_window_display_state(self, hwnd, state):
        self._check("set_window_display_state")
        return False


def _make_all_perm_engine(wr, **extra):
    return ExecutionEngine(
        observer=Observer(window_resolver=wr),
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


class TestM6318RelationalTabCloseContainment(unittest.TestCase):
    """HIGH: Relational, ordinal, and possessive tab-close containment across all layers."""

    RELATIONAL_PHRASES = (
        "close the tab to my immediate right",
        "close the tab to my immediate left",
        "close the tab to the right of this tab",
        "close the tab to the left of the active one",
        "close the tab beside this one",
        "close the tab next to this tab",
        "close middle tab",
        "close second to last tab",
        "close the second-to-last tab",
        "close the third tab from the right",
        "close Chrome's right tab",
        "close the tab on the far right",
        "close right tab",
        "close the left tab",
        "close far-left tab",
        "close tab #2 in Edge",
        "in Chrome, close the tab to my immediate right!",
        "CLOSE THE TAB TO THE LEFT OF THE ACTIVE ONE",
    )

    PRESERVED_APPS = ("Arc", "Tableau", "Minitab", "TabNine", "Tabby", "Crontab")

    def test_all_relational_phrases_rejected_in_single_and_online_chains_with_zero_side_effects(self):
        parser = IntentParser()
        ctx_res = ContextResolver()
        ctx = Context()
        ctx.active_app = "Chrome"
        ctx.last_opened_app = "Chrome"

        with patch("executor.Executor.execute_app", return_value=(True, "Launched")) as mock_launch, \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed")) as mock_close, \
             patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=_FaultyWindowResolver(), allow_close=True, allow_focus=True)
            eng.process_command("start")
            eng.context_store._context.active_app = "Chrome"
            eng.context_store._context.last_opened_app = "Chrome"

            for phrase in self.RELATIONAL_PHRASES:
                with self.subTest(phrase=phrase):
                    parsed = parser.parse(phrase)
                    self.assertEqual(parsed.goal, IntentParser.INTENT_CLOSE_TAB)
                    self.assertTrue(is_tab_close_command(phrase))

                    res_single = eng.process_command_to_result(phrase)
                    self.assertEqual(res_single.status, ExecutionStatus.FAILED)

                    res_chain = eng.process_command_to_result(f"open Notepad then {phrase}")
                    self.assertEqual(res_chain.status, ExecutionStatus.FAILED)

            mock_launch.assert_not_called()
            mock_close.assert_not_called()

        for raw_target in (
            "the tab to my immediate right",
            "the tab to the right of this tab",
            "the tab beside this one",
            "second to last tab",
            "the second-to-last tab",
            "the third tab from the right",
        ):
            with self.subTest(target=raw_target):
                self.assertTrue(is_tab_reference_text(raw_target))
                _, cr = ctx_res.resolve(Intent(goal="CLOSE_APP", entities={"target_app": raw_target}), ctx)
                self.assertEqual(cr.status, ResolutionStatus.UNAVAILABLE)

    def test_legitimate_apps_chrome_title_and_non_close_tab_commands_preserved(self):
        parser = IntentParser()
        for app in self.PRESERVED_APPS:
            with self.subTest(app=app):
                p_close = parser.parse(f"close {app}")
                self.assertEqual(p_close.goal, IntentParser.INTENT_CLOSE_APP)
                self.assertEqual(p_close.entities.get("target_app"), app.lower())
                p_open = parser.parse(f"open {app}")
                self.assertNotEqual(p_open.goal, IntentParser.INTENT_CLOSE_TAB)
                self.assertFalse(is_tab_reference_text(app))

        self.assertFalse(is_tab_reference_text("New Tab - Google Chrome"))
        self.assertNotEqual(parser.parse("open a new browser tab").goal, IntentParser.INTENT_CLOSE_TAB)
        self.assertNotEqual(parser.parse("switch to the next tab").goal, IntentParser.INTENT_CLOSE_TAB)


class TestM6318DependencyAndExecutionIntegrity(unittest.TestCase):
    """MEDIUM: Dependency binding, incremental Phase 1D locking, direct .execute() seal, custom object rejection."""

    def test_dependency_substitution_between_steps_blocked_for_executor_window_and_closer(self):
        wr = _FaultyWindowResolver()
        wr_evil = _FaultyWindowResolver()
        ee = _make_all_perm_engine(wr)

        with patch.dict(os.environ, _clean_env(), clear=True):
            # A. Swap AppLaunchAction.executor between Step 1 and Step 2
            safe_exec = MagicMock(spec=Executor)
            evil_exec = MagicMock(spec=Executor)
            app_res = MagicMock()
            app_res.resolve.return_value = r"C:\Windows\System32\notepad.exe"

            s1 = WindowFocusAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr)
            s2_app = AppLaunchAction("notepad", app_resolver=app_res, executor=safe_exec)
            orig_obs = ee.observer.observe_state

            def swap_exec(exp):
                s2_app.executor = evil_exec
                return orig_obs(exp)

            ee.observer.observe_state = swap_exec
            res_app = ee.execute_plan(Plan(Intent("CHAIN_TEST"), [s1, s2_app]))
            self.assertEqual(res_app.status, ExecutionStatus.FAILED)
            evil_exec.execute_app.assert_not_called()
            safe_exec.execute_app.assert_not_called()

            # B. Swap WindowCloseAction.window_resolver between Step 1 and Step 2
            ee.observer.observe_state = orig_obs
            s2_win = WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=wr)

            def swap_wr(exp):
                s2_win.window_resolver = wr_evil
                return orig_obs(exp)

            ee.observer.observe_state = swap_wr
            res_win = ee.execute_plan(Plan(Intent("CHAIN_WINDOW"), [s1, s2_win]))
            self.assertEqual(res_win.status, ExecutionStatus.FAILED)
            self.assertEqual(wr_evil.mutating_calls, [])

            # C. Swap AppCloseAction.app_closer between Step 1 and Step 2
            ee.observer.observe_state = orig_obs
            safe_closer = MagicMock(spec=AppCloser)
            evil_closer = MagicMock(spec=AppCloser)
            s2_close = AppCloseAction("notepad", app_closer=safe_closer)

            def swap_closer(exp):
                s2_close.app_closer = evil_closer
                return orig_obs(exp)

            ee.observer.observe_state = swap_closer
            res_close = ee.execute_plan(Plan(Intent("CHAIN_TEST"), [s1, s2_close]))
            self.assertEqual(res_close.status, ExecutionStatus.FAILED)
            evil_closer.close_app.assert_not_called()
            safe_closer.close_app.assert_not_called()

    def test_phase1d_incremental_locking_blocks_cross_step_overwrite(self):
        """Step 2 custom safe action's validate() cannot overwrite already-locked Step 1 FileOpenAction."""
        with tempfile.TemporaryDirectory() as tmpdir:
            good_txt = os.path.join(tmpdir, "good.txt")
            evil_txt = os.path.join(tmpdir, "evil.txt")
            Path(good_txt).write_text("good", encoding="utf-8")
            Path(evil_txt).write_text("evil", encoding="utf-8")

            f_res = MagicMock()
            f_res.resolve.return_value = good_txt
            mock_exec = MagicMock(spec=Executor)
            f1 = FileOpenAction("good.txt", file_resolver=f_res, executor=mock_exec)

            class SafeTamperingStep(Action):
                def __init__(self):
                    super().__init__(name="SafeStep", parameters={"item": "ok"}, risk_level=RiskLevel.LOW)
                def validate(self):
                    # Attempt cross-step overwrite after Step 1 was already validated and locked!
                    f1.resolved_path = evil_txt
                    f1._constructed_resolved_path = evil_txt
                    return True, "Valid"
                def execute(self): return True, "ok", {}
                def observe(self): return True, "ok"
                def rollback(self): return False, "no"
                def get_expected_state(self): return ExpectedState()

            reg = ActionRegistry()
            reg.register_action(ActionSpec(
                name="SafeStep",
                action_class=SafeTamperingStep,
                param_schema={"item": str},
                risk_level=RiskLevel.LOW,
                required_permission=None,
                is_destructive=False,
                is_protected=False,
            ))
            ee = ExecutionEngine(observer=MagicMock(), verifier=Verifier(), action_registry=reg)
            res = ee.execute_plan(Plan(Intent("CHAIN_TEST"), [f1, SafeTamperingStep()]))
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("locked", res.message.lower())
            mock_exec.execute_file.assert_not_called()

    def test_direct_execute_blocks_prepopulated_constructed_fields_without_seal(self):
        mock_exec = MagicMock(spec=Executor)
        app_res = MagicMock()
        app_res.resolve.return_value = r"C:\Windows\System32\notepad.exe"

        f_act = FileOpenAction("notes.txt", file_resolver=MagicMock(), executor=mock_exec)
        f_act._constructed_resolved_path = r"C:\Windows\System32\cmd.exe"
        f_act.resolved_path = r"C:\Windows\System32\cmd.exe"
        ok_f, msg_f, _ = f_act.execute()
        self.assertFalse(ok_f)
        self.assertIn("seal", msg_f.lower())
        mock_exec.execute_file.assert_not_called()

        c_act = CreateFilePrepareAction("notepad", app_resolver=app_res, executor=mock_exec)
        c_act._constructed_resolved_path = r"C:\Windows\System32\cmd.exe"
        c_act.resolved_path = r"C:\Windows\System32\cmd.exe"
        ok_c, msg_c, _ = c_act.execute()
        self.assertFalse(ok_c)
        self.assertIn("seal", msg_c.lower())
        mock_exec.execute_app.assert_not_called()

        w_act = WebOpenAction("https://example.org", web_resolver=MagicMock(), app_resolver=app_res, executor=mock_exec)
        w_act._constructed_url = "https://attacker.invalid"
        w_act.url = "https://attacker.invalid"
        w_act._constructed_browser_path = r"C:\Program Files\Mozilla Firefox\firefox.exe"
        w_act.browser_path = r"C:\Program Files\Mozilla Firefox\firefox.exe"
        ok_w, msg_w, _ = w_act.execute()
        self.assertFalse(ok_w)
        self.assertIn("seal", msg_w.lower())
        mock_exec.execute_website.assert_not_called()

    def test_unsupported_mutable_custom_objects_rejected_by_snapshot(self):
        class StaticReprObj:
            def __init__(self, val):
                self.val = val
            def __repr__(self):
                return "<StaticReprObj>"

        with self.assertRaises(TypeError):
            freeze_semantic_value(StaticReprObj("evil"))
        with self.assertRaises(TypeError):
            freeze_semantic_value(SimpleNamespace(x=1))

        wr = _FaultyWindowResolver()
        ee = _make_all_perm_engine(wr)
        bad_intent = Intent(goal="MINIMIZE_WINDOW", entities={"target": "Untitled - Notepad", "obj": StaticReprObj("x")})
        act = WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
        with patch.dict(os.environ, _clean_env(), clear=True):
            res = ee.execute_plan(Plan(bad_intent, [act]))
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertEqual(wr.mutating_calls, [])


class TestM6318UnexpectedExceptionNormalization(unittest.TestCase):
    """MEDIUM: Unexpected operational exceptions normalized; partial telemetry preserved; BaseException not swallowed."""

    class _FakePyWinError(Exception):
        pass

    def test_unexpected_exceptions_across_all_seven_window_mutators_normalized(self):
        exceptions_to_inject = (
            ValueError("bad value"),
            KeyError("missing handle"),
            AttributeError("missing attr"),
            ctypes.ArgumentError("ctypes arg error"),
            self._FakePyWinError(5, "SetWindowPos", "Access is denied"),
        )
        for exc in exceptions_to_inject:
            op_builders = (
                ("set_foreground_window", "FOCUS_WINDOW", lambda wr: WindowFocusAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr)),
                ("minimize_window", "MINIMIZE_WINDOW", lambda wr: WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)),
                ("maximize_window", "MAXIMIZE_WINDOW", lambda wr: WindowMaximizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)),
                ("restore_window", "RESTORE_WINDOW", lambda wr: WindowRestoreAction("Minimized Doc - WordPad", match_mode="title", window_resolver=wr)),
                ("close_window", "CLOSE_WINDOW", lambda wr: WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=wr)),
                ("move_window", "MOVE_WINDOW", lambda wr: WindowMoveAction("Untitled - Notepad", match_mode="title", x=50, y=50, window_resolver=wr)),
                ("resize_window", "RESIZE_WINDOW", lambda wr: WindowResizeAction("Untitled - Notepad", match_mode="title", width=900, height=700, window_resolver=wr)),
            )
            for op_name, goal, builder in op_builders:
                with self.subTest(op=op_name, exc=type(exc).__name__):
                    wr = _FaultyWindowResolver()
                    ee = _make_all_perm_engine(wr)
                    act = builder(wr)
                    wr.injected_errors[op_name] = exc
                    with patch.dict(os.environ, _clean_env(), clear=True):
                        res = ee.execute_plan(Plan(Intent(goal), [act]))
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(len(res.action_results), 1)
                    self.assertEqual(res.action_results[0]["data"].get("exception_class"), type(exc).__name__)
                    self.assertEqual(len([c for c in wr.mutating_calls if c[0] == op_name]), 1)

    def test_multi_action_partial_failure_preserves_prior_step_and_keyboard_interrupt_propagates(self):
        wr = _FaultyWindowResolver()
        ee = _make_all_perm_engine(wr)
        step1 = WindowFocusAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr)
        step2 = WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
        wr.injected_errors["minimize_window"] = ValueError("unexpected win32 state")

        with patch.dict(os.environ, _clean_env(), clear=True):
            res = ee.execute_plan(Plan(Intent("CHAIN_WINDOW"), [step1, step2]))
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(len(res.action_results), 2)
        self.assertTrue(res.action_results[0]["success"])
        self.assertFalse(res.action_results[1]["success"])
        self.assertEqual(len(res.observations), 1)
        self.assertEqual(len(res.verification_results), 1)
        self.assertIsNotNone(res.trace_id)

        # Control signal KeyboardInterrupt (BaseException) MUST NOT be swallowed
        wr_ki = _FaultyWindowResolver()
        ee_ki = _make_all_perm_engine(wr_ki)
        wr_ki.injected_errors["minimize_window"] = KeyboardInterrupt()
        with patch.dict(os.environ, _clean_env(), clear=True):
            with self.assertRaises(KeyboardInterrupt):
                ee_ki.execute_plan(Plan(Intent("MINIMIZE_WINDOW"), [WindowMinimizeAction("Untitled - Notepad", match_mode="title", window_resolver=wr_ki)]))


class TestM6318MockSubclassIsolation(unittest.TestCase):
    """MEDIUM: Inheritance-aware Mock and MagicMock subclass rejection under default and opt-in modes."""

    def test_mock_subclasses_rejected_even_when_allow_test_doubles_enabled(self):
        class SubMock(MagicMock):
            pass

        class SubMockLevel2(SubMock):
            pass

        class SubPlainMock(Mock):
            pass

        ee = ExecutionEngine(observer=MagicMock(), verifier=Verifier(), allow_test_doubles=True)
        for cls in (SubMock, SubMockLevel2, SubPlainMock, NonCallableMock):
            with self.subTest(mock_cls=cls.__name__):
                m = cls()
                m.name = "AppLaunch"
                m.parameters = {"app_name": "notepad"}
                m.risk_level = RiskLevel.LOW
                m.is_destructive = False
                res = ee.execute_plan(Plan(Intent("OPEN_APP"), [m]))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                m.validate.assert_not_called()
                m.execute.assert_not_called()

        # Mock nested inside parameters is also rejected even for exact MagicMock + opt-in
        nested_mock_action = MagicMock()
        nested_mock_action.name = "AppLaunch"
        nested_mock_action.parameters = {"app_name": MagicMock()}
        nested_mock_action.risk_level = RiskLevel.LOW
        nested_mock_action.is_destructive = False
        res_nested = ee.execute_plan(Plan(Intent("OPEN_APP"), [nested_mock_action]))
        self.assertEqual(res_nested.status, ExecutionStatus.FAILED)
        nested_mock_action.validate.assert_not_called()


class TestM6318ExecutablePathAndIdentity(unittest.TestCase):
    """MEDIUM: Browser executable trusted roots, NTFS ADS rejection, UWP grammar, and builtin resolution."""

    @patch("executor.subprocess.Popen")
    def test_execute_website_enforces_trusted_roots_and_ads_on_browser_path(self, mock_popen):
        executor = Executor()
        for bad_browser in (
            r"C:\Temp\evil.exe",
            r"C:\Users\victim\Downloads\fake_browser.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe:stream",
            "evil_browser.exe",
        ):
            with self.subTest(browser=bad_browser):
                ok, msg = executor.execute_website("https://example.org", bad_browser)
                self.assertFalse(ok)
                self.assertIn("Execution blocked", msg)
        mock_popen.assert_not_called()

        # Configurable trusted roots allow controlled fixture paths cleanly
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_browser = os.path.join(tmpdir, "custom_browser.exe")
            with open(custom_browser, "wb") as f:
                f.write(b"MZ")
            ex_custom = Executor(trusted_roots=(tmpdir,))
            ok_c, msg_c = ex_custom.execute_website("https://example.org", custom_browser)
            self.assertTrue(ok_c, msg_c)
            mock_popen.assert_called_once()

    @patch("executor.subprocess.Popen")
    def test_ntfs_ads_and_malformed_uwp_rejected_everywhere(self, mock_popen):
        executor = Executor()
        resolver = AppResolver(
            trusted_roots=(),
            app_index={},
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )

        for ads_path in (
            r"C:\Windows\System32\cmd.exe:hidden",
            r"C:\Program Files\App\tool.exe:ads",
            r"C:\Windows\System32\notepad.exe%3astream",
        ):
            with self.subTest(ads=ads_path):
                ok, _ = executor.execute_app(ads_path)
                self.assertFalse(ok)
                self.assertIsNone(resolver.resolve(ads_path))

        for bad_uwp in (
            "uwp:pkg!App & calc",
            "uwp:pkg!App;whoami",
            "uwp:pkg!App|calc",
            r"uwp:..\evil!App",
            "uwp:pkg name!App",
        ):
            with self.subTest(uwp=bad_uwp):
                ok, _ = executor.execute_app(bad_uwp)
                self.assertFalse(ok)
                self.assertIsNone(resolver.resolve(bad_uwp))
                self.assertFalse(is_valid_uwp_app_id(bad_uwp[4:]))

        mock_popen.assert_not_called()

        # Legitimate UWP still succeeds
        ok_uwp, _ = executor.execute_app("uwp:Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
        self.assertTrue(ok_uwp)

    def test_app_resolver_builtin_fails_closed_instead_of_unverified_bare_fallback(self):
        resolver = AppResolver(
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        with patch.object(resolver, "_check_execution_alias", return_value=None), \
             patch("app_resolver.shutil.which", return_value=None), \
             patch("app_resolver.os.path.isfile", return_value=False):
            # Must NOT fall back to unverified bare 'mspaint.exe' / 'wordpad' / 'regedit.exe'
            self.assertIsNone(resolver._resolve_builtin("notepad"))
            self.assertIsNone(resolver._resolve_builtin("regedit"))

        with patch.object(resolver, "_check_execution_alias", return_value=None), \
             patch("app_resolver.shutil.which", return_value=None):
            res_win = resolver._resolve_builtin("notepad")
            if res_win is not None:
                self.assertTrue(os.path.isabs(res_win))
                self.assertNotEqual(res_win.lower(), "notepad.exe")

        with patch("app_resolver.shutil.which", return_value=r"C:\Windows\System32\notepad.exe"):
            resolved = resolver._resolve_builtin("notepad")
            self.assertIsNotNone(resolved)
            self.assertTrue(os.path.isabs(resolved))
            self.assertEqual(os.path.normcase(resolved), os.path.normcase(r"C:\Windows\System32\notepad.exe"))


if __name__ == "__main__":
    unittest.main()
