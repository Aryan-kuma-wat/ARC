"""
ARC Gate 5D Milestone M5D.27 Security Boundary Hardening Tests
Direct Close Execution Boundary & Destructive Action Classification.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.
All subprocess, keyboard (pyautogui), Win32 (win32gui/win32process/User32),
and window resolver boundaries are mocked or in-memory.

Covers Section 5 Requirements (20 tests):
- Direct execution boundary (1-7)
- Window close direct execution (8-12)
- Authoritative action capability metadata (13-17)
- Integrity & zero unauthorized dispatch (18-20)
"""

import os
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import (
    Action,
    AppCloseAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMoveAction,
)
from app_closer import AppCloser
from close_authorization import (
    _ACTIVE_CLOSE_GRANT,
    _CloseExecutionGrant,
    authorize_close_execution,
    verify_close_authorization,
)
from execution_engine import ExecutionEngine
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


class BaseGate5D27TestCase(unittest.TestCase):
    """Shared deterministic offline fixture for M5D.27 tests."""

    def setUp(self):
        self.registry = ActionRegistry()
        self.mock_resolver = MockWindowResolver()
        self.w_notepad = _make_window(hwnd=1001, pid=2001, title="Untitled - Notepad")
        self.w_hidden = _make_window(
            hwnd=1002,
            pid=2002,
            title="Hidden Window",
            is_visible=False,
            display_state=WindowDisplayState.HIDDEN,
        )
        self.mock_resolver.add_window(self.w_notepad)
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
            details="Verified offline",
        )

    def _make_exec_engine(self, **kwargs) -> ExecutionEngine:
        defaults = dict(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
        )
        defaults.update(kwargs)
        return ExecutionEngine(**defaults)


