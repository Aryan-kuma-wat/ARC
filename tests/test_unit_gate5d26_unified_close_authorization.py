"""
ARC Gate 5D Milestone M5D.26 Unit & Security Remediation Tests
Unified Close Authorization & Development Freeze Enforcement.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.
All OS/User32/subprocess/keyboard boundaries are strictly mocked or in-memory.

Covers Section 6 Requirements (25 tests):
- Authorization (1-8)
- Development freeze (9-14)
- Native safety (15-21)
- Regression (22-25)
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from app_resolver import AppResolver
from actions import (
    Action,
    AppCloseAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMaximizeAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    WindowRestoreAction,
)
from app_closer import AppCloser
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from intent_parser import IntentParser
from models import (
    ActionSpec,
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
from plan_validator import PlanValidator
from verifier import Verifier
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver
from tests.hermetic_support import use_executor_trusting


def _make_clean_env():
    env = dict(os.environ)
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


def _make_plan(goal: str, *actions, raw_command: str = "close") -> Plan:
    return Plan(
        intent=Intent(goal=goal, raw_command=raw_command),
        actions=list(actions),
    )


def _make_window(
    hwnd: int = 1001,
    pid: int = 2001,
    title: str = "Untitled - Notepad",
    class_name: str = "Notepad",
    is_visible: bool = True,
    display_state: WindowDisplayState = WindowDisplayState.NORMAL,
    is_foreground: bool = False,
) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        pid=pid,
        title=title,
        class_name=class_name,
        is_visible=is_visible,
        is_responsive=True,
        display_state=display_state,
        is_foreground=is_foreground,
        x=100,
        y=100,
        width=800,
        height=600,
    )


def _make_native_mocks(
    hwnd: int = 1001,
    pid: int = 2001,
    visible: int = 1,
    post_ret: int = 1,
    title: str = "Untitled - Notepad",
):
    """Build deterministic mocked user32 + kernel32 doubles for WindowsApiResolver."""
    user32 = MagicMock()
    kernel32 = MagicMock()

    user32.IsWindow.side_effect = lambda h: 1 if (not isinstance(h, bool) and h == hwnd) else 0
    user32.IsWindowVisible.side_effect = lambda h: visible if (not isinstance(h, bool) and h == hwnd) else 0
    user32.IsIconic.return_value = 0
    user32.IsZoomed.return_value = 0
    user32.PostMessageW.return_value = post_ret
    user32.GetForegroundWindow.return_value = hwnd

    def _get_thread_pid(h, pid_ptr):
        if pid_ptr is not None and hasattr(pid_ptr, "_obj"):
            pid_ptr._obj.value = pid
        return 1

    def _enum_windows(cb, lparam):
        cb(hwnd, lparam)
        return 1

    def _get_text(h, buf, max_len):
        if buf is not None and hasattr(buf, "value") and h == hwnd:
            buf.value = title
            return len(title)
        return 0

    user32.GetWindowThreadProcessId.side_effect = _get_thread_pid
    user32.EnumWindows.side_effect = _enum_windows
    user32.GetWindowTextLengthW.side_effect = lambda h: len(title) if (not isinstance(h, bool) and h == hwnd) else 0
    user32.GetWindowTextW.side_effect = _get_text
    user32.GetClassNameW.return_value = 0
    user32.GetWindowRect.return_value = 1
    user32.SendMessageTimeoutW.return_value = 1

    return user32, kernel32


class BaseGate5D26TestCase(unittest.TestCase):
    """Shared offline test fixture with mocked execution/process/window boundaries."""

    def setUp(self):
        self.registry = ActionRegistry()
        self.parser = IntentParser()
        self.mock_resolver = MockWindowResolver()
        self.w_notepad = _make_window(hwnd=1001, pid=2001, title="Untitled - Notepad")
        self.w_report1 = _make_window(hwnd=1002, pid=2002, title="Report Q1 - Editor")
        self.w_report2 = _make_window(hwnd=1003, pid=2003, title="Report Q2 - Editor")
        self.w_hidden = _make_window(
            hwnd=1004,
            pid=2004,
            title="Hidden Helper",
            is_visible=False,
            display_state=WindowDisplayState.HIDDEN,
        )
        self.mock_resolver.add_window(self.w_notepad)
        self.mock_resolver.add_window(self.w_report1)
        self.mock_resolver.add_window(self.w_report2)
        self.mock_resolver.add_window(self.w_hidden)

        self.mock_observer = MagicMock(spec=Observer)
        self.mock_observer.observe_state.return_value = {
            "telemetry_available": True,
            "process_running": False,
        }
        self.mock_verifier = MagicMock(spec=Verifier)
        self.mock_verifier.verify.return_value = VerificationResult(
            verified=True,
            status=ExecutionStatus.SUCCESS,
            category=None,
            details="Verified in offline mock",
        )

        self.mock_closer = MagicMock(spec=AppCloser)
        self.mock_closer.close_app.return_value = (True, "Closed mock app")

    def _make_exec_engine(self, **kwargs) -> ExecutionEngine:
        defaults = dict(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
        )
        defaults.update(kwargs)
        return ExecutionEngine(**defaults)


class TestAuthorizationPolicy(BaseGate5D26TestCase):
    """Section 6 Authorization Tests (Items 1-8)."""

    def test_01_app_close_denied_by_default(self):
        """1. AppCloseAction and ArcEngine default close are denied when allow_close is omitted."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_exec_engine()
            action = AppCloseAction(app_name="notepad", app_closer=self.mock_closer)

            auth_ok, msg = engine.is_action_authorized(action)
            self.assertFalse(auth_ok)
            self.assertIn("not authorized", msg.lower())

            res = engine.execute_plan(_make_plan("CLOSE_APP", action))
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("not authorized by the engine policy", res.error.lower())
            self.mock_closer.close_app.assert_not_called()

            # ArcEngine user-facing entry point also denies close by default
            with patch.object(AppCloser, "close_app") as spied_close:
                tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5d26_")
                self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
                with open(os.path.join(tmp_dir, "notepad.exe"), "wb") as f:
                    f.write(b"MZ")
                herm_res = AppResolver(
                    trusted_roots=(tmp_dir,),
                    app_index={"notepad": os.path.join(tmp_dir, "notepad.exe")},
                    start_menu_roots=[],
                    install_roots=[],
                    path_dirs=[],
                    uwp_index={},
                    enable_execution_alias=False,
                )
                arc = ArcEngine(window_resolver=self.mock_resolver)
                arc.app_resolver = herm_res
                arc.planner.app_resolver = herm_res
                use_executor_trusting(arc, herm_res)
                arc.state = ArcEngine.STATE_ACTIVE
                arc.controller_mode = False
                arc_res = arc.process_command_to_result("close notepad")
                self.assertEqual(arc_res.status, ExecutionStatus.FAILED)
                self.assertEqual(arc_res.failure_category, FailureCategory.EXECUTION_FAILED)
                self.assertIn("not authorized", (arc_res.error or "").lower())
                spied_close.assert_not_called()

    def test_02_window_close_denied_by_default(self):
        """2. WindowCloseAction is denied by default when allow_close is omitted."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_exec_engine()
            action = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)

            auth_ok, msg = engine.is_action_authorized(action)
            self.assertFalse(auth_ok)
            self.assertIn("not authorized", msg.lower())

            res = engine.execute_plan(_make_plan("CLOSE_WINDOW", action))
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("not authorized by the engine policy", res.error.lower())
            self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))

    def test_03_explicit_allow_close_false_cannot_be_overridden(self):
        """3. Explicit allow_close=False cannot be overridden by dict or native opt-ins."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            engine = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=native_resolver,
                action_registry=self.registry,
                authorized_window_actions={"close": True},
                allow_close=False,
            )

            app_close = AppCloseAction(app_name="notepad", app_closer=self.mock_closer)
            win_close = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)

            res_app = engine.execute_plan(_make_plan("CLOSE_APP", app_close))
            self.assertEqual(res_app.status, ExecutionStatus.FAILED)
            self.assertIn("not authorized by the engine policy", res_app.error.lower())
            self.mock_closer.close_app.assert_not_called()

            res_win = engine.execute_plan(_make_plan("CLOSE_WINDOW", win_close))
            self.assertEqual(res_win.status, ExecutionStatus.FAILED)
            self.assertIn("not authorized by the engine policy", res_win.error.lower())
            user32.PostMessageW.assert_not_called()

    def test_04_app_close_authorized_only_with_explicit_engine_permission(self):
        """4. AppClose, CLOSE_TAB, and close aliases execute only with explicit engine permission; unknown close metadata fails closed."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_exec_engine(allow_close=True)
            action = AppCloseAction(app_name="notepad", app_closer=self.mock_closer)

            auth_ok, _ = engine.is_action_authorized(action)
            self.assertTrue(auth_ok)

            res = engine.execute_plan(_make_plan("CLOSE_APP", action))
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.mock_closer.close_app.assert_called_once_with("notepad")

            # Explicit named "close notepad" requires allow_close=True, while targetless "close tab" fails closed as unsupported (never invokes AppCloser)
            with patch.object(AppCloser, "close_app", return_value=(True, "Closed app")) as spied_app_close:
                arc_denied = ArcEngine(window_resolver=self.mock_resolver)
                arc_denied.state = ArcEngine.STATE_ACTIVE
                arc_denied.controller_mode = False
                res_app_denied = arc_denied.process_command_to_result("close notepad")
                self.assertEqual(res_app_denied.status, ExecutionStatus.FAILED)
                self.assertIn("not authorized", (res_app_denied.error or "").lower())
                spied_app_close.assert_not_called()

                res_tab_denied = arc_denied.process_command_to_result("close tab")
                self.assertEqual(res_tab_denied.status, ExecutionStatus.FAILED)
                self.assertIn("unsupported", res_tab_denied.message.lower())
                spied_app_close.assert_not_called()

                arc_allowed = ArcEngine(window_resolver=self.mock_resolver, allow_close=True)
                arc_allowed.state = ArcEngine.STATE_ACTIVE
                arc_allowed.controller_mode = False
                with patch.object(Observer, "observe_state", return_value={"telemetry_available": True, "process_running": False}), \
                     patch.object(Verifier, "verify", return_value=self.mock_verifier.verify.return_value):
                    res_app_allowed = arc_allowed.process_command_to_result("close notepad")
                    self.assertEqual(res_app_allowed.status, ExecutionStatus.SUCCESS)
                    spied_app_close.assert_called_once_with("notepad")

                    spied_app_close.reset_mock()
                    res_tab_allowed = arc_allowed.process_command_to_result("close tab")
                    self.assertEqual(res_tab_allowed.status, ExecutionStatus.FAILED)
                    self.assertIn("unsupported", res_tab_allowed.message.lower())
                    spied_app_close.assert_not_called()

            # Unknown close-like metadata fails closed under default allow_close=False
            class CustomCloseAction(Action):
                def __init__(self):
                    super().__init__(name="CustomCloseAction", parameters={}, risk_level=RiskLevel.HIGH)
                def validate(self): return True, ""
                def execute(self): return True, "ok", {}
                def observe(self): return {}
                def rollback(self): return True
                def get_expected_state(self): return ExpectedState()

            default_engine = self._make_exec_engine()
            custom_ok, custom_msg = default_engine.is_action_authorized(CustomCloseAction())
            self.assertFalse(custom_ok)
            self.assertIn("cannot be mapped", custom_msg.lower())
            # Unknown close-like metadata fails closed even when allow_close=True
            allowed_custom_ok, _ = engine.is_action_authorized(CustomCloseAction())
            self.assertFalse(allowed_custom_ok)
            self.assertTrue(self.registry.is_protected_action("CLOSE_TAB"))
            self.assertTrue(self.registry.is_protected_action("CustomCloseAction"))

    def test_05_window_close_requires_both_engine_and_native_permissions(self):
        """5. WindowClose requires BOTH engine allow_close=True AND native WindowsApiResolver(allow_close=True)."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            # Case A: engine allow_close=True, native allow_close=False -> denied before PostMessageW
            user32_a, kernel32_a = _make_native_mocks()
            resolver_a = WindowsApiResolver(user32=user32_a, kernel32=kernel32_a, allow_close=False)
            engine_a = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=resolver_a,
                action_registry=self.registry,
                allow_close=True,
            )
            action_a = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=resolver_a)
            res_a = engine_a.execute_plan(_make_plan("CLOSE_WINDOW", action_a))
            self.assertNotEqual(res_a.status, ExecutionStatus.SUCCESS)
            user32_a.PostMessageW.assert_not_called()

            # Case B: engine allow_close=False, native allow_close=True -> blocked at engine barrier
            user32_b, kernel32_b = _make_native_mocks()
            resolver_b = WindowsApiResolver(user32=user32_b, kernel32=kernel32_b, allow_close=True)
            engine_b = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=resolver_b,
                action_registry=self.registry,
                allow_close=False,
            )
            action_b = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=resolver_b)
            res_b = engine_b.execute_plan(_make_plan("CLOSE_WINDOW", action_b))
            self.assertEqual(res_b.status, ExecutionStatus.FAILED)
            self.assertIn("not authorized by the engine policy", res_b.error.lower())
            user32_b.PostMessageW.assert_not_called()

            # Case C: BOTH engine allow_close=True and native allow_close=True -> WM_CLOSE dispatched (mocked)
            user32_c, kernel32_c = _make_native_mocks()
            resolver_c = WindowsApiResolver(user32=user32_c, kernel32=kernel32_c, allow_close=True)
            engine_c = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=resolver_c,
                action_registry=self.registry,
                allow_close=True,
            )
            action_c = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=resolver_c)
            res_c = engine_c.execute_plan(_make_plan("CLOSE_WINDOW", action_c))
            self.assertEqual(res_c.status, ExecutionStatus.SUCCESS)
            user32_c.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)

    def test_06_all_close_actions_denied_during_development_freeze(self):
        """6. All canonical close action names & goals are denied during development freeze."""
        close_names = (
            "AppClose",
            "AppCloseAction",
            "WindowClose",
            "WindowCloseAction",
            "CLOSE",
            "CLOSE_APP",
            "CLOSE_TAB",
            "CLOSE_WINDOW",
            "WINDOW_CLOSE",
        )
        for cname in close_names:
            self.assertTrue(self.registry.is_close_action(cname), f"Expected is_close_action('{cname}')")
            self.assertTrue(self.registry.is_protected_action(cname), f"Expected is_protected_action('{cname}')")
            self.assertEqual(self.registry.get_permission_key_for_action(cname), "close")

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            engine = self._make_exec_engine(allow_close=True)
            pv = PlanValidator(action_registry=self.registry)

            for act in (
                AppCloseAction(app_name="notepad", app_closer=self.mock_closer),
                WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver),
            ):
                pv_ok, pv_msg, pv_status, pv_cat = pv.validate_plan(_make_plan("CLOSE", act))
                self.assertFalse(pv_ok, f"PlanValidator allowed {act.name} during freeze")
                self.assertEqual(pv_status, ExecutionStatus.BLOCKED)
                self.assertEqual(pv_cat, FailureCategory.SAFETY_BLOCKED)
                self.assertIn("development", pv_msg.lower())

                res = engine.execute_plan(_make_plan("CLOSE", act))
                self.assertEqual(res.status, ExecutionStatus.BLOCKED)
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)

            # ArcEngine blocks CLOSE_TAB and CLOSE_APP under freeze even with allow_close=True
            with patch.object(AppCloser, "close_app") as spied_close:
                arc = ArcEngine(window_resolver=self.mock_resolver, allow_close=True)
                arc.state = ArcEngine.STATE_ACTIVE
                for cmd in ("close notepad", "close tab", "shut down calculator"):
                    r = arc.process_command_to_result(cmd)
                    self.assertEqual(r.status, ExecutionStatus.BLOCKED, f"Expected BLOCKED for '{cmd}'")
                    self.assertEqual(r.failure_category, FailureCategory.SAFETY_BLOCKED)
                spied_close.assert_not_called()

    def test_07_all_seven_existing_window_action_permissions_remain_independent(self):
        """7. Granting allow_close=True does not grant the other 6 window mutations, and vice versa."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            close_only_engine = self._make_exec_engine(allow_close=True)
            other_actions = [
                WindowFocusAction(target="Notepad", window_resolver=self.mock_resolver),
                WindowMinimizeAction(target="Notepad", window_resolver=self.mock_resolver),
                WindowMaximizeAction(target="Notepad", window_resolver=self.mock_resolver),
                WindowRestoreAction(target="Notepad", window_resolver=self.mock_resolver),
                WindowMoveAction(target="Notepad", x=200, y=200, window_resolver=self.mock_resolver),
                WindowResizeAction(target="Notepad", width=640, height=480, window_resolver=self.mock_resolver),
            ]
            for act in other_actions:
                ok, _ = close_only_engine.is_action_authorized(act)
                self.assertFalse(ok, f"allow_close=True must not authorize {act.name}")

            all_except_close_engine = self._make_exec_engine(
                allow_focus=True,
                allow_minimize=True,
                allow_maximize=True,
                allow_restore=True,
                allow_move=True,
                allow_resize=True,
                allow_close=False,
            )
            for act in other_actions:
                ok, _ = all_except_close_engine.is_action_authorized(act)
                self.assertTrue(ok, f"Expected {act.name} to be authorized")

            for c_act in (
                AppCloseAction(app_name="notepad", app_closer=self.mock_closer),
                WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver),
            ):
                c_ok, _ = all_except_close_engine.is_action_authorized(c_act)
                self.assertFalse(c_ok, f"Other window flags must never authorize {c_act.name}")

    def test_08_whole_chain_prevalidation_prevents_partial_dispatch(self):
        """8. Whole-chain prevalidation rejects plan before Step 1 if any close step is unauthorized or frozen."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_exec_engine(allow_focus=True, allow_close=False)
            focus = WindowFocusAction(target="Notepad", window_resolver=self.mock_resolver)
            close = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)

            with patch.object(focus, "execute", wraps=focus.execute) as spied_focus_exec:
                res = engine.execute_plan(_make_plan("CHAIN", focus, close, raw_command="focus notepad then close notepad"))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("not authorized by the engine policy", res.error.lower())
                spied_focus_exec.assert_not_called()
            # Notepad foreground must remain False (unchanged)
            self.assertFalse(self.mock_resolver.get_window_by_hwnd(1001).is_foreground)

            # Same guarantee under freeze even when allow_focus=True and allow_close=True
            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                frozen_engine = self._make_exec_engine(allow_focus=True, allow_close=True)
                focus2 = WindowFocusAction(target="Notepad", window_resolver=self.mock_resolver)
                app_close2 = AppCloseAction(app_name="notepad", app_closer=self.mock_closer)
                with patch.object(focus2, "execute", wraps=focus2.execute) as spied_focus2:
                    res2 = frozen_engine.execute_plan(_make_plan("CHAIN", focus2, app_close2, raw_command="focus notepad then close notepad"))
                    self.assertEqual(res2.status, ExecutionStatus.BLOCKED)
                    self.assertEqual(res2.failure_category, FailureCategory.SAFETY_BLOCKED)
                    spied_focus2.assert_not_called()
                self.mock_closer.close_app.assert_not_called()


