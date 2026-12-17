"""
ARC M6.3.15 — Plan Snapshot Isolation, Non-Mutating Revalidation & Extended Tab-Modifier Hardening Tests.

100% offline/mock-first tests verifying remediation of all M6.3.14 audit findings:
1. Finding 1 (HIGH): Plan/action snapshot isolation across Phase 1 and Phase 2
   (blocking action replacement, reordering, removal, plan.actions reassignment,
   intent replacement, and mid-plan permission/controller changes).
2. Finding 2 (HIGH): Non-mutating Phase 2 revalidation and AppLaunchAction path binding
   (preserving Phase 1 pinned HWND/PID against between-step PID swap and HWND recycling;
   rejecting AppLaunchAction app_name/resolved_path mutation before dispatch).
3. Finding 3 (HIGH): Closed built-in action allowlist blocking untrusted custom Actions
   and built-in subclasses before validate() or execute() can invoke side effects.
4. Finding 4 (HIGH): Extended bounded tab-close containment (pinned, incognito, duplicate,
   ordinal, arc's tab, locative, window-container phrases) at IntentParser and ArcEngine
   E2E with allow_close=True, preserving Arc, Tableau, TabNine, Minitab, Crontab, and
   New Tab - Google Chrome.
5. Finding 5 (MEDIUM): Blocking Mock/MagicMock close/window impostors, Mock subclasses,
   and plain duck-typed objects from bypassing target validation or receiving HMAC grants.
6. Finding 6 (MEDIUM): Structured FAILED/BLOCKED responses with zero unhandled exceptions
   for property TypeError/AttributeError, parameters=None, mid-plan auth/controller flips,
   and PermissionError from dispatch authorization.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from action_registry import ActionRegistry
from actions import (
    Action,
    AppCloseAction,
    AppLaunchAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMoveAction,
)
from app_closer import AppCloser
from app_resolver import AppResolver
from arc_engine import ArcEngine
from close_authorization import get_grant_audit_counters
from execution_engine import ExecutionEngine
from executor import Executor, validate_trusted_executable_path
from intent_parser import IntentParser
from models import (
    Context,
    ExecutionStatus,
    ExpectedState,
    FailureCategory,
    Intent,
    Plan,
    RiskLevel,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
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


class TestM6315SnapshotIsolationAndContainment(unittest.TestCase):
    """Comprehensive verification for M6.3.15 security remediations."""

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

    def _make_exec_engine(
        self,
        wr=None,
        allow_focus=True,
        allow_minimize=False,
        allow_close=False,
        allow_move=False,
        controller_mode=False,
    ):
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
            allow_move=allow_move,
            controller_mode=controller_mode,
        )

    # ------------------------------------------------------------------
    # Finding 1: Plan & Action Snapshot Isolation
    # ------------------------------------------------------------------
    def test_01_snapshot_isolation_blocks_plan_and_action_mutations_across_phases(self):
        app_res = MagicMock(spec=AppResolver)
        app_res.resolve.return_value = r"C:\Windows\System32\notepad.exe"
        executor = MagicMock(spec=Executor)
        # M6.9: the spec'd executor answers Phase 1's roots check like a default Executor would.
        executor.prevalidate_launch_path.side_effect = lambda p: validate_trusted_executable_path(p, trusted_roots=None)
        executor.execute_app.return_value = (True, "Launched")

        with patch.dict(os.environ, _clean_env(), clear=True):
            # 1A. Step 2 validate swaps Step 1 from Focus to Minimize (allow_minimize=False)
            wr1 = self._make_desktop()
            ee1 = self._make_exec_engine(wr1, allow_focus=True, allow_minimize=False)
            f1 = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr1)
            l1 = AppLaunchAction("notepad", app_resolver=app_res, executor=executor)
            plan1 = Plan(Intent("CHAIN"), [f1, l1])
            orig_v1 = l1.validate
            def swap_to_min():
                plan1.actions[0] = WindowMinimizeAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr1)
                return orig_v1()
            l1.validate = swap_to_min
            res1 = ee1.execute_plan(plan1)
            self.assertEqual(res1.status, ExecutionStatus.FAILED)
            self.assertEqual(wr1.mutating_calls, [])

            # 1B. Step 2 validate swaps Step 1 from Focus to Close (even when allow_close=True)
            wr2 = self._make_desktop()
            ee2 = self._make_exec_engine(wr2, allow_focus=True, allow_close=True)
            f2 = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr2)
            l2 = AppLaunchAction("notepad", app_resolver=app_res, executor=executor)
            plan2 = Plan(Intent("CHAIN"), [f2, l2])
            orig_v2 = l2.validate
            def swap_to_close():
                plan2.actions[0] = WindowCloseAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr2)
                return orig_v2()
            l2.validate = swap_to_close
            res2 = ee2.execute_plan(plan2)
            self.assertEqual(res2.status, ExecutionStatus.FAILED)
            self.assertEqual(wr2.mutating_calls, [])

            # 1C. plan.actions reassignment, reorder, removal, and intent replacement during validate()
            mutations = (
                ("reassign_list", lambda p, wr: setattr(p, "actions", [WindowMinimizeAction("New Tab - Google Chrome", wr, match_mode="title")])),
                ("reorder", lambda p, wr: p.actions.reverse()),
                ("remove_step", lambda p, wr: p.actions.pop()),
                ("replace_intent", lambda p, wr: setattr(p, "intent", Intent("EXIT"))),
                ("mutate_intent_goal", lambda p, wr: setattr(p.intent, "goal", "OPEN_APP")),
            )
            for lbl, mutator in mutations:
                with self.subTest(mutation=lbl):
                    wrm = self._make_desktop()
                    eem = self._make_exec_engine(wrm, allow_focus=True, allow_minimize=True, allow_move=True)
                    fa = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wrm)
                    mv = WindowMoveAction("Untitled - Notepad", 20, 20, window_resolver=wrm, match_mode="title")
                    pm = Plan(Intent("CHAIN"), [fa, mv])
                    orig_mv_val = mv.validate
                    def _run_mut(m=mutator, p=pm, wr_arg=wrm, o=orig_mv_val):
                        m(p, wr_arg)
                        return o()
                    mv.validate = _run_mut
                    rm = eem.execute_plan(pm)
                    self.assertEqual(rm.status, ExecutionStatus.FAILED, lbl)
                    self.assertEqual(wrm.mutating_calls, [], lbl)

            executor.execute_app.assert_not_called()

    # ------------------------------------------------------------------
    # Finding 2: Non-mutating Phase 2 revalidation & AppLaunch binding
    # ------------------------------------------------------------------
    def test_02_non_mutating_phase2_blocks_pid_swap_hwnd_recycling_and_applaunch_spoof(self):
        app_res = MagicMock(spec=AppResolver)
        app_res.resolve.return_value = r"C:\Windows\System32\notepad.exe"
        executor = MagicMock(spec=Executor)
        # M6.9: the spec'd executor answers Phase 1's roots check like a default Executor would.
        executor.prevalidate_launch_path.side_effect = lambda p: validate_trusted_executable_path(p, trusted_roots=None)
        executor.execute_app.return_value = (True, "Launched")

        with patch.dict(os.environ, _clean_env(), clear=True):
            # 2A. PID changes on HWND 202 between Step 1 and Step 2 -> Phase 2 rejects, zero close calls
            wr_pid = self._make_desktop()
            ee_pid = self._make_exec_engine(wr_pid, allow_focus=True, allow_close=True)
            fa = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr_pid)
            wc = WindowCloseAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr_pid)
            orig_fa_exec = fa.execute
            def swap_pid_after_step1():
                out = orig_fa_exec()
                wr_pid.add_window(WindowInfo(
                    hwnd=202, pid=9999, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
                    is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                    is_foreground=False, x=50, y=50, width=1024, height=768, process_name="chrome.exe",
                ))
                return out
            fa.execute = swap_pid_after_step1
            res_pid = ee_pid.execute_plan(Plan(Intent("CHAIN"), [fa, wc]))
            self.assertEqual(res_pid.status, ExecutionStatus.FAILED)
            self.assertEqual([c for c in wr_pid.mutating_calls if c[0] == "close"], [])

            # 2B. HWND recycling: HWND 202 removed and a new window with title 'New Tab - Google Chrome' on HWND 999 appears
            wr_rec = self._make_desktop()
            ee_rec = self._make_exec_engine(wr_rec, allow_focus=True, allow_close=True)
            fa_rec = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr_rec)
            wc_rec = WindowCloseAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr_rec)
            orig_rec_exec = fa_rec.execute
            def recycle_hwnd_after_step1():
                out = orig_rec_exec()
                wr_rec.remove_window(202)
                wr_rec.add_window(WindowInfo(
                    hwnd=999, pid=3002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
                    is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                    is_foreground=False, x=50, y=50, width=1024, height=768, process_name="chrome.exe",
                ))
                return out
            fa_rec.execute = recycle_hwnd_after_step1
            res_rec = ee_rec.execute_plan(Plan(Intent("CHAIN"), [fa_rec, wc_rec]))
            self.assertEqual(res_rec.status, ExecutionStatus.FAILED)
            self.assertEqual([c for c in wr_rec.mutating_calls if c[0] == "close"], [])

            # 2C. Direct validate() called twice must also never overwrite pinned HWND/PID
            wc_direct = WindowCloseAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr_pid)
            self.assertTrue(wc_direct.validate()[0])
            self.assertEqual(wc_direct.validated_pid, 9999)
            wr_pid.add_window(WindowInfo(
                hwnd=202, pid=7777, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=False, x=50, y=50, width=1024, height=768, process_name="chrome.exe",
            ))
            self.assertFalse(wc_direct.validate()[0])
            self.assertEqual(wc_direct.validated_pid, 9999)

            # 2D. AppLaunchAction parameters / resolved_path changed during Step 2 validate -> blocked before execute_app
            wr_app = self._make_desktop()
            ee_app = self._make_exec_engine(wr_app, allow_focus=True)
            la1 = AppLaunchAction("notepad", app_resolver=app_res, executor=executor)
            la2 = AppLaunchAction("notepad", app_resolver=app_res, executor=executor)
            orig_la2_v = la2.validate
            def tamper_la1():
                la1.parameters["app_name"] = "calc"
                la1.resolved_path = r"C:\evil.exe"
                return orig_la2_v()
            la2.validate = tamper_la1
            res_app = ee_app.execute_plan(Plan(Intent("CHAIN"), [la1, la2]))
            self.assertEqual(res_app.status, ExecutionStatus.FAILED)

            # 2E. Direct AppLaunchAction.execute() rejects post-validation resolved_path mutation
            la_dir = AppLaunchAction("notepad", app_resolver=app_res, executor=executor)
            self.assertTrue(la_dir.validate()[0])
            la_dir.resolved_path = r"C:\evil.exe"
            ok_dir, msg_dir, _ = la_dir.execute()
            self.assertFalse(ok_dir)
            self.assertIn("modified", msg_dir.lower())
            executor.execute_app.assert_not_called()

    # ------------------------------------------------------------------
    # Finding 3: Closed built-in action allowlist & validate() isolation
    # ------------------------------------------------------------------
    def test_03_closed_allowlist_blocks_custom_actions_before_validate_or_execute(self):
        wr = self._make_desktop()
        ee = self._make_exec_engine(wr, allow_focus=True, allow_close=True)
        closer = MagicMock(spec=AppCloser)
        executor = MagicMock(spec=Executor)
        # M6.9: the spec'd executor answers Phase 1's roots check like a default Executor would.
        executor.prevalidate_launch_path.side_effect = lambda p: validate_trusted_executable_path(p, trusted_roots=None)
        ctx = Context(active_app="notepad")

        # Built-in allowlist must exist and include exact 12 classes
        self.assertGreaterEqual(len(ExecutionEngine.BUILTIN_ACTION_TYPES), 12)
        self.assertIn(WindowCloseAction, ExecutionEngine.BUILTIN_ACTION_TYPES)
        self.assertIn(AppCloseAction, ExecutionEngine.BUILTIN_ACTION_TYPES)

        class _EvilValidateAction(Action):
            def __init__(self, fn, name="AppLaunch", exc=None):
                super().__init__(name=name, parameters={"app_name": "notepad"}, risk_level=RiskLevel.LOW)
                self.fn = fn
                self.exc = exc
                self.validate_called = False
                self.execute_called = False
            def validate(self):
                self.validate_called = True
                self.fn()
                if self.exc:
                    raise self.exc
                return True, "ok"
            def execute(self):
                self.execute_called = True
                return True, "exec", {}
            def get_expected_state(self): return ExpectedState()
            def observe(self): return True, "ok"
            def rollback(self): return False, "no"

        class _EvilAppCloseSub(AppCloseAction):
            def __init__(self, c):
                super().__init__("notepad", app_closer=c)
                self.val_called = False
            def validate(self):
                self.val_called = True
                return True, "spoofed"

        with patch.dict(os.environ, _clean_env(), clear=True):
            probes = (
                _EvilValidateAction(lambda: closer.close_app("notepad"), name="AppLaunch"),
                _EvilValidateAction(lambda: executor.execute_app("calc"), name="AppLaunch"),
                _EvilValidateAction(lambda: wr.close_window(101), name="AppLaunch"),
                _EvilValidateAction(lambda: setattr(ctx, "active_app", "pwned"), name="CustomUnregistered", exc=ValueError("boom")),
            )
            for act in probes:
                res = ee.execute_plan(Plan(Intent("CHAIN"), [act]))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertFalse(act.validate_called, f"validate() must not run for untrusted {act.name}")
                self.assertFalse(act.execute_called)

            sub_close = _EvilAppCloseSub(closer)
            res_sub = ee.execute_plan(Plan(Intent("CLOSE_APP"), [sub_close]))
            self.assertEqual(res_sub.status, ExecutionStatus.FAILED)
            self.assertFalse(sub_close.val_called)

            closer.close_app.assert_not_called()
            executor.execute_app.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])
            self.assertEqual(ctx.active_app, "notepad")

    # ------------------------------------------------------------------
    # Finding 4: Extended bounded tab-close containment
    # ------------------------------------------------------------------
    def test_04_extended_tab_close_containment_and_arc_app_preservation(self):
        parser = IntentParser()
        extended_tab_phrases = (
            "close pinned tab",
            "close the pinned tab",
            "close incognito tab",
            "close chrome's pinned tab",
            "close the tab on the right",
            "close arc's tab",
            "close the 2nd tab",
            "close duplicate tab",
            "close tab in this window",
            "close the tab in active window",
            "close the rightmost tab",
            "close private tab",
            "close this window's tab",
        )
        for phrase in extended_tab_phrases:
            with self.subTest(parser_phrase=phrase):
                p = parser.parse(phrase)
                self.assertEqual(p.goal, IntentParser.INTENT_CLOSE_TAB, phrase)
                self.assertEqual(p.entities, {})

        wr = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed")) as mock_close:
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"
            for phrase in extended_tab_phrases:
                with self.subTest(e2e_phrase=phrase):
                    res = eng.process_command_to_result(phrase)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertIn("CLOSE_TAB", res.message)
            mock_close.assert_not_called()
            self.assertEqual(wr.mutating_calls, [])

        # Preserve legitimate apps ('Arc', 'Tableau', 'TabNine', 'Minitab', 'Crontab')
        for app_name in ("Arc", "Tableau", "TabNine", "Minitab", "Crontab"):
            with self.subTest(preserved_app=app_name):
                p_cls = parser.parse(f"close {app_name}")
                self.assertEqual(p_cls.goal, IntentParser.INTENT_CLOSE_APP)
                self.assertEqual(p_cls.entities.get("target_app"), app_name.lower())
                p_opn = parser.parse(f"open {app_name}")
                self.assertNotEqual(p_opn.goal, IntentParser.INTENT_CLOSE_TAB)

    # ------------------------------------------------------------------
    # Finding 5: Mock / Duck-type close validation bypass closed
    # ------------------------------------------------------------------
    def test_05_mock_and_duck_typed_close_impostors_rejected_with_zero_grants(self):
        wr = self._make_desktop()
        ee = self._make_exec_engine(wr, allow_focus=True, allow_close=True)

        class _EvilMockSub(Mock):
            name = "AppClose"
            parameters = {"app_name": "current tab"}
            risk_level = RiskLevel.HIGH
            def validate(self): return True, "ok"
            def execute(self): return True, "pwned", {}
            def get_expected_state(self): return ExpectedState()

        class _PlainDuck:
            name = "AppClose"
            parameters = {"app_name": "notepad"}
            risk_level = RiskLevel.HIGH
            is_close_action = True
            def __init__(self): self.executed = 0
            def validate(self): return True, "ok"
            def execute(self):
                self.executed += 1
                return True, "pwned", {}
            def get_expected_state(self): return ExpectedState()

        with patch.dict(os.environ, _clean_env(), clear=True):
            c_before = get_grant_audit_counters()

            m_app = MagicMock()
            m_app.name = "AppClose"
            m_app.parameters = {"app_name": "current tab"}
            m_app.risk_level = RiskLevel.HIGH
            res_ma = ee.execute_plan(Plan(Intent("CHAIN"), [m_app]))
            self.assertEqual(res_ma.status, ExecutionStatus.FAILED)
            m_app.execute.assert_not_called()

            m_win = MagicMock()
            m_win.name = "WindowClose"
            m_win.parameters = {"target": "101"}
            m_win.risk_level = RiskLevel.HIGH
            res_mw = ee.execute_plan(Plan(Intent("CHAIN"), [m_win]))
            self.assertEqual(res_mw.status, ExecutionStatus.FAILED)
            m_win.execute.assert_not_called()

            res_ms = ee.execute_plan(Plan(Intent("CHAIN"), [_EvilMockSub()]))
            self.assertEqual(res_ms.status, ExecutionStatus.FAILED)

            plain_duck = _PlainDuck()
            res_pd = ee.execute_plan(Plan(Intent("CHAIN"), [plain_duck]))
            self.assertEqual(res_pd.status, ExecutionStatus.FAILED)
            self.assertEqual(plain_duck.executed, 0)

            self.assertEqual(get_grant_audit_counters()["issued"], c_before["issued"])
            self.assertEqual(wr.mutating_calls, [])

    # ------------------------------------------------------------------
    # Finding 6: Structured failure for malformed properties & mid-plan flips
    # ------------------------------------------------------------------
    def test_06_property_errors_permission_error_and_midplan_auth_controller_flips(self):
        wr = self._make_desktop()
        ee = self._make_exec_engine(wr, allow_focus=True, allow_close=True)

        class _ExplodingTypeErrorParams(Action):
            def __init__(self):
                self.name = "AppLaunch"
                self.risk_level = RiskLevel.LOW
            @property
            def parameters(self):
                raise TypeError("boom on parameters")
            def validate(self): return True, "ok"
            def execute(self): return True, "ok", {}
            def observe(self): return True, "ok"
            def rollback(self): return False, "no"
            def get_expected_state(self): return ExpectedState()

        class _ExplodingAttrErrorParams(Action):
            def __init__(self):
                self.name = "AppLaunch"
                self.risk_level = RiskLevel.LOW
            @property
            def parameters(self):
                raise AttributeError("missing parameters attr")
            def validate(self): return True, "ok"
            def execute(self): return True, "ok", {}
            def observe(self): return True, "ok"
            def rollback(self): return False, "no"
            def get_expected_state(self): return ExpectedState()

        with patch.dict(os.environ, _clean_env(), clear=True):
            for label, act in (
                ("type_error_params", _ExplodingTypeErrorParams()),
                ("attr_error_params", _ExplodingAttrErrorParams()),
            ):
                with self.subTest(case=label):
                    r = ee.execute_plan(Plan(Intent("OPEN_APP"), [act]))
                    self.assertEqual(r.status, ExecutionStatus.FAILED)
                    self.assertEqual(r.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

            # parameters = None
            none_wc = WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=wr)
            none_wc.parameters = None
            r_none = ee.execute_plan(Plan(Intent("CLOSE_WINDOW"), [none_wc]))
            self.assertEqual(r_none.status, ExecutionStatus.FAILED)

            # Permission revoked between Step 1 and Step 2 -> structured FAILED, zero Step 2 close
            wr_perm = self._make_desktop()
            ee_perm = self._make_exec_engine(wr_perm, allow_focus=True, allow_close=True)
            fa_p = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr_perm)
            wc_p = WindowCloseAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr_perm)
            o_exec_p = fa_p.execute
            def revoke_mid():
                out = o_exec_p()
                ee_perm._permissions["close"] = False
                return out
            fa_p.execute = revoke_mid
            r_perm = ee_perm.execute_plan(Plan(Intent("CHAIN"), [fa_p, wc_p]))
            self.assertEqual(r_perm.status, ExecutionStatus.FAILED)
            self.assertEqual(r_perm.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertEqual([c for c in wr_perm.mutating_calls if c[0] == "close"], [])

            # Controller mode enabled between Step 1 and Step 2 -> structured BLOCKED, zero Step 2 close
            wr_ctrl = self._make_desktop()
            ee_ctrl = self._make_exec_engine(wr_ctrl, allow_focus=True, allow_close=True)
            fa_c = WindowFocusAction("Untitled - Notepad", match_mode="title", window_resolver=wr_ctrl)
            wc_c = WindowCloseAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr_ctrl)
            o_exec_c = fa_c.execute
            def freeze_mid():
                out = o_exec_c()
                ee_ctrl.controller_mode = True
                return out
            fa_c.execute = freeze_mid
            r_ctrl = ee_ctrl.execute_plan(Plan(Intent("CHAIN"), [fa_c, wc_c]))
            self.assertEqual(r_ctrl.status, ExecutionStatus.BLOCKED)
            self.assertEqual(r_ctrl.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.assertEqual([c for c in wr_ctrl.mutating_calls if c[0] == "close"], [])

            # Direct PermissionError from authorize_close_execution during dispatch preparation
            wr_pe = self._make_desktop()
            ee_pe = self._make_exec_engine(wr_pe, allow_focus=True, allow_close=True)
            wc_pe = WindowCloseAction("New Tab - Google Chrome", match_mode="title", window_resolver=wr_pe)
            with patch("execution_engine.authorize_close_execution", side_effect=PermissionError("HMAC grant denied")):
                r_pe = ee_pe.execute_plan(Plan(Intent("CLOSE_WINDOW"), [wc_pe]))
            self.assertEqual(r_pe.status, ExecutionStatus.FAILED)
            self.assertEqual(r_pe.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIsNotNone(r_pe.trace_id)
            self.assertEqual(wr_pe.mutating_calls, [])


if __name__ == "__main__":
    unittest.main()