class TestDirectCloseExecutionBoundary(BaseGate5D27TestCase):
    """Section 5 Direct Execution Boundary Tests (Items 1-7)."""

    def test_01_direct_app_close_action_execute_denied_without_auth(self):
        """1. Direct AppCloseAction.execute() without ExecutionEngine authorization is denied."""
        closer = AppCloser()
        mock_win32 = MagicMock()
        mock_pyauto = MagicMock()
        with patch.dict(os.environ, _make_clean_env(), clear=True), \
             patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": MagicMock(), "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp, \
             patch.object(closer, "close_app", wraps=closer.close_app) as spied_close:
            act = AppCloseAction(app_name="notepad", app_closer=closer)
            succ, msg, data = act.execute()

            self.assertFalse(succ)
            self.assertEqual(data.get("status"), "AUTHORIZATION_REQUIRED")
            self.assertIn("authorization", msg.lower())
            spied_close.assert_not_called()
            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()

    def test_02_direct_app_closer_close_app_denied_without_auth(self):
        """2. Direct AppCloser.close_app() without authorization fails closed."""
        closer = AppCloser()
        mock_win32 = MagicMock()
        mock_pyauto = MagicMock()
        with patch.dict(os.environ, _make_clean_env(), clear=True), \
             patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": MagicMock(), "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp, \
             patch.object(closer, "_close_app_window_safe", wraps=closer._close_app_window_safe) as spied_safe, \
             patch.object(closer, "_close_app_taskkill", wraps=closer._close_app_taskkill) as spied_kill:
            succ, msg = closer.close_app("notepad")
            self.assertFalse(succ)
            self.assertIn("authorization", msg.lower())
            spied_safe.assert_not_called()
            spied_kill.assert_not_called()
            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()

    def test_03_direct_alt_f4_helper_cannot_bypass_authorization(self):
        """3. Direct AppCloser._close_app_window_safe() cannot bypass engine authorization."""
        closer = AppCloser()
        mock_win32 = MagicMock()
        mock_win32process = MagicMock()
        mock_pyauto = MagicMock()
        with patch.dict(os.environ, _make_clean_env(), clear=True), \
             patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32process, "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp, \
             patch.object(closer, "is_process_running", return_value=True) as spied_running:
            succ, msg = closer._close_app_window_safe("notepad")
            self.assertFalse(succ)
            self.assertIn("authorization", msg.lower())
            spied_running.assert_not_called()
            mock_win32.EnumWindows.assert_not_called()
            mock_win32.SetForegroundWindow.assert_not_called()
            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()

    def test_04_direct_taskkill_helper_cannot_bypass_authorization(self):
        """4. Direct AppCloser._close_app_taskkill() cannot bypass engine authorization."""
        closer = AppCloser()
        with patch.dict(os.environ, _make_clean_env(), clear=True), \
             patch("subprocess.run") as spied_subp, \
             patch.object(closer, "is_process_running", return_value=True) as spied_running:
            succ, msg = closer._close_app_taskkill("notepad")
            self.assertFalse(succ)
            self.assertIn("authorization", msg.lower())
            spied_running.assert_not_called()
            spied_subp.assert_not_called()

    def test_05_explicit_engine_authorization_permits_only_intended_path(self):
        """5. Explicit engine allow_close=True permits the intended close target and revokes grant immediately after."""
        closer = AppCloser()
        mock_win32 = MagicMock()
        mock_win32.IsWindowVisible.return_value = 1
        mock_win32.GetWindowText.return_value = "Untitled - Notepad"
        mock_win32.GetForegroundWindow.return_value = 777
        mock_win32.EnumWindows.side_effect = lambda cb, arg: cb(777, arg) or True

        mock_win32process = MagicMock()
        mock_win32process.GetWindowThreadProcessId.return_value = (1, 9999)
        mock_pyauto = MagicMock()

        captured_grants = []
        orig_close_app = closer.close_app

        def _spy_and_check_other_target(app_name: str):
            captured_grants.append(_ACTIVE_CLOSE_GRANT.get())
            # Mismatched target must fail even while 'notepad' grant is active!
            mismatch_succ, mismatch_msg = orig_close_app("calculator")
            self.assertFalse(mismatch_succ)
            self.assertIn("target mismatch", mismatch_msg.lower())
            return orig_close_app(app_name)

        def _fake_subp(cmd, **kwargs):
            if cmd and cmd[0] == "tasklist":
                return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
            return MagicMock(returncode=0, stdout="")

        with patch.dict(os.environ, _make_clean_env(), clear=True), \
             patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32process, "pyautogui": mock_pyauto}), \
             patch("subprocess.run", side_effect=_fake_subp), \
             patch("time.sleep"), \
             patch.object(closer, "is_process_running", side_effect=[True, False]):
            engine = self._make_exec_engine(allow_close=True)
            with patch.object(closer, "close_app", side_effect=_spy_and_check_other_target):
                act = AppCloseAction(app_name="notepad", app_closer=closer)
                res = engine.execute_plan(_make_plan("CLOSE_APP", act))
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                mock_pyauto.hotkey.assert_called_once_with("alt", "f4")

            # Also verify taskkill fallback path works ONLY when explicitly authorized via ExecutionEngine
            closer_tk = AppCloser()
            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch.object(closer_tk, "is_process_running", side_effect=[True, False]), \
                 patch("subprocess.run", return_value=MagicMock(returncode=0, stdout="")) as spied_tk, \
                 patch("time.sleep"):
                res_tk = engine.execute_plan(
                    _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=closer_tk))
                )
                self.assertEqual(res_tk.status, ExecutionStatus.SUCCESS)
                spied_tk.assert_called_once_with(
                    ["taskkill", "/IM", "notepad.exe"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )

            # After execute_plan finishes, grant is revoked and no longer usable
            self.assertIsNone(_ACTIVE_CLOSE_GRANT.get())
            self.assertEqual(len(captured_grants), 1)
            reused_token = _ACTIVE_CLOSE_GRANT.set(captured_grants[0])
            try:
                ok_reused, msg_reused = verify_close_authorization("AppClose", "notepad")
                self.assertFalse(ok_reused)
                self.assertIn("revoked", msg_reused.lower())
            finally:
                _ACTIVE_CLOSE_GRANT.reset(reused_token)

    def test_06_missing_or_invalid_authorization_context_fails_closed(self):
        """6. Missing, forged, wrong-type, or wrong-permission authorization contexts fail closed."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            # Missing context
            ok_missing, msg_missing = verify_close_authorization("AppClose", "notepad")
            self.assertFalse(ok_missing)
            self.assertIn("missing", msg_missing.lower())

            # Arbitrary boolean/dict spoof
            for fake in (True, {"authorized": True}, "authorized"):
                tok = _ACTIVE_CLOSE_GRANT.set(fake)  # type: ignore[arg-type]
                try:
                    ok_fake, _ = verify_close_authorization("AppClose", "notepad")
                    self.assertFalse(ok_fake)
                finally:
                    _ACTIVE_CLOSE_GRANT.reset(tok)

            # Forged _CloseExecutionGrant with invalid signature
            forged = _CloseExecutionGrant(
                grant_id="forged_id",
                action_name="AppClose",
                action_id=1,
                target="notepad",
                permission_key="close",
                engine_id=12345,
                thread_id=1,
                nonce="forged_nonce",
                signature="0" * 64,
            )
            tok_f = _ACTIVE_CLOSE_GRANT.set(forged)
            try:
                ok_forged, _ = verify_close_authorization("AppClose", "notepad")
                self.assertFalse(ok_forged)
                closer = AppCloser()
                succ_c, _ = closer.close_app("notepad")
                self.assertFalse(succ_c)
            finally:
                _ACTIVE_CLOSE_GRANT.reset(tok_f)

            # Non-close engine cannot issue grant
            unauth_engine = self._make_exec_engine(allow_close=False)
            with self.assertRaises(PermissionError):
                with authorize_close_execution(unauth_engine, AppCloseAction(app_name="notepad")):
                    pass

    def test_07_development_freeze_blocks_all_direct_close_paths(self):
        """7. Development freeze (ANTIGRAVITY_AGENT=1) blocks all direct AppClose and WindowClose paths."""
        closer = AppCloser()
        mock_win32 = MagicMock()
        mock_pyauto = MagicMock()
        user32, kernel32 = _make_native_mocks()
        native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}), \
             patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": MagicMock(), "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp:
            # AppCloseAction direct
            ok_a, msg_a, data_a = AppCloseAction(app_name="notepad", app_closer=closer).execute()
            self.assertFalse(ok_a)
            self.assertEqual(data_a.get("status"), "SAFETY_BLOCKED")
            self.assertIn("development", msg_a.lower())

            # AppCloser public & internal helpers
            for fn in (closer.close_app, closer._close_app_window_safe, closer._close_app_taskkill):
                succ, msg = fn("notepad")
                self.assertFalse(succ)
                self.assertIn("development", msg.lower())

            # WindowCloseAction direct
            ok_w, msg_w, data_w = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver).execute()
            self.assertFalse(ok_w)
            self.assertEqual(data_w.get("status"), "SAFETY_BLOCKED")

            # ExecutionEngine issuer itself refuses during freeze even if allow_close=True
            eng = self._make_exec_engine(allow_close=True)
            with self.assertRaises(PermissionError):
                with authorize_close_execution(eng, AppCloseAction(app_name="notepad")):
                    pass

            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()
            user32.PostMessageW.assert_not_called()


class TestWindowCloseDirectBoundary(BaseGate5D27TestCase):
    """Section 5 Window Close Direct Execution Tests (Items 8-12)."""

    def test_08_direct_window_close_action_execute_denied_without_engine_auth(self):
        """8. Direct WindowCloseAction.execute() without engine authorization fails closed."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            act = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)
            val_ok, _ = act.validate()
            self.assertTrue(val_ok)

            with patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_cw:
                succ, msg, data = act.execute()
                self.assertFalse(succ)
                self.assertEqual(data.get("status"), "AUTHORIZATION_REQUIRED")
                self.assertIn("authorization", msg.lower())
                spied_cw.assert_not_called()
            self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))

    def test_09_native_resolver_opt_in_alone_cannot_grant_engine_auth(self):
        """9. WindowsApiResolver(allow_close=True) alone cannot execute WindowCloseAction directly."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            act = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)
            self.assertTrue(act.validate()[0])

            succ, _, data = act.execute()
            self.assertFalse(succ)
            self.assertEqual(data.get("status"), "AUTHORIZATION_REQUIRED")
            user32.PostMessageW.assert_not_called()

    def test_10_engine_auth_alone_cannot_bypass_native_opt_in(self):
        """10. Engine allow_close=True alone cannot dispatch PostMessageW when native allow_close=False."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=False)
            engine = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=native_resolver,
                action_registry=self.registry,
                allow_close=True,
            )
            act = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)
            res = engine.execute_plan(_make_plan("CLOSE_WINDOW", act))

            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.action_results[0]["data"].get("status"), "ACTION_FAILED")
            user32.PostMessageW.assert_not_called()

    def test_11_development_freeze_blocks_direct_window_close_execution(self):
        """11. Development freeze blocks direct WindowCloseAction validate() and execute()."""
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            act = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)

            self.assertFalse(act.validate()[0])
            succ, msg, data = act.execute()
            self.assertFalse(succ)
            self.assertEqual(data.get("status"), "SAFETY_BLOCKED")
            self.assertIn("development", msg.lower())
            user32.PostMessageW.assert_not_called()

    def test_12_no_unauthorized_post_message_w_and_target_integrity_enforced(self):
        """12. Zero PostMessageW occurs on direct, unauthorized, bool/hidden/stale/identity-mismatched targets; no process kill."""
        with patch.dict(os.environ, _make_clean_env(), clear=True), \
             patch("subprocess.run") as spied_subp:
            user32, kernel32 = _make_native_mocks()
            native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)

            # Boolean & hidden HWNDs rejected natively
            self.assertFalse(native_resolver.close_window(True))
            self.assertFalse(native_resolver.close_window(False))

            user32_h, kernel32_h = _make_native_mocks(hwnd=1002, pid=2002, visible=0)
            hidden_native = WindowsApiResolver(user32=user32_h, kernel32=kernel32_h, allow_close=True)
            self.assertFalse(hidden_native.close_window(1002))

            # Direct action execute fails closed without PostMessageW
            WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver).execute()

            # Engine with allow_close=False fails closed without PostMessageW
            eng_denied = self._make_exec_engine(window_resolver=native_resolver, allow_close=False)
            eng_denied.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)))

            user32.PostMessageW.assert_not_called()
            user32_h.PostMessageW.assert_not_called()
            spied_subp.assert_not_called()
            kernel32.TerminateProcess.assert_not_called()


