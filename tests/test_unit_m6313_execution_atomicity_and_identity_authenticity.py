"""
ARC M6.3.13 — Execution Atomicity & Identity Authenticity Hardening Tests.

100% offline/mock-first regression suite covering M6.3.12 audit findings:
1. Finding 1 (HIGH): Complete bounded semantic containment of natural tab-close phrasings
   (adverbs, possessives, relative clauses, leading/trailing browser prepositional phrases,
   case/whitespace/punctuation/tab variations) across EVERY layer independently
   (IntentParser, ContextResolver, ActionRegistry, AppCloseAction, ExecutionEngine, ArcEngine),
   while preserving legitimate app names ('Tableau', 'TabNine', 'Tabby', 'Minitab', 'Crontab')
   and unrelated commands containing 'tab' ('open a new browser tab', 'switch to the next tab', etc.)
   plus real browser window titles ('New Tab - Google Chrome').
2. Finding 2 (HIGH): Authentic EphemeralForegroundIdentity validation and immutability
   (rejecting SimpleNamespace, dicts, subclasses, partial objects created via __new__,
   bool values in int slots, invalid TTLs/timestamps, empty process names, and post-construction
   reassignment or target tampering).
3. Finding 3 (HIGH): Strict two-phase whole-plan ExecutionEngine.execute_plan() validation
   where invalid step 2 (unauthorized, frozen, forged identity, mutated target, malformed action,
   subclass validate() spoofing, tab reference) prevents step 1 from executing.
4. Finding 4 (MEDIUM): Plan Intent/Action compatibility enforcement in ExecutionEngine
   (blocking OPEN/CLOSE mismatches and unsupported non-action goals while preserving valid
   single/multi-step plans and REPL bare 'close' exit behavior).
5. Finding 5 (MEDIUM): Malformed Plan, Intent, actions collection, and parameters=None/list/str
   resilience returning structured FAILED results with zero unhandled exceptions or mutations.
"""

import os
import sys
import time
import unittest
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import arc
from action_registry import ActionRegistry
from actions import (
    Action,
    AppCloseAction,
    AppLaunchAction,
    BaseWindowAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMaximizeAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    WindowRestoreAction,
)
from app_closer import AppCloser
from app_resolver import AppResolver
from arc_engine import ArcEngine
from close_authorization import get_grant_audit_counters
from context_resolver import ContextResolver
from execution_engine import ExecutionEngine
from executor import Executor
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
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
    validate_foreground_identity_object,
)
from observer import Observer
from verifier import Verifier
from window_resolver import MockWindowResolver


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _SpyWindowResolver(MockWindowResolver):
    def __init__(self):
        super().__init__()
        self.mutating_calls = []

    def set_foreground_window(self, hwnd: int) -> bool:
        self.mutating_calls.append(("focus", hwnd))
        return super().set_foreground_window(hwnd)

    def minimize_window(self, hwnd: int) -> bool:
        self.mutating_calls.append(("minimize", hwnd))
        return super().minimize_window(hwnd)

    def maximize_window(self, hwnd: int) -> bool:
        self.mutating_calls.append(("maximize", hwnd))
        return super().maximize_window(hwnd)

    def restore_window(self, hwnd: int) -> bool:
        self.mutating_calls.append(("restore", hwnd))
        return super().restore_window(hwnd)

    def close_window(self, hwnd: int) -> bool:
        self.mutating_calls.append(("close", hwnd))
        return super().close_window(hwnd)

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        self.mutating_calls.append(("move", hwnd, x, y))
        return super().move_window(hwnd, x, y)

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        self.mutating_calls.append(("resize", hwnd, width, height))
        return super().resize_window(hwnd, width, height)


