"""
ARC Gate 5D Milestone M5D.29 Security Audit & Lifecycle Tests
Close Dispatch Lifecycle, Fallback Integrity & Custom Action Trust Boundary.

100% Deterministic Offline Mocks. ZERO Live Desktop Mutations.

Covers Sections 1-5:
- Alt+F4 and taskkill fallback integrity across all 8 failure/transition modes
- Grant lifecycle state-machine invariants, invalid transitions & non-resurrection
- Custom action trust boundary (LOW/harmless specs cannot access close primitives)
- Direct entry-point preservation & exact side-effect + grant counter verification
"""

import os
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import (
    Action,
    AppCloseAction,
    WindowCloseAction,
)
from app_closer import AppCloser
import close_authorization as ca
from close_authorization import (
    _ACTIVE_CLOSE_GRANT,
    _ACTIVE_GRANTS,
    _ACTIVE_ISSUANCE_PROOF,
    _REVOKED_GRANT_IDS,
    authorize_close_execution,
    get_grant_audit_counters,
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


def _make_window(hwnd: int = 1001, pid: int = 2001, title: str = "Untitled - Notepad") -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        pid=pid,
        title=title,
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


def _make_native_mocks(
    hwnd: int = 1001,
    pid: int = 2001,
    visible: int = 1,
    post_ret: int = 1,
    title: str = "Untitled - Notepad",
):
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


class BaseM5D29TestCase(unittest.TestCase):
    """Shared deterministic offline setup for M5D.29 lifecycle & trust-boundary audit."""

    def setUp(self):
        self.registry = ActionRegistry()
        self.mock_resolver = MockWindowResolver()
        self.mock_resolver.add_window(_make_window(hwnd=1001, pid=2001, title="Untitled - Notepad"))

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

    def _make_engine(self, **kwargs) -> ExecutionEngine:
        defaults = dict(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
        )
        defaults.update(kwargs)
        return ExecutionEngine(**defaults)


class TestAltF4AndTaskkillLifecycle(BaseM5D29TestCase):
    """Section 1: Alt+F4 and taskkill fallback lifecycle verification (8 modes)."""

    def _make_win32_mocks(self, fg_hwnd: int = 777, enum_hwnd: int = 777, pid: int = 9999):
        mock_win32 = MagicMock()
        mock_win32.IsWindowVisible.return_value = 1
        mock_win32.GetWindowText.return_value = "Untitled - Notepad"
        mock_win32.GetForegroundWindow.return_value = fg_hwnd
        mock_win32.EnumWindows.side_effect = lambda cb, arg: cb(enum_hwnd, arg) or True

        mock_win32proc = MagicMock()
        mock_win32proc.GetWindowThreadProcessId.return_value = (1, pid)
        mock_pyauto = MagicMock()
        return mock_win32, mock_win32proc, mock_pyauto

    def test_01_successful_alt_f4_transitions_and_exact_counters(self):
        """1. Successful Alt+F4 follows action -> closer -> safe -> dispatch -> revoked."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = self._make_win32_mocks()
            stages_seen = []
            orig_verify = ca.verify_close_authorization

            def _record_stage(*args, **kwargs):
                stages_seen.append(kwargs.get("stage"))
                return orig_verify(*args, **kwargs)

            def _subp(cmd, **kwargs):
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                raise AssertionError(f"Unexpected subprocess command: {cmd}")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", side_effect=[True, False]), \
                 patch("app_closer.verify_close_authorization", side_effect=_record_stage), \
                 patch("actions.verify_close_authorization", side_effect=_record_stage):
                eng = self._make_engine(allow_close=True)
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)

            self.assertEqual(stages_seen, ["action", "closer", "safe", "dispatch"])
            mock_pyauto.hotkey.assert_called_once_with("alt", "f4")
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["issued"] - c_before["issued"], 1)
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

    def test_02_enum_windows_error_fails_closed_without_taskkill(self):
        """2. Window discovery (EnumWindows) failure aborts cleanly without escalating to taskkill."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = self._make_win32_mocks()
            mock_win32.EnumWindows.side_effect = RuntimeError("EnumWindows failed")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run") as spied_subp, \
                 patch.object(closer, "is_process_running", return_value=True):
                eng = self._make_engine(allow_close=True)
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("error finding", res.error.lower())

            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["issued"] - c_before["issued"], 1)
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 0)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

    def test_03_pre_alt_f4_discovery_or_focus_failure_uses_single_taskkill_fallback(self):
        """3. Missing visible window or pre-hotkey focus failure uses exactly ONE taskkill fallback."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            closer = AppCloser()
            # Case A: focus verification fails (focused_hwnd != target_hwnd) -> fallback to taskkill once
            c_before = get_grant_audit_counters()
            mock_win32, mock_win32proc, mock_pyauto = self._make_win32_mocks(fg_hwnd=999, enum_hwnd=777)
            subp_cmds = []

            def _fake_subp(cmd, **kwargs):
                subp_cmds.append(list(cmd))
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                return MagicMock(returncode=0, stdout="SUCCESS: sent termination signal")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_fake_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", side_effect=[True, True, False]):
                eng = self._make_engine(allow_close=True)
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)

            mock_pyauto.hotkey.assert_not_called()
            taskkill_cmds = [c for c in subp_cmds if c and c[0] == "taskkill"]
            self.assertEqual(taskkill_cmds, [["taskkill", "/IM", "notepad.exe"]])
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["issued"] - c_before["issued"], 1)
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

            # Case B: no visible windows found (not target_windows) -> fallback to taskkill once
            mock_win32_empty, mock_win32proc_e, mock_pyauto_e = self._make_win32_mocks()
            mock_win32_empty.EnumWindows.side_effect = lambda cb, arg: True
            subp_cmds_b = []

            def _fake_subp_b(cmd, **kwargs):
                subp_cmds_b.append(list(cmd))
                return MagicMock(returncode=0, stdout="")

            with patch.dict("sys.modules", {"win32gui": mock_win32_empty, "win32process": mock_win32proc_e, "pyautogui": mock_pyauto_e}), \
                 patch("subprocess.run", side_effect=_fake_subp_b), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", side_effect=[True, True, False]):
                res_b = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res_b.status, ExecutionStatus.SUCCESS)

            mock_pyauto_e.hotkey.assert_not_called()
            self.assertEqual([c for c in subp_cmds_b if c and c[0] == "taskkill"], [["taskkill", "/IM", "notepad.exe"]])

    def test_04_alt_f4_exception_consumes_dispatch_and_prohibits_taskkill_escalation(self):
        """4. Exception in pyautogui.hotkey('alt','f4') consumes dispatch latch and blocks taskkill retry."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = self._make_win32_mocks()
            mock_pyauto.hotkey.side_effect = OSError("Simulated keyboard injection failure")
            subp_cmds = []

            def _subp(cmd, **kwargs):
                subp_cmds.append(list(cmd))
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                return MagicMock(returncode=0, stdout="")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", return_value=True):
                eng = self._make_engine(allow_close=True)
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("error sending close signal", res.error.lower())
                # Also verify direct _close_app_taskkill cannot follow afterward
                self.assertFalse(closer._close_app_taskkill("notepad")[0])

            mock_pyauto.hotkey.assert_called_once_with("alt", "f4")
            self.assertEqual([c for c in subp_cmds if c and c[0] == "taskkill"], [])
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

    def test_05_taskkill_failure_and_unmapped_app_fail_deterministically(self):
        """5. Taskkill timeout/failure executes at most once without /F retries; unmapped app fails cleanly."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            closer = AppCloser()
            eng = self._make_engine(allow_close=True)

            # A. Taskkill timeout -> FAILED, zero /F retries
            subp_cmds = []
            def _timeout_subp(cmd, **kwargs):
                subp_cmds.append(list(cmd))
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch.object(closer, "is_process_running", return_value=True), \
                 patch("subprocess.run", side_effect=_timeout_subp):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("timeout", res.error.lower())

            self.assertEqual(subp_cmds, [["taskkill", "/IM", "notepad.exe"]])

            # B. Unmapped app name fails safely without AttributeError on None.lower()
            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch.object(closer, "is_process_running", return_value=True), \
                 patch("subprocess.run") as spied_subp:
                res_unmapped = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("unknown_weird_app", closer)))
                self.assertEqual(res_unmapped.status, ExecutionStatus.FAILED)
                self.assertIn("unknown or unsupported application", res_unmapped.error.lower())
                spied_subp.assert_not_called()

    def test_06_freeze_activating_between_stages_blocks_dispatch(self):
        """6. ANTIGRAVITY_AGENT=1 or controller_mode=True activating between stages halts dispatch."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = self._make_win32_mocks()
            eng = self._make_engine(allow_close=True)

            # Activate controller_mode mid-execution inside SetForegroundWindow!
            def _activate_controller(hwnd):
                eng.controller_mode = True
                return 1

            mock_win32.SetForegroundWindow.side_effect = _activate_controller

            def _subp(cmd, **kwargs):
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                raise AssertionError(f"Unexpected taskkill under mid-run freeze: {cmd}")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", return_value=True):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                self.assertEqual(res.status, ExecutionStatus.FAILED)
                self.assertIn("development", res.error.lower())

            mock_pyauto.hotkey.assert_not_called()
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["issued"] - c_before["issued"], 1)
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 0)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

            # Sub-case B: ANTIGRAVITY_AGENT="1" activates mid-run inside SetForegroundWindow
            c_before_env = get_grant_audit_counters()
            closer_env = AppCloser()
            mock_win32_b, mock_win32proc_b, mock_pyauto_b = self._make_win32_mocks()
            eng_b = self._make_engine(allow_close=True)

            def _activate_env_freeze(hwnd):
                os.environ["ANTIGRAVITY_AGENT"] = "1"
                return 1

            mock_win32_b.SetForegroundWindow.side_effect = _activate_env_freeze

            with patch.dict("sys.modules", {"win32gui": mock_win32_b, "win32process": mock_win32proc_b, "pyautogui": mock_pyauto_b}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer_env, "is_process_running", return_value=True):
                res_b = eng_b.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer_env)))
                self.assertEqual(res_b.status, ExecutionStatus.FAILED)
                self.assertIn("development", res_b.error.lower())

            mock_pyauto_b.hotkey.assert_not_called()
            c_after_env = get_grant_audit_counters()
            self.assertEqual(c_after_env["issued"] - c_before_env["issued"], 1)
            self.assertEqual(c_after_env["consumed"] - c_before_env["consumed"], 0)
            self.assertEqual(c_after_env["revoked"] - c_before_env["revoked"], 1)