class TestDevelopmentFreezeEnforcement(BaseGate5D26TestCase):
    """Section 6 Development Freeze Tests (Items 9-14)."""

    def test_09_antigravity_agent_blocks_app_close(self):
        """9. ANTIGRAVITY_AGENT=1 blocks AppClose across ArcEngine and ExecutionEngine."""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            with patch("subprocess.run") as spied_subp:
                arc = ArcEngine(window_resolver=self.mock_resolver, app_closer=self.mock_closer, allow_close=True)
                arc.state = ArcEngine.STATE_ACTIVE
                res = arc.process_command_to_result("close notepad")
                self.assertEqual(res.status, ExecutionStatus.BLOCKED)
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
                self.mock_closer.close_app.assert_not_called()
                spied_subp.assert_not_called()

    def test_10_antigravity_agent_blocks_window_close(self):
        """10. ANTIGRAVITY_AGENT=1 blocks WindowClose before mock or native dispatch."""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            engine = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=native_resolver,
                action_registry=self.registry,
                allow_close=True,
            )
            action = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)
            res = engine.execute_plan(_make_plan("CLOSE_WINDOW", action))
            self.assertEqual(res.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
            user32.PostMessageW.assert_not_called()

    def test_11_direct_execution_engine_cannot_bypass_freeze(self):
        """11. Direct ExecutionEngine.execute_plan with controller_mode=True cannot bypass freeze."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_exec_engine(allow_close=True, controller_mode=True)
            for act in (
                AppCloseAction(app_name="notepad", app_closer=self.mock_closer),
                WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver),
            ):
                res = engine.execute_plan(_make_plan("CLOSE", act))
                self.assertEqual(res.status, ExecutionStatus.BLOCKED)
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.mock_closer.close_app.assert_not_called()
            self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))

    def test_12_direct_action_execution_cannot_bypass_freeze(self):
        """12. Direct AppCloseAction/WindowCloseAction validate() & execute() cannot bypass freeze."""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            app_close = AppCloseAction(app_name="notepad", app_closer=self.mock_closer)
            ok_a, msg_a = app_close.validate()
            self.assertFalse(ok_a)
            self.assertIn("development", msg_a.lower())
            exec_ok_a, exec_msg_a, _ = app_close.execute()
            self.assertFalse(exec_ok_a)
            self.assertIn("development", exec_msg_a.lower())
            self.mock_closer.close_app.assert_not_called()

            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            win_close = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)
            ok_w, msg_w = win_close.validate()
            self.assertFalse(ok_w)
            self.assertIn("development", msg_w.lower())
            exec_ok_w, exec_msg_w, exec_data_w = win_close.execute()
            self.assertFalse(exec_ok_w)
            self.assertEqual(exec_data_w.get("status"), "SAFETY_BLOCKED")
            self.assertIn("development", exec_msg_w.lower())
            user32.PostMessageW.assert_not_called()

    def test_13_controller_mode_cannot_be_disabled_to_bypass_freeze(self):
        """13. Setting controller_mode=False when ANTIGRAVITY_AGENT=1 cannot disable freeze."""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            arc = ArcEngine(window_resolver=self.mock_resolver, app_closer=self.mock_closer, allow_close=True)
            arc.state = ArcEngine.STATE_ACTIVE
            arc.controller_mode = False
            arc.execution_engine.controller_mode = False

            arc_res = arc.process_command_to_result("close notepad")
            self.assertEqual(arc_res.status, ExecutionStatus.BLOCKED)
            self.assertEqual(arc_res.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.mock_closer.close_app.assert_not_called()

            win_close = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)
            exec_res = arc.execution_engine.execute_plan(_make_plan("CLOSE_WINDOW", win_close))
            self.assertEqual(exec_res.status, ExecutionStatus.BLOCKED)
            self.assertEqual(exec_res.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))

    def test_14_native_resolver_opt_ins_cannot_override_freeze(self):
        """14. Full native resolver opt-ins cannot override engine/action development freeze."""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(
                user32=user32,
                kernel32=kernel32,
                allow_focus=True,
                allow_minimize=True,
                allow_maximize=True,
                allow_restore=True,
                allow_close=True,
                allow_move=True,
                allow_resize=True,
            )
            engine = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=native_resolver,
                action_registry=self.registry,
                allow_close=True,
            )
            win_close = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)
            res = engine.execute_plan(_make_plan("CLOSE_WINDOW", win_close))
            self.assertEqual(res.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
            user32.PostMessageW.assert_not_called()


class TestNativeSafetyAndIntegrity(BaseGate5D26TestCase):
    """Section 6 Native Safety & Target Integrity Tests (Items 15-21)."""

    def test_15_boolean_hwnd_rejected(self):
        """15. Boolean HWND values (True/False) are strictly rejected by WindowsApiResolver.close_window."""
        user32, kernel32 = _make_native_mocks()
        native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)

        self.assertFalse(native_resolver.close_window(True))
        self.assertFalse(native_resolver.close_window(False))
        self.assertFalse(native_resolver.close_window(0))
        self.assertFalse(native_resolver.close_window(-5))
        user32.PostMessageW.assert_not_called()

    def test_16_hidden_hwnd_rejected(self):
        """16. Hidden targets are rejected at both WindowCloseAction and native WindowsApiResolver."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            # Native level hidden HWND rejection
            user32, kernel32 = _make_native_mocks(hwnd=1004, pid=2004, visible=0)
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            self.assertFalse(native_resolver.close_window(1004))
            user32.PostMessageW.assert_not_called()

            # Action level hidden target rejection via MockWindowResolver
            action = WindowCloseAction(target="Hidden Helper", match_mode="title", window_resolver=self.mock_resolver)
            val_ok, val_msg = action.validate()
            self.assertFalse(val_ok)
            self.assertIn("hidden", val_msg.lower())

            with patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_cw:
                exec_ok, _, exec_data = action.execute()
                self.assertFalse(exec_ok)
                self.assertEqual(exec_data.get("status"), "WINDOW_HIDDEN")
                spied_cw.assert_not_called()
            self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1004))

    def test_17_stale_hwnd_pid_rejected(self):
        """17. Stale HWND or PID identity mismatch between validate() and execute() is rejected."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            # Stale removal after validate
            act_stale = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)
            ok1, _ = act_stale.validate()
            self.assertTrue(ok1)
            self.mock_resolver.remove_window(1001)
            with patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_cw1:
                exec_ok1, _, _ = act_stale.execute()
                self.assertFalse(exec_ok1)
                spied_cw1.assert_not_called()

            # PID mismatch on reused HWND after validate
            self.mock_resolver.add_window(_make_window(hwnd=1001, pid=2001, title="Untitled - Notepad"))
            act_pid = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)
            ok2, _ = act_pid.validate()
            self.assertTrue(ok2)
            self.mock_resolver.remove_window(1001)
            self.mock_resolver.add_window(_make_window(hwnd=1001, pid=9999, title="Untitled - Notepad"))
            with patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_cw2:
                exec_ok2, _, exec_data2 = act_pid.execute()
                self.assertFalse(exec_ok2)
                self.assertEqual(exec_data2.get("status"), "IDENTITY_CHANGED")
                spied_cw2.assert_not_called()

    def test_18_ambiguous_targets_rejected(self):
        """18. Ambiguous target matches reject close cleanly without dispatching close."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            action = WindowCloseAction(target="Report", match_mode="title", window_resolver=self.mock_resolver)
            val_ok, val_msg = action.validate()
            self.assertFalse(val_ok)
            self.assertIn("ambiguous", val_msg.lower())

            with patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_cw:
                exec_ok, _, exec_data = action.execute()
                self.assertFalse(exec_ok)
                self.assertEqual(exec_data.get("status"), "AMBIGUOUS_TARGET")
                self.assertEqual(exec_data.get("candidates"), [1002, 1003])
                spied_cw.assert_not_called()

    def test_19_no_unauthorized_post_message_w(self):
        """19. No unauthorized PostMessageW dispatch across default, allow_close=False, native=False, and freeze."""
        user32, kernel32 = _make_native_mocks()
        native_denied = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=False)
        self.assertFalse(native_denied.close_window(1001))

        native_allowed = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            eng_default = ExecutionEngine(window_resolver=native_allowed, action_registry=self.registry)
            eng_default.execute_plan(
                _make_plan("CLOSE_WINDOW", WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_allowed))
            )

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            eng_frozen = ExecutionEngine(window_resolver=native_allowed, action_registry=self.registry, allow_close=True)
            eng_frozen.execute_plan(
                _make_plan("CLOSE_WINDOW", WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_allowed))
            )
            WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_allowed).execute()

        user32.PostMessageW.assert_not_called()

    def test_20_no_unauthorized_alt_f4(self):
        """20. Unauthorized or frozen AppCloseAction never reaches AppCloser Alt+F4 keyboard path."""
        real_closer = AppCloser()
        mock_win32 = MagicMock()
        mock_pyauto = MagicMock()
        with patch.dict("sys.modules", {"win32gui": mock_win32, "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp, \
             patch.object(real_closer, "is_process_running", return_value=True):
            # Default unauthorized engine
            with patch.dict(os.environ, _make_clean_env(), clear=True):
                eng = self._make_exec_engine()
                res1 = eng.execute_plan(
                    _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=real_closer))
                )
                self.assertEqual(res1.status, ExecutionStatus.FAILED)
                self.assertIn("not authorized by the engine policy", res1.error.lower())

            # Frozen direct action
            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                act = AppCloseAction(app_name="notepad", app_closer=real_closer)
                ok2, msg2, _ = act.execute()
                self.assertFalse(ok2)
                self.assertIn("development", msg2.lower())

            mock_win32.SetForegroundWindow.assert_not_called()
            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()

    def test_21_no_unauthorized_taskkill(self):
        """21. Unauthorized/frozen AppCloseAction AND failed WindowCloseAction never invoke taskkill."""
        real_closer = AppCloser()
        with patch("subprocess.run") as spied_subp:
            # Unauthorized AppClose via ArcEngine
            with patch.dict(os.environ, _make_clean_env(), clear=True):
                arc = ArcEngine(window_resolver=self.mock_resolver, app_closer=real_closer)
                arc.state = ArcEngine.STATE_ACTIVE
                arc.controller_mode = False
                r = arc.process_command_to_result("close notepad")
                self.assertEqual(r.status, ExecutionStatus.FAILED)
                self.assertIn("not authorized", (r.error or "").lower())

            # Frozen AppClose with explicit allow_close=True
            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                eng = self._make_exec_engine(allow_close=True)
                r2 = eng.execute_plan(
                    _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=real_closer))
                )
                self.assertEqual(r2.status, ExecutionStatus.BLOCKED)

            # Authorized WindowClose whose native PostMessageW fails MUST NOT fall back to taskkill
            with patch.dict(os.environ, _make_clean_env(), clear=True):
                user32, kernel32 = _make_native_mocks(post_ret=0)
                native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
                eng_win = self._make_exec_engine(window_resolver=native_resolver, allow_close=True)
                res_win = eng_win.execute_plan(
                    _make_plan("CLOSE_WINDOW", WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver))
                )
                self.assertEqual(res_win.status, ExecutionStatus.FAILED)
                user32.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)

            spied_subp.assert_not_called()