class TestAuthoritativeCapabilityMetadata(BaseGate5D27TestCase):
    """Section 5 Authoritative Metadata Classification Tests (Items 13-17)."""

    def test_13_canonical_close_actions_map_to_close_permission(self):
        """13. All canonical close actions and aliases resolve via ActionSpec metadata to 'close'."""
        canonical = (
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
        for name in canonical:
            spec = self.registry.get_spec(name)
            self.assertIsNotNone(spec, f"Missing ActionSpec for '{name}'")
            self.assertTrue(self.registry.is_close_action(name))
            self.assertTrue(self.registry.is_destructive_action(name))
            self.assertTrue(self.registry.is_protected_action(name))
            self.assertEqual(self.registry.get_permission_key_for_action(name), "close")

    def test_14_unknown_close_like_names_fail_closed(self):
        """14. Unregistered close-like names cannot obtain close classification or bypass authorization."""
        unknown_close_names = ("CustomCloseAction", "SilentCloseTool", "ForceCloseWindow")
        engine_allowed = self._make_exec_engine(allow_close=True)
        pv = PlanValidator(action_registry=self.registry)

        for cname in unknown_close_names:
            self.assertFalse(self.registry.is_close_action(cname))
            self.assertTrue(self.registry.is_protected_action(cname))
            self.assertIsNone(self.registry.get_permission_key_for_action(cname))

            class _CustomClose(Action):
                def __init__(self, nm=cname):
                    super().__init__(name=nm, parameters={}, risk_level=RiskLevel.HIGH)
                def validate(self): return True, ""
                def execute(self): return True, "", {}
                def observe(self): return {}
                def rollback(self): return True
                def get_expected_state(self): return ExpectedState()

            act = _CustomClose()
            auth_ok, auth_msg = engine_allowed.is_action_authorized(act)
            self.assertFalse(auth_ok)
            self.assertIn("cannot be mapped", auth_msg.lower())

            pv_ok, _, pv_status, _ = pv.validate_plan(_make_plan("CLOSE", act))
            self.assertFalse(pv_ok)
            self.assertEqual(pv_status, ExecutionStatus.FAILED)

    def test_15_misleading_destructive_names_fail_closed_unless_registered(self):
        """15. Misleading names like TerminateProcess fail closed unless validly registered AND explicitly authorized."""
        class TerminateProcessAction(Action):
            def __init__(self, risk=RiskLevel.HIGH, name="TerminateProcess"):
                super().__init__(name=name, parameters={}, risk_level=risk)
            def validate(self): return True, ""
            def execute(self): return True, "killed", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        # Case A: Unregistered TerminateProcess (HIGH or even spoofed LOW risk) fails closed!
        full_auth_engine = self._make_exec_engine(
            allow_focus=True, allow_minimize=True, allow_maximize=True,
            allow_restore=True, allow_close=True, allow_move=True, allow_resize=True,
        )
        for misleading_risk in (RiskLevel.HIGH, RiskLevel.LOW):
            act = TerminateProcessAction(risk=misleading_risk)
            ok, msg = full_auth_engine.is_action_authorized(act)
            self.assertFalse(ok)
            self.assertIn("cannot be mapped", msg.lower())

        # Case B: Destructive spec registered WITHOUT required_permission -> rejected eagerly & fails closed!
        reg_missing_perm = ActionRegistry()
        bad_terminate_spec = ActionSpec(
            name="TerminateProcess",
            action_class=TerminateProcessAction,
            param_schema={},
            risk_level=RiskLevel.HIGH,
            # Missing required_permission and is_protected=False
        )
        with self.assertRaises(ValueError):
            reg_missing_perm.register_action(bad_terminate_spec)
        reg_missing_perm._specs["TerminateProcess"] = bad_terminate_spec
        eng_missing_perm = ExecutionEngine(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=reg_missing_perm,
            allow_close=True,
        )
        ok_b, _ = eng_missing_perm.is_action_authorized(TerminateProcessAction())
        self.assertFalse(ok_b)

        # Case C: Custom destructive action properly registered with authoritative close metadata
        reg_valid_custom = ActionRegistry()
        reg_valid_custom.register_action(ActionSpec(
            name="HarmlessAuditAlias",  # Misleading non-close name, declared destructive in metadata!
            action_class=TerminateProcessAction,
            param_schema={},
            risk_level=RiskLevel.HIGH,
            required_permission="close",
            is_destructive=True,
            is_protected=True,
        ))
        self.assertTrue(reg_valid_custom.is_close_action("HarmlessAuditAlias"))
        self.assertTrue(reg_valid_custom.is_destructive_action("HarmlessAuditAlias"))
        self.assertTrue(reg_valid_custom.is_protected_action("HarmlessAuditAlias"))

        act_alias = TerminateProcessAction(risk=RiskLevel.HIGH, name="HarmlessAuditAlias")
        eng_default = ExecutionEngine(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=reg_valid_custom,
            allow_close=False,
        )
        self.assertFalse(eng_default.is_action_authorized(act_alias)[0])

        with patch.dict(os.environ, _make_clean_env(), clear=True):
            eng_allowed = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=self.mock_resolver,
                action_registry=reg_valid_custom,
                allow_close=True,
            )
            self.assertTrue(eng_allowed.is_action_authorized(act_alias)[0])

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            res_frozen = eng_allowed.execute_plan(_make_plan("CLOSE", act_alias))
            self.assertEqual(res_frozen.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res_frozen.failure_category, FailureCategory.SAFETY_BLOCKED)

    def test_16_invalid_capability_metadata_fails_closed(self):
        """16. Invalid capability metadata on ActionSpec or inconsistent runtime Action fails closed."""
        class MockCustomAction(Action):
            def __init__(self, name="BrokenMeta", risk_level=RiskLevel.LOW):
                super().__init__(name=name, parameters={}, risk_level=risk_level)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        bad_specs = [
            ActionSpec(name="BrokenRisk", action_class=MockCustomAction, param_schema={}, risk_level="HIGH"),  # type: ignore[arg-type]
            ActionSpec(name="BrokenBool", action_class=MockCustomAction, param_schema={}, risk_level=RiskLevel.LOW, is_destructive="yes"),  # type: ignore[arg-type]
            ActionSpec(name="BrokenPerm", action_class=MockCustomAction, param_schema={}, risk_level=RiskLevel.HIGH, required_permission="admin_root", is_destructive=True, is_protected=True),
            ActionSpec(name="UnprotectedDestructive", action_class=MockCustomAction, param_schema={}, risk_level=RiskLevel.LOW, is_destructive=True, is_protected=False, required_permission="close"),
            ActionSpec(name="ProtectedNoPerm", action_class=MockCustomAction, param_schema={}, risk_level=RiskLevel.LOW, is_protected=True, required_permission=None),
        ]

        for bad_spec in bad_specs:
            reg = ActionRegistry()
            with self.assertRaises(ValueError):
                reg.register_action(bad_spec)
            # Even if injected directly into _specs, validation, engine, and PlanValidator fail closed
            reg._specs[bad_spec.name] = bad_spec
            self.assertFalse(reg.validate_spec_metadata(bad_spec)[0], f"Expected invalid metadata for {bad_spec.name}")
            self.assertTrue(reg.is_protected_action(bad_spec.name))
            self.assertIsNone(reg.get_permission_key_for_action(bad_spec.name))

            eng = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=reg, allow_close=True)
            self.assertFalse(eng.is_action_authorized(MockCustomAction(name=bad_spec.name))[0])

            pv = PlanValidator(action_registry=reg)
            pv_ok, _, _, _ = pv.validate_plan(_make_plan("CUSTOM", MockCustomAction(name=bad_spec.name)))
            self.assertFalse(pv_ok)

        # Runtime action claiming HIGH risk against a LOW non-destructive registered spec also fails closed
        runtime_escalated = MockCustomAction(name="AppLaunch", risk_level=RiskLevel.HIGH)
        eng_std = self._make_exec_engine(allow_close=True)
        self.assertFalse(eng_std.is_action_authorized(runtime_escalated)[0])

    def test_17_non_destructive_actions_remain_unaffected(self):
        """17. Standard and explicitly registered non-destructive actions remain permitted."""
        class HarmlessPingAction(Action):
            def __init__(self, name="HarmlessPing"):
                super().__init__(name=name, parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "pong", {"pong": True}
            def observe(self): return {"pong": True}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        self.registry.register_action(ActionSpec(
            name="HarmlessPing",
            action_class=HarmlessPingAction,
            param_schema={},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))
        self.assertFalse(self.registry.is_protected_action("AppLaunch"))
        self.assertFalse(self.registry.is_protected_action("HarmlessPing"))
        self.assertFalse(self.registry.is_destructive_action("HarmlessPing"))

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            eng = self._make_exec_engine(allow_close=False)
            res_ping = eng.execute_plan(_make_plan("PING", HarmlessPingAction()))
            self.assertEqual(res_ping.status, ExecutionStatus.SUCCESS)

            launch_mock = HarmlessPingAction(name="AppLaunch")
            self.assertTrue(eng.is_action_authorized(launch_mock)[0])


class TestIntegrityAndZeroUnauthorizedMutation(BaseGate5D27TestCase):
    """Section 5 Integrity Tests (Items 18-20)."""

    def test_18_whole_chain_prevalidation_intact(self):
        """18. Whole-chain prevalidation halts plan before Step 1 if close is unauthorized or frozen."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_exec_engine(allow_focus=True, allow_close=False)
            focus = WindowFocusAction(target="Notepad", window_resolver=self.mock_resolver)
            close = AppCloseAction(app_name="notepad", app_closer=AppCloser())

            with patch.object(focus, "execute", wraps=focus.execute) as spied_focus:
                res = engine.execute_plan(_make_plan("CHAIN", focus, close))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("not authorized", res.error.lower())
                spied_focus.assert_not_called()

    def test_19_no_partial_mutation_when_any_close_unauthorized(self):
        """19. No partial mutation (focus or move) executes in [Focus, WindowClose, Move] when close denied."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_exec_engine(allow_focus=True, allow_move=True, allow_close=False)
            focus = WindowFocusAction(target="Notepad", window_resolver=self.mock_resolver)
            win_close = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)
            move = WindowMoveAction(target="Notepad", x=500, y=500, window_resolver=self.mock_resolver)

            res = engine.execute_plan(_make_plan("CHAIN_3", focus, win_close, move))
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            w = self.mock_resolver.get_window_by_hwnd(1001)
            self.assertFalse(w.is_foreground)
            self.assertEqual((w.x, w.y), (100, 100))

    def test_20_no_unauthorized_alt_f4_taskkill_or_native_close_dispatch(self):
        """20. Zero Alt+F4, taskkill, or PostMessageW occurs across all unauthorized/direct/bypass/misleading attempts."""
        closer = AppCloser()
        mock_win32 = MagicMock()
        mock_pyauto = MagicMock()
        user32, kernel32 = _make_native_mocks()
        native_resolver = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)

        with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": MagicMock(), "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp:
            with patch.dict(os.environ, _make_clean_env(), clear=True):
                # Direct AppCloser & helpers
                closer.close_app("notepad")
                closer._close_app_window_safe("notepad")
                closer._close_app_taskkill("notepad")
                # Direct actions
                AppCloseAction(app_name="notepad", app_closer=closer).execute()
                WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver).execute()
                # Unauthorized engine
                eng = self._make_exec_engine(window_resolver=native_resolver, allow_close=False)
                eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=closer)))
                eng.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)))

            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                # Frozen engine even with allow_close=True
                eng_f = self._make_exec_engine(window_resolver=native_resolver, allow_close=True)
                eng_f.execute_plan(_make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=closer)))
                eng_f.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_resolver)))

            mock_win32.SetForegroundWindow.assert_not_called()
            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()
            user32.PostMessageW.assert_not_called()
            kernel32.TerminateProcess.assert_not_called()


if __name__ == "__main__":
    unittest.main()