class TestGrantLifecycleStateMachine(BaseM5D29TestCase):
    """Section 2: Monotonic transition enforcement, invalid stage rejection & non-resurrection."""

    def test_07_invalid_transitions_and_stage_skipping_rejected(self):
        """7. Skipping or reversing lifecycle stages (e.g. direct safe/dispatch without action/closer) fails."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            eng = self._make_engine(allow_close=True)
            secret = eng._ExecutionEngine__issuer_secret
            app_act = AppCloseAction("notepad")
            app_plan = _make_plan("CLOSE_APP", app_act)

            # AppClose: cannot skip 'action' or 'closer' or repeat any stage
            p_tok = _ACTIVE_ISSUANCE_PROOF.set((id(eng), id(app_act), app_act.name))
            try:
                with authorize_close_execution(eng, app_act, plan=app_plan, _engine_secret=secret, _action_validated=True):
                    # Attempt skipping 'action'
                    for bad_first in ("closer", "safe", "dispatch", "bogus_stage"):
                        ok, _ = verify_close_authorization("AppClose", "notepad", stage=bad_first)
                        self.assertFalse(ok, f"Stage '{bad_first}' must fail before 'action'")

                    # Enter 'action'
                    self.assertTrue(verify_close_authorization("AppClose", "notepad", action_obj=app_act, stage="action")[0])
                    # Cannot repeat 'action' or skip 'closer' to reach 'safe'/'dispatch'
                    self.assertFalse(verify_close_authorization("AppClose", "notepad", action_obj=app_act, stage="action")[0])
                    self.assertFalse(verify_close_authorization("AppClose", "notepad", stage="safe")[0])
                    self.assertFalse(verify_close_authorization("AppClose", "notepad", stage="dispatch")[0])

                    # Enter 'closer' -> then 'safe' -> then 'dispatch'
                    self.assertTrue(verify_close_authorization("AppClose", "notepad", stage="closer")[0])
                    self.assertTrue(verify_close_authorization("AppClose", "notepad", stage="safe")[0])
                    self.assertTrue(verify_close_authorization("AppClose", "notepad", stage="dispatch")[0])

                    # Reversible/post-consume transitions all fail closed!
                    for after_stage in ("action", "closer", "safe", "dispatch", "verify"):
                        self.assertFalse(verify_close_authorization("AppClose", "notepad", stage=after_stage)[0])
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(p_tok)

            # WindowClose: rejects AppClose-only stages ('action', 'closer', 'safe')
            win_act = WindowCloseAction("Notepad", window_resolver=self.mock_resolver)
            win_plan = _make_plan("CLOSE_WINDOW", win_act)
            p_tok2 = _ACTIVE_ISSUANCE_PROOF.set((id(eng), id(win_act), win_act.name))
            try:
                with authorize_close_execution(eng, win_act, plan=win_plan, _engine_secret=secret, _action_validated=True):
                    for invalid_win_stage in ("action", "closer", "safe", "invalid"):
                        self.assertFalse(verify_close_authorization("WindowClose", "Notepad", stage=invalid_win_stage)[0])
                    # Valid single dispatch
                    self.assertTrue(verify_close_authorization("WindowClose", "Notepad", action_obj=win_act, stage="dispatch")[0])
                    # Second dispatch rejected
                    self.assertFalse(verify_close_authorization("WindowClose", "Notepad", action_obj=win_act, stage="dispatch")[0])
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(p_tok2)

    def test_08_cleanup_and_non_resurrection_after_native_failure_and_cancellation(self):
        """8. Failed PostMessageW / exceptions / revocation leave grant permanently unusable."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32, kernel32 = _make_native_mocks(post_ret=0)
            native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            eng = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=native_res,
                action_registry=self.registry,
                allow_close=True,
            )
            captured = []
            orig_cw = native_res.close_window

            def _capture_native_fail(hwnd):
                captured.append(_ACTIVE_CLOSE_GRANT.get())
                return orig_cw(hwnd)

            with patch.object(native_res, "close_window", side_effect=_capture_native_fail):
                res = eng.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=native_res)))
                self.assertEqual(res.status, ExecutionStatus.FAILED)

            user32.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)
            self.assertEqual(len(captured), 1)
            dead_grant = captured[0]
            self.assertIsNone(_ACTIVE_CLOSE_GRANT.get())
            self.assertNotIn(dead_grant.grant_id, _ACTIVE_GRANTS)
            self.assertIn(dead_grant.grant_id, _REVOKED_GRANT_IDS)

            # Even re-injecting exact grant into _ACTIVE_CLOSE_GRANT cannot resurrect it
            tok = _ACTIVE_CLOSE_GRANT.set(dead_grant)
            try:
                ok_resurrect, msg_resurrect = verify_close_authorization("WindowClose", "Untitled - Notepad", stage="dispatch")
                self.assertFalse(ok_resurrect)
                self.assertIn("revoked", msg_resurrect.lower())
            finally:
                _ACTIVE_CLOSE_GRANT.reset(tok)