class TestRegressionSafety(BaseGate5D26TestCase):
    """Section 6 Regression Tests (Items 22-25)."""

    def test_22_non_destructive_actions_still_work(self):
        """22. Non-destructive actions still work under default allow_close=False and during freeze."""
        class SafeReadAction(Action):
            def __init__(self):
                super().__init__(name="SafeRead", parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "read ok", {"ok": True}
            def observe(self): return {"ok": True}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            self.registry.register_action(ActionSpec(
                name="SafeRead",
                action_class=SafeReadAction,
                param_schema={},
                risk_level=RiskLevel.LOW,
                required_permission=None,
                is_destructive=False,
                is_protected=False,
            ))
            engine = self._make_exec_engine(allow_close=False)
            res = engine.execute_plan(_make_plan("SAFE_READ", SafeReadAction(), raw_command="read status"))
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)

            # ArcEngine non-destructive launch remains functional when boundary dependencies are mocked
            with patch("executor.Executor.execute_app", return_value=(True, "launched")) as spied_launch, \
                 patch("observer.Observer.is_process_running", return_value=True), \
                 patch("observer.Observer._check_process_running_once", return_value=True), \
                 patch("observer.Observer._get_running_processes", side_effect=[[(4, "system")], [(4, "system"), (9001, "notepad.exe")], [(4, "system"), (9001, "notepad.exe")]]):
                tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5d26_")
                self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
                with open(os.path.join(tmp_dir, "notepad.exe"), "wb") as f:
                    f.write(b"MZ")
                herm_res = AppResolver(
                    trusted_roots=(tmp_dir,),
                    app_index={"notepad": os.path.join(tmp_dir, "notepad.exe")},
                    start_menu_roots=[],
                    install_roots=[],
                    path_dirs=[],
                    uwp_index={},
                    enable_execution_alias=False,
                )
                arc = ArcEngine(window_resolver=self.mock_resolver)
                arc.app_resolver = herm_res
                arc.planner.app_resolver = herm_res
                use_executor_trusting(arc, herm_res)
                arc.state = ArcEngine.STATE_ACTIVE
                launch_res = arc.process_command_to_result("open notepad")
                self.assertEqual(launch_res.status, ExecutionStatus.SUCCESS)
                spied_launch.assert_called_once()

    def test_23_existing_close_failure_statuses_remain_correct(self):
        """23. Close failure statuses and categories remain accurate across rejection modes."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            # Missing target window when authorized
            engine_auth = self._make_exec_engine(allow_close=True)
            missing_act = WindowCloseAction(target="NonExistentApp", window_resolver=self.mock_resolver)
            res_missing = engine_auth.execute_plan(_make_plan("CLOSE_WINDOW", missing_act))
            self.assertEqual(res_missing.status, ExecutionStatus.FAILED)

            # Empty app target for AppCloseAction
            empty_app = AppCloseAction(app_name="", app_closer=self.mock_closer)
            res_empty = engine_auth.execute_plan(_make_plan("CLOSE_APP", empty_app))
            self.assertEqual(res_empty.status, ExecutionStatus.FAILED)

            # Unauthorized close in normal mode -> FAILED + EXECUTION_FAILED
            engine_unauth = self._make_exec_engine(allow_close=False)
            res_unauth = engine_unauth.execute_plan(
                _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=self.mock_closer))
            )
            self.assertEqual(res_unauth.status, ExecutionStatus.FAILED)
            self.assertEqual(res_unauth.failure_category, FailureCategory.EXECUTION_FAILED)

            # Frozen close -> BLOCKED + SAFETY_BLOCKED
            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                res_frozen = engine_auth.execute_plan(
                    _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=self.mock_closer))
                )
                self.assertEqual(res_frozen.status, ExecutionStatus.BLOCKED)
                self.assertEqual(res_frozen.failure_category, FailureCategory.SAFETY_BLOCKED)

    def test_24_no_false_success_verification(self):
        """24. Observer/Verifier independence prevents false SUCCESS when window/process remains present."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            real_observer = Observer(window_resolver=self.mock_resolver, timeout_seconds=0.05, poll_interval=0.01)
            real_verifier = Verifier()
            engine = ExecutionEngine(
                observer=real_observer,
                verifier=real_verifier,
                window_resolver=self.mock_resolver,
                action_registry=self.registry,
                allow_close=True,
            )

            # Simulate resolver claiming close returned True while window still exists
            with patch.object(self.mock_resolver, "close_window", return_value=True):
                act = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)
                res = engine.execute_plan(_make_plan("CLOSE_WINDOW", act))
                self.assertNotEqual(res.status, ExecutionStatus.SUCCESS)
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertEqual(res.failure_category, FailureCategory.VERIFICATION_FAILED)
                self.assertIn("remained open", res.error.lower())
                self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))

    def test_25_no_process_termination_during_mock_first_tests(self):
        """25. WindowCloseAction never invokes subprocess/os.kill/TerminateProcess even when authorized."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            engine = self._make_exec_engine(window_resolver=native_resolver, allow_close=True)

            with patch("subprocess.run") as spied_run, \
                 patch("subprocess.Popen") as spied_popen, \
                 patch("os.kill") as spied_kill:
                res = engine.execute_plan(
                    _make_plan("CLOSE_WINDOW", WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver))
                )
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                spied_run.assert_not_called()
                spied_popen.assert_not_called()
                spied_kill.assert_not_called()
                kernel32.TerminateProcess.assert_not_called()


if __name__ == "__main__":
    unittest.main()