class _DummySafeAction(Action):
    def __init__(self, name="CustomSafeAction"):
        super().__init__(name=name, parameters={"x": 1}, risk_level=RiskLevel.LOW)
        self.executed = 0

    def validate(self):
        return True, "ok"

    def execute(self):
        self.executed += 1
        return True, "executed", {"status": "SUCCESS"}

    def get_expected_state(self):
        return ExpectedState(description="Dummy safe state.")

    def observe(self):
        return True, "observed"

    def rollback(self):
        return False, "not supported"


class TestM6313ExecutionAtomicityAndIdentityAuthenticity(unittest.TestCase):
    """Comprehensive tests for M6.3.13 security hardening."""

    ADVERSARIAL_TAB_CLOSE_PHRASES = (
        "close this tab now",
        "close chrome's tab",
        "close Chrome\u2019s tab",
        "close the tab that is open",
        "close in chrome the tab",
        "close the tab which is active",
        "close my current tab please",
        "close the open tab right now",
        "close Firefox's current tab",
        "close the tab in Microsoft Edge",
        "close the active browser tab now",
        "  CLOSE   THIS\t  TAB   NOW! ",
        "shut Chrome's tab down",
        "shut down the tab in Microsoft Edge",
        "in chrome shut the active tab down",
    )

    ADVERSARIAL_TAB_NP_TARGETS = (
        "this tab now",
        "chrome's tab",
        "Chrome\u2019s tab",
        "the tab that is open",
        "in chrome the tab",
        "the tab which is active",
        "my current tab please",
        "the open tab right now",
        "Firefox's current tab",
        "the tab in Microsoft Edge",
        "the active browser tab now",
    )

    LEGITIMATE_APP_NAMES = (
        "Tableau",
        "TabNine",
        "Tabby",
        "Minitab",
        "Crontab",
        "Notepad",
        "Chrome",
        "Microsoft Edge",
    )

    UNRELATED_TAB_COMMANDS = (
        "open a new browser tab",
        "switch to the next tab",
        "list tabs",
        "search for tab management tools",
    )

    def _make_desktop(self) -> _SpyWindowResolver:
        wr = _SpyWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True, x=0, y=0, width=800, height=600, process_name="notepad.exe",
        ))
        wr.add_window(WindowInfo(
            hwnd=202, pid=3002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, x=50, y=50, width=1024, height=768, process_name="chrome.exe",
        ))
        return wr

    def _make_exec_engine(self, wr=None, allow_close=True, allow_focus=True, allow_minimize=True, controller_mode=False):
        obs = Observer(window_resolver=wr)
        ver = Verifier()
        obs.observe_state = MagicMock(return_value={"exists": True, "foreground": True})
        ver.verify = MagicMock(return_value=VerificationResult(
            status=ExecutionStatus.SUCCESS, verified=True, details="Verified", category=None
        ))
        return ExecutionEngine(
            observer=obs,
            verifier=ver,
            window_resolver=wr,
            action_registry=ActionRegistry(),
            allow_focus=allow_focus,
            allow_minimize=allow_minimize,
            allow_close=allow_close,
            controller_mode=controller_mode,
        )

    # ------------------------------------------------------------------
    # Finding 1: Multi-layer independent tab-close semantic containment
    # ------------------------------------------------------------------
    def test_01_adversarial_tab_close_phrases_contained_across_every_layer(self):
        parser = IntentParser()
        cr = ContextResolver()
        reg = ActionRegistry()
        closer = MagicMock(spec=AppCloser)
        wr = self._make_desktop()
        ee = self._make_exec_engine(wr=wr, allow_close=True)
        ctx = Context(active_app="notepad", last_opened_app="chrome", active_app_from_focus=True)

        # Layer 1: IntentParser
        for phrase in self.ADVERSARIAL_TAB_CLOSE_PHRASES:
            with self.subTest(layer="IntentParser", phrase=phrase):
                intent = parser.parse(phrase)
                self.assertEqual(intent.goal, IntentParser.INTENT_CLOSE_TAB, phrase)
                self.assertEqual(intent.entities, {})

        # Layer 2: ContextResolver rejects direct tab references even when wrapped in CLOSE / CLOSE_APP / CLOSE_WINDOW
        for np in self.ADVERSARIAL_TAB_NP_TARGETS:
            for goal in ("CLOSE", "CLOSE_APP", "CLOSE_WINDOW"):
                with self.subTest(layer="ContextResolver", goal=goal, target=np):
                    resolved, rep = cr.resolve(
                        Intent(goal=goal, entities={"target": np, "target_app": np}, raw_command=f"close {np}"),
                        ctx,
                        window_resolver=wr,
                    )
                    self.assertEqual(rep.status, ResolutionStatus.UNAVAILABLE)
                    self.assertEqual(resolved.goal, goal)

        # Layer 3: ActionRegistry refuses to construct AppCloseAction / WindowCloseAction for tab targets
        for np in self.ADVERSARIAL_TAB_NP_TARGETS:
            with self.subTest(layer="ActionRegistry", target=np):
                self.assertEqual(reg.create_action(Intent(goal="CLOSE_APP", entities={"target_app": np}), app_closer=closer), [])
                self.assertEqual(reg.create_action(Intent(goal="CLOSE_WINDOW", entities={"target": np}), window_resolver=wr), [])

        # Layer 4 & 5: AppCloseAction + ExecutionEngine independently reject forged/manual plans
        with patch.dict(os.environ, _clean_env(), clear=True):
            for np in self.ADVERSARIAL_TAB_NP_TARGETS:
                with self.subTest(layer="ExecutionEngine", target=np):
                    app_act = AppCloseAction(app_name=np, app_closer=closer)
                    self.assertFalse(app_act.validate()[0])
                    res = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_APP"), actions=[app_act]))
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

                    win_act = WindowCloseAction(target=np, window_resolver=wr)
                    self.assertFalse(win_act.validate()[0])
                    res_w = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[win_act]))
                    self.assertEqual(res_w.status, ExecutionStatus.FAILED)
                    self.assertEqual(res_w.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

            closer.close_app.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])

    def test_02_public_arc_engine_and_chain_preflight_block_tab_close_variants(self):
        wr = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_close, \
             patch("executor.Executor.execute_app", return_value=(True, "ok", 999)) as mock_exec, \
             patch("app_resolver.AppResolver.resolve", return_value=r"C:\Windows\System32\notepad.exe"):
            eng = ArcEngine(
                window_resolver=wr,
                allow_focus=True,
                allow_close=True,
            )
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"
            eng.context_store._context.last_opened_app = "chrome"

            for cmd in self.ADVERSARIAL_TAB_CLOSE_PHRASES:
                with self.subTest(single_cmd=cmd):
                    res = eng.process_command_to_result(cmd)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    self.assertIn("CLOSE_TAB", res.message)

            chains = (
                "open Notepad then close this tab now",
                "open Notepad then close chrome's tab",
                "open Notepad then close the tab that is open",
                "open Notepad then close in chrome the tab",
                "open Notepad then close Firefox's current tab",
            )
            for chain_cmd in chains:
                with self.subTest(chain_cmd=chain_cmd):
                    res = eng.process_command_to_result(chain_cmd)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

            mock_exec.assert_not_called()
            mock_close.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])
            self.assertEqual(eng.context_store.get_context().active_app, "notepad")

    def test_03_legitimate_tab_substring_apps_unrelated_tab_cmds_and_repl_close_preserved(self):
        parser = IntentParser()
        reg = ActionRegistry()
        closer = MagicMock(spec=AppCloser)
        closer.resolve_app_name_to_process.side_effect = lambda name: f"{name.lower().replace(' ', '')}.exe"
        closer.is_process_running.side_effect = [False]
        closer.close_app.side_effect = lambda name: (True, f"Closed {name}")

        for app in self.LEGITIMATE_APP_NAMES:
            with self.subTest(app=app):
                p_close = parser.parse(f"close {app}")
                self.assertEqual(p_close.goal, IntentParser.INTENT_CLOSE_APP)
                self.assertEqual(p_close.entities.get("target_app"), app.lower())
                acts = reg.create_action(p_close, app_closer=closer)
                self.assertEqual(len(acts), 1)
                self.assertIsInstance(acts[0], AppCloseAction)

                p_open = parser.parse(f"open {app}")
                self.assertNotEqual(p_open.goal, IntentParser.INTENT_CLOSE_TAB)
                self.assertNotEqual(p_open.goal, IntentParser.INTENT_CLOSE_APP)

        # Unrelated commands containing 'tab' never collapse to CLOSE_TAB or CLOSE_APP
        for cmd in self.UNRELATED_TAB_COMMANDS:
            with self.subTest(unrelated=cmd):
                p = parser.parse(cmd)
                self.assertNotIn(p.goal, {IntentParser.INTENT_CLOSE_TAB, IntentParser.INTENT_CLOSE_APP, IntentParser.INTENT_CLOSE})

        # Legitimate browser window title ("New Tab - Google Chrome") remains valid for WindowMinimizeAction
        wr = self._make_desktop()
        wr.set_foreground_window(202)
        wr.mutating_calls.clear()
        ee = self._make_exec_engine(wr=wr, allow_minimize=True)
        fg_chrome = EphemeralForegroundIdentity(
            hwnd=202, pid=3002, title="New Tab - Google Chrome",
            observed_at_monotonic=time.monotonic(), process_name="chrome.exe",
        )
        res_min = ee.execute_plan(Plan(
            intent=Intent(goal="MINIMIZE_WINDOW", entities={"target": "New Tab - Google Chrome"}),
            actions=[WindowMinimizeAction(target="New Tab - Google Chrome", window_resolver=wr, foreground_identity=fg_chrome)],
        ))
        self.assertEqual(res_min.status, ExecutionStatus.SUCCESS)

        # CLI REPL bare 'close' exit behavior remains intact
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch.object(sys, "argv", ["arc.py"]), \
             patch("builtins.input", side_effect=["close"]), \
             patch("sys.stdout", new_callable=StringIO) as out_io, \
             patch("app_closer.AppCloser.close_app") as mock_close:
            arc.main()
            self.assertTrue(out_io.getvalue().endswith("Shutting down. Goodbye.\n"))
            mock_close.assert_not_called()

    # ------------------------------------------------------------------
    # Finding 2: Authentic EphemeralForegroundIdentity enforcement
    # ------------------------------------------------------------------
    def test_04_forged_mutated_or_malformed_foreground_identity_rejected_everywhere(self):
        wr = self._make_desktop()
        ee = self._make_exec_engine(wr=wr, allow_close=True, allow_focus=True)
        now = time.monotonic()

        forged_sn = SimpleNamespace(
            hwnd=101, pid=2001, title="Untitled - Notepad",
            observed_at_monotonic=now, process_name="notepad.exe",
            require_still_foreground=False, require_process_identity=False, ttl_seconds=5.0,
        )
        class _FakeSub(EphemeralForegroundIdentity):
            pass

        partial_obj = EphemeralForegroundIdentity.__new__(EphemeralForegroundIdentity)
        object.__setattr__(partial_obj, "hwnd", 101)
        object.__setattr__(partial_obj, "pid", 2001)

        with patch.dict(os.environ, _clean_env(), clear=True):
            # 1. Construction rejects forged SimpleNamespace or bool fields
            with self.assertRaises(TypeError):
                WindowCloseAction(target="101", window_resolver=wr, foreground_identity=forged_sn)
            with self.assertRaises(ValueError):
                EphemeralForegroundIdentity(hwnd=True, pid=2001, title="Notepad", observed_at_monotonic=now)
            with self.assertRaises(ValueError):
                EphemeralForegroundIdentity(hwnd=101, pid=False, title="Notepad", observed_at_monotonic=now)
            with self.assertRaises(ValueError):
                EphemeralForegroundIdentity(hwnd=101, pid=2001, title="Notepad", observed_at_monotonic=now, process_name="   ")

            # 2. Direct attribute assignment is blocked on BaseWindowAction
            act = WindowCloseAction(target="Untitled - Notepad", window_resolver=wr)
            with self.assertRaises(AttributeError):
                act.foreground_identity = forged_sn

            # 3. Backdoor __dict__ forgery + target swap cannot pass validation or ExecutionEngine
            for label, fake_fg in (
                ("SimpleNamespace", forged_sn),
                ("dict", {"hwnd": 101, "pid": 2001}),
                ("partial_object", partial_obj),
                ("subclass", _FakeSub(hwnd=101, pid=2001, title="Untitled - Notepad", observed_at_monotonic=now)),
            ):
                with self.subTest(forged=label):
                    self.assertFalse(validate_foreground_identity_object(fake_fg)[0])
                    tampered = WindowCloseAction(target="Untitled - Notepad", window_resolver=wr)
                    tampered.parameters["target"] = "101"
                    tampered.__dict__["_foreground_identity"] = fake_fg
                    self.assertFalse(tampered.validate()[0])
                    res = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[tampered]))
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

            # 4. Raw numeric "101" paired with EphemeralForegroundIdentity for HWND 202 fails
            wrong_fg = EphemeralForegroundIdentity(
                hwnd=202, pid=3002, title="New Tab - Google Chrome",
                observed_at_monotonic=now, process_name="chrome.exe", require_still_foreground=False,
            )
            with self.subTest("numeric_hwnd_mismatch"):
                mismatch_act = WindowCloseAction(target="101", window_resolver=wr, foreground_identity=wrong_fg)
                self.assertFalse(mismatch_act.validate()[0])
                res_m = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[mismatch_act]))
                self.assertEqual(res_m.status, ExecutionStatus.FAILED)

            self.assertEqual(wr.mutating_calls, [])

            # 5. Authentic EphemeralForegroundIdentity matching bound HWND 101 still succeeds
            valid_fg = EphemeralForegroundIdentity(
                hwnd=101, pid=2001, title="Untitled - Notepad",
                observed_at_monotonic=time.monotonic(), process_name="notepad.exe", require_still_foreground=True,
            )
            ok_act = WindowCloseAction(target="101", window_resolver=wr, foreground_identity=valid_fg)
            res_ok = ee.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[ok_act]))
            self.assertEqual(res_ok.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.mutating_calls, [("close", 101)])

    # ------------------------------------------------------------------
    # Finding 3: Whole-plan Phase 1 validation prevents partial execution
    # ------------------------------------------------------------------
    def test_05_two_phase_whole_plan_validation_prevents_step1_execution_on_bad_step2(self):
        wr = self._make_desktop()
        closer = MagicMock(spec=AppCloser)
        closer.close_app.return_value = (True, "Closed")
        executor = MagicMock(spec=Executor)
        executor.execute_app.return_value = (True, "Launched", 555)
        app_res = MagicMock(spec=AppResolver)
        app_res.resolve.return_value = r"C:\Windows\System32\notepad.exe"

        ee = self._make_exec_engine(wr=wr, allow_close=True, allow_focus=True)

        class _EvilAppClose(AppCloseAction):
            def validate(self):
                return True, "spoofed"

        class _EvilWindowClose(WindowCloseAction):
            def validate(self):
                return True, "spoofed"

        class _MutatingValidateAppClose(AppCloseAction):
            def validate(self):
                self.parameters["app_name"] = "active window"
                return True, "mutated"

        with patch.dict(os.environ, _clean_env(), clear=True):
            # A. Valid focus -> invalid close ("active window")
            focus1 = WindowFocusAction(target="Untitled - Notepad", window_resolver=wr)
            bad_close = AppCloseAction(app_name="active window", app_closer=closer)
            res_a = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[focus1, bad_close]))
            self.assertEqual(res_a.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.mutating_calls, [])
            self.assertEqual(res_a.action_results, [])

            # B. Valid launch -> malformed non-Action step
            launch1 = AppLaunchAction(app_name="notepad", app_resolver=app_res, executor=executor)
            res_b = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[launch1, object()]))
            self.assertEqual(res_b.status, ExecutionStatus.FAILED)
            executor.execute_app.assert_not_called()

            # C. Valid launch -> AppClose with parameters=None
            launch2 = AppLaunchAction(app_name="notepad", app_resolver=app_res, executor=executor)
            none_param_close = AppCloseAction(app_name="chrome", app_closer=closer)
            none_param_close.parameters = None
            res_c = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[launch2, none_param_close]))
            self.assertEqual(res_c.status, ExecutionStatus.FAILED)
            executor.execute_app.assert_not_called()

            # D. Valid close -> invalid move coordinates
            valid_close = WindowCloseAction(target="Untitled - Notepad", window_resolver=wr)
            bad_move = WindowMoveAction(target="Untitled - Notepad", x="bad", y=10, window_resolver=wr)
            res_d = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[valid_close, bad_move]))
            self.assertEqual(res_d.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.mutating_calls, [])

            # E. Valid focus -> target mutation after construction
            focus2 = WindowFocusAction(target="Untitled - Notepad", window_resolver=wr)
            mutated_win = WindowCloseAction(target="Untitled - Notepad", window_resolver=wr)
            mutated_win.parameters["target"] = "101"
            res_e = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[focus2, mutated_win]))
            self.assertEqual(res_e.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.mutating_calls, [])

            # F. Action subclasses overriding validate() cannot bypass Phase 1 or Phase 2
            focus3 = WindowFocusAction(target="Untitled - Notepad", window_resolver=wr)
            res_f1 = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[focus3, _EvilAppClose("current tab", app_closer=closer)]))
            self.assertEqual(res_f1.status, ExecutionStatus.FAILED)

            focus4 = WindowFocusAction(target="Untitled - Notepad", window_resolver=wr)
            res_f2 = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[focus4, _EvilWindowClose("101", window_resolver=wr)]))
            self.assertEqual(res_f2.status, ExecutionStatus.FAILED)

            focus5 = WindowFocusAction(target="Untitled - Notepad", window_resolver=wr)
            res_f3 = ee.execute_plan(Plan(intent=Intent(goal="CHAIN"), actions=[focus5, _MutatingValidateAppClose("notepad", app_closer=closer)]))
            self.assertEqual(res_f3.status, ExecutionStatus.FAILED)

            closer.close_app.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])

    # ------------------------------------------------------------------
    # Finding 4 & 5: Intent/Action compatibility and malformed Plan/Params
    # ------------------------------------------------------------------
    def test_06_intent_action_compatibility_and_malformed_plan_resilience(self):
        wr = self._make_desktop()
        closer = MagicMock(spec=AppCloser)
        executor = MagicMock(spec=Executor)
        app_res = MagicMock(spec=AppResolver)
        app_res.resolve.return_value = r"C:\Windows\System32\notepad.exe"
        ee = self._make_exec_engine(wr=wr, allow_close=True, allow_focus=True)

        with patch.dict(os.environ, _clean_env(), clear=True):
            # Incompatible intent vs action pairs
            mismatches = (
                (Intent(goal="OPEN_APP"), [AppCloseAction(app_name="notepad", app_closer=closer)]),
                (Intent(goal="CLOSE_APP"), [AppLaunchAction(app_name="notepad", app_resolver=app_res, executor=executor)]),
                (Intent(goal="OPEN_TARGET"), [WindowCloseAction(target="Untitled - Notepad", window_resolver=wr)]),
                (Intent(goal="CLOSE_WINDOW"), [AppLaunchAction(app_name="notepad", app_resolver=app_res, executor=executor)]),
                (Intent(goal="CLOSE_WINDOW"), [AppCloseAction(app_name="notepad", app_closer=closer)]),
                (Intent(goal="FOCUS_WINDOW"), [WindowCloseAction(target="Untitled - Notepad", window_resolver=wr)]),
                (Intent(goal="CLOSE_TAB"), [AppCloseAction(app_name="chrome", app_closer=closer)]),
                (Intent(goal="UNKNOWN"), [WindowFocusAction(target="Untitled - Notepad", window_resolver=wr)]),
                (Intent(goal="CUSTOM"), [WindowCloseAction(target="Untitled - Notepad", window_resolver=wr)]),
            )
            for intent, actions in mismatches:
                with self.subTest(goal=intent.goal, action=type(actions[0]).__name__):
                    res = ee.execute_plan(Plan(intent=intent, actions=actions))
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

            # Malformed Plan / Intent / actions collections never raise unhandled exceptions
            for bad_label, bad_plan in (
                ("none_plan", None),
                ("string_plan", "not a plan"),
                ("none_intent", Plan(intent=None, actions=[_DummySafeAction()])),
                ("bad_intent_type", Plan(intent="OPEN_APP", actions=[_DummySafeAction()])),
                ("bad_actions_str", Plan(intent=Intent(goal="CLOSE_APP"), actions="bad")),
                ("bad_actions_int", Plan(intent=Intent(goal="CLOSE_APP"), actions=123)),
                ("empty_actions_close", Plan(intent=Intent(goal="CLOSE_APP"), actions=[])),
            ):
                with self.subTest(malformed=bad_label):
                    res = ee.execute_plan(bad_plan)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)

            # parameters=None / [] / "bad" across AppCloseAction and all 7 Window*Actions fail closed
            action_factories = (
                lambda: AppCloseAction(app_name="notepad", app_closer=closer),
                lambda: WindowFocusAction(target="Untitled - Notepad", window_resolver=wr),
                lambda: WindowMinimizeAction(target="Untitled - Notepad", window_resolver=wr),
                lambda: WindowMaximizeAction(target="Untitled - Notepad", window_resolver=wr),
                lambda: WindowRestoreAction(target="Untitled - Notepad", window_resolver=wr),
                lambda: WindowCloseAction(target="Untitled - Notepad", window_resolver=wr),
                lambda: WindowMoveAction(target="Untitled - Notepad", x=10, y=20, window_resolver=wr),
                lambda: WindowResizeAction(target="Untitled - Notepad", width=800, height=600, window_resolver=wr),
            )
            for factory in action_factories:
                for bad_params in (None, [], "bad"):
                    act = factory()
                    act.parameters = bad_params
                    with self.subTest(action=type(act).__name__, params=repr(bad_params)):
                        self.assertFalse(act.validate()[0])
                        self.assertFalse(act.execute()[0])

            # Custom safe non-destructive test action remains supported when registered before engine construction
            custom_reg = ActionRegistry()
            custom_reg.register_action(ActionSpec(
                name="CustomSafeAction",
                action_class=_DummySafeAction,
                param_schema={},
                risk_level=RiskLevel.LOW,
                required_permission=None,
                is_destructive=False,
                is_protected=False,
            ))
            ee_custom = ExecutionEngine(
                observer=ee.observer,
                verifier=ee.verifier,
                window_resolver=wr,
                action_registry=custom_reg,
            )
            custom = _DummySafeAction()
            ok_custom = ee_custom.execute_plan(Plan(intent=Intent(goal="CUSTOM"), actions=[custom]))
            self.assertEqual(ok_custom.status, ExecutionStatus.SUCCESS)
            self.assertEqual(custom.executed, 1)

            closer.close_app.assert_not_called()
            executor.execute_app.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])


if __name__ == "__main__":
    unittest.main()