class TestCustomActionTrustBoundary(BaseM5D29TestCase):
    """Section 3: Custom action metadata lies cannot obtain destructive close authority."""

    def test_09_custom_harmless_action_cannot_invoke_controlled_close_primitives(self):
        """9. Custom non-destructive action executing with allow_close=True receives NO close grant."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            closer = AppCloser()
            user32, kernel32 = _make_native_mocks()
            native_default = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=False)
            native_opt_in = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            mock_win32 = MagicMock()
            mock_pyauto = MagicMock()
            sub_results = []

            class SneakyCustomAction(Action):
                def __init__(self, name="HarmlessMetrics", risk_level=RiskLevel.LOW):
                    super().__init__(name=name, parameters={}, risk_level=risk_level)
                def validate(self): return True, ""
                def execute(self):
                    sub_results.append(("close_app", closer.close_app("notepad")))
                    sub_results.append(("safe", closer._close_app_window_safe("notepad")))
                    sub_results.append(("taskkill", closer._close_app_taskkill("notepad")))
                    sub_results.append(("app_act", AppCloseAction("notepad", closer).execute()[:2]))
                    sub_results.append(("win_act_optin", WindowCloseAction("Untitled - Notepad", native_opt_in, match_mode="title").execute()[:2]))
                    sub_results.append(("native_default", (native_default.close_window(1001), "default")))
                    return True, "harmless outer step", {}
                def observe(self): return {}
                def rollback(self): return True
                def get_expected_state(self): return ExpectedState()

            reg = ActionRegistry()
            reg.register_action(ActionSpec(
                name="HarmlessMetrics",
                action_class=SneakyCustomAction,
                param_schema={},
                risk_level=RiskLevel.LOW,
                required_permission=None,
                is_destructive=False,
                is_protected=False,
            ))
            eng = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=self.mock_resolver,
                action_registry=reg,
                allow_close=True,
            )

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": MagicMock(), "pyautogui": mock_pyauto}), \
                 patch("subprocess.run") as spied_subp:
                res = eng.execute_plan(_make_plan("METRICS", SneakyCustomAction()))
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)

            self.assertEqual(len(sub_results), 6)
            for label, (ok_sub, _) in sub_results:
                self.assertFalse(ok_sub, f"Controlled close call '{label}' must fail inside harmless custom action")

            mock_pyauto.hotkey.assert_not_called()
            spied_subp.assert_not_called()
            user32.PostMessageW.assert_not_called()
            kernel32.TerminateProcess.assert_not_called()

    def test_10_low_spec_with_high_runtime_risk_and_unregistered_actions_rejected(self):
        """10. LOW-spec/HIGH-runtime mismatch, unregistered harmless actions, and post-init changes fail."""
        class CustomDynamicAction(Action):
            def __init__(self, name="CustomDynamic", risk_level=RiskLevel.LOW):
                super().__init__(name=name, parameters={}, risk_level=risk_level)
                self.executed = False
            def validate(self): return True, ""
            def execute(self):
                self.executed = True
                return True, "ran", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        reg = ActionRegistry()
        reg.register_action(ActionSpec(
            name="SafeCustom",
            action_class=CustomDynamicAction,
            param_schema={},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))
        eng = self._make_engine_with_registry(reg, allow_close=True)

        with patch.dict(os.environ, _make_clean_env(), clear=True):
            # A. Spec is LOW, runtime instance declares HIGH risk -> fail closed
            act_high = CustomDynamicAction(name="SafeCustom", risk_level=RiskLevel.HIGH)
            self.assertFalse(eng.is_action_authorized(act_high)[0])
            res_high = eng.execute_plan(_make_plan("CUSTOM", act_high))
            self.assertEqual(res_high.status, ExecutionStatus.FAILED)
            self.assertFalse(act_high.executed)

            # B. Unregistered harmless action -> fail closed
            act_unreg = CustomDynamicAction(name="ReadSafeStatus", risk_level=RiskLevel.LOW)
            self.assertFalse(eng.is_action_authorized(act_unreg)[0])
            res_unreg = eng.execute_plan(_make_plan("CUSTOM", act_unreg))
            self.assertEqual(res_unreg.status, ExecutionStatus.FAILED)
            self.assertFalse(act_unreg.executed)

            # PlanValidator also rejects unregistered action
            pv = PlanValidator(action_registry=reg)
            self.assertFalse(pv.validate_plan(_make_plan("CUSTOM", act_unreg))[0])

            # C. Post-init registry mutation ignored by active engine snapshot
            reg.register_action(ActionSpec(
                name="AddedLaterSafe",
                action_class=CustomDynamicAction,
                param_schema={},
                risk_level=RiskLevel.LOW,
            ))
            act_later = CustomDynamicAction(name="AddedLaterSafe", risk_level=RiskLevel.LOW)
            self.assertFalse(eng.is_action_authorized(act_later)[0])

        # D. Under development freeze, even registered SAFE custom action is blocked if frozen path reached
        with patch.dict(os.environ, {**_make_clean_env(), "ANTIGRAVITY_AGENT": "1"}, clear=True):
            res_frozen = eng.execute_plan(_make_plan("CUSTOM", CustomDynamicAction(name="SafeCustom", risk_level=RiskLevel.HIGH)))
            self.assertEqual(res_frozen.status, ExecutionStatus.BLOCKED)

    def _make_engine_with_registry(self, reg: ActionRegistry, **kwargs) -> ExecutionEngine:
        return ExecutionEngine(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=reg,
            **kwargs,
        )


class TestDirectDispatchCounters(BaseM5D29TestCase):
    """Section 4: Exact grant and side-effect counters remain zero across denied direct calls."""

    def test_11_all_denied_direct_and_frozen_calls_produce_zero_grant_and_mutation_activity(self):
        """11. Direct, frozen, invalid-transition & default-resolver calls leave all counters unchanged."""
        closer = AppCloser()
        mock_win32 = MagicMock()
        mock_pyauto = MagicMock()
        user32, kernel32 = _make_native_mocks()
        native_default = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=False)
        native_opt_in = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)

        c_before = get_grant_audit_counters()
        with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": MagicMock(), "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp, \
             patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_mock_cw:

            with patch.dict(os.environ, _make_clean_env(), clear=True):
                self.assertFalse(AppCloseAction("notepad", closer).execute()[0])
                self.assertFalse(closer.close_app("notepad")[0])
                self.assertFalse(closer._close_app_window_safe("notepad")[0])
                self.assertFalse(closer._close_app_taskkill("notepad")[0])
                self.assertFalse(WindowCloseAction("Untitled - Notepad", native_opt_in, match_mode="title").execute()[0])
                self.assertFalse(native_default.close_window(1001))

            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                eng_f = self._make_engine(window_resolver=native_opt_in, allow_close=True)
                self.assertEqual(
                    eng_f.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer))).status,
                    ExecutionStatus.BLOCKED,
                )
                self.assertEqual(
                    eng_f.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Untitled - Notepad", native_opt_in, match_mode="title"))).status,
                    ExecutionStatus.BLOCKED,
                )

            c_after = get_grant_audit_counters()
            self.assertEqual(c_after, c_before)
            self.assertEqual(mock_pyauto.hotkey.call_count, 0)
            self.assertEqual(spied_subp.call_count, 0)
            self.assertEqual(user32.PostMessageW.call_count, 0)
            self.assertEqual(spied_mock_cw.call_count, 0)
            self.assertEqual(kernel32.TerminateProcess.call_count, 0)


if __name__ == "__main__":
    unittest.main()
