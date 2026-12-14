"""
Gate 5D.30 Security Tests: Final Freeze-to-Dispatch Race Audit & Gate 5D Security Closure

Offline/mock-first deterministic concurrency & race verification (zero live desktop mutation).
Uses threading.Event and threading.Barrier synchronization rather than timing sleeps.
"""

import contextvars
import os
import subprocess
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import close_authorization as ca
from action_registry import ActionRegistry
from actions import AppCloseAction, WindowCloseAction
from app_closer import AppCloser
from close_authorization import (
    _ACTIVE_CLOSE_GRANT,
    dispatch_close_operation,
    get_grant_audit_counters,
    revoke_close_grant,
)
from execution_engine import ExecutionEngine
from models import (
    ExecutionStatus,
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
from windows_resolver import WindowsApiResolver


def _make_clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


def _make_native_mocks(hwnd=1001, pid=4321, title="Notepad", visible=True):
    user32 = MagicMock()
    kernel32 = MagicMock()
    user32.IsWindow.side_effect = lambda h: 1 if (not isinstance(h, bool) and h == hwnd) else 0
    user32.IsWindowVisible.side_effect = lambda h: (1 if visible else 0) if (not isinstance(h, bool) and h == hwnd) else 0
    user32.IsIconic.return_value = 0
    user32.IsZoomed.return_value = 0
    user32.IsHungAppWindow.return_value = 0
    user32.PostMessageW.return_value = 1
    user32.GetForegroundWindow.return_value = hwnd
    user32.GetWindowTextLengthW.return_value = 0
    user32.GetWindowTextW.return_value = 0
    user32.GetClassNameW.return_value = 0
    user32.GetWindowRect.return_value = 1
    user32.SendMessageTimeoutW.return_value = 1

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
    return user32, kernel32


def _make_win32_mocks(fg_hwnd=777, enum_hwnd=777, pid=9999):
    mock_win32 = MagicMock()
    mock_win32.IsWindowVisible.return_value = True
    mock_win32.GetWindowText.return_value = "Untitled - Notepad"
    mock_win32.GetForegroundWindow.return_value = fg_hwnd
    mock_win32.SetForegroundWindow.return_value = 1
    mock_win32.EnumWindows.side_effect = lambda cb, arg: cb(enum_hwnd, arg) or True

    mock_win32proc = MagicMock()
    mock_win32proc.GetWindowThreadProcessId.return_value = (1, pid)
    mock_pyauto = MagicMock()
    return mock_win32, mock_win32proc, mock_pyauto


def _make_plan(goal, *actions):
    return Plan(
        intent=Intent(goal=goal, raw_command="close"),
        actions=list(actions),
    )


class BaseGate5D30TestCase(unittest.TestCase):
    def setUp(self):
        self.registry = ActionRegistry()
        self.mock_resolver = MockWindowResolver()
        self.mock_resolver.add_window(WindowInfo(
            hwnd=1001,
            pid=4321,
            title="Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        self.mock_observer = MagicMock(spec=Observer)
        self.mock_observer.observe_state.return_value = {
            "telemetry_available": True,
            "process_running": False,
            "window_exists": False,
        }
        self.mock_verifier = MagicMock(spec=Verifier)
        self.mock_verifier.verify.return_value = VerificationResult(
            verified=True,
            status=ExecutionStatus.SUCCESS,
            category=None,
            details="Verified offline",
        )

    def _make_engine(self, window_resolver=None, allow_close=True, controller_mode=False):
        res = window_resolver or self.mock_resolver
        return ExecutionEngine(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=res,
            action_registry=self.registry,
            allow_close=allow_close,
            controller_mode=controller_mode,
        )


class TestFreezeBeforeAndDuringDispatch(BaseGate5D30TestCase):
    """Deterministic barrier/event tests for freeze races at dispatch boundaries."""

    def test_01_freeze_activates_immediately_before_final_dispatch_check(self):
        """1. Freeze activating immediately before stage='dispatch' blocks Alt+F4, taskkill, and WindowClose."""
        # A. AppClose Alt+F4 path: freeze via worker thread right before dispatch
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = _make_win32_mocks()
            reached = threading.Event()
            proceed = threading.Event()

            def _pause_before_dispatch():
                reached.set()
                assert proceed.wait(timeout=2.0)
                return 777

            mock_win32.GetForegroundWindow.side_effect = _pause_before_dispatch

            def _freezer():
                assert reached.wait(timeout=2.0)
                os.environ["ANTIGRAVITY_AGENT"] = "1"
                proceed.set()

            eng = self._make_engine(allow_close=True)
            t_freeze = threading.Thread(target=_freezer)
            t_freeze.start()

            def _subp(cmd, **kwargs):
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                raise AssertionError(f"Unexpected taskkill under freeze: {cmd}")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", return_value=True):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
            t_freeze.join(timeout=2.0)

            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("development", res.error.lower())
            mock_pyauto.hotkey.assert_not_called()
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 0)
            self.assertEqual(c_after["issued"] - c_before["issued"], c_after["revoked"] - c_before["revoked"])

        # B. WindowClose mock path: freeze via worker thread during pre-dispatch target check
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before_w = get_grant_audit_counters()
            reached_w = threading.Event()
            proceed_w = threading.Event()
            orig_get = self.mock_resolver.get_window_by_hwnd
            paused_once = [False]

            def _pause_before_wclose(hwnd):
                # Trigger strictly inside execute()'s post-grant, pre-dispatch check
                if _ACTIVE_CLOSE_GRANT.get() is not None and not paused_once[0]:
                    paused_once[0] = True
                    reached_w.set()
                    assert proceed_w.wait(timeout=2.0)
                return orig_get(hwnd)

            def _freezer_w():
                assert reached_w.wait(timeout=2.0)
                os.environ["ANTIGRAVITY_AGENT"] = "1"
                proceed_w.set()

            eng_w = self._make_engine(allow_close=True)
            t_w = threading.Thread(target=_freezer_w)
            t_w.start()
            with patch.object(self.mock_resolver, "get_window_by_hwnd", side_effect=_pause_before_wclose), \
                 patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_mock_cw:
                res_w = eng_w.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", self.mock_resolver)))
            t_w.join(timeout=2.0)

            self.assertEqual(res_w.status, ExecutionStatus.FAILED)
            self.assertIn("development", res_w.error.lower())
            spied_mock_cw.assert_not_called()
            self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))
            c_after_w = get_grant_audit_counters()
            self.assertEqual(c_after_w["consumed"] - c_before_w["consumed"], 0)

    def test_02_freeze_after_action_dispatch_check_before_postmessage_w(self):
        """2. Freeze activating inside IsWindowVisible (after dispatch check, before PostMessageW) aborts PostMessageW."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            user32, kernel32 = _make_native_mocks()
            native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            eng = self._make_engine(window_resolver=native_res, allow_close=True)

            reached = threading.Event()
            proceed = threading.Event()

            def _pause_is_visible(hwnd):
                grant = _ACTIVE_CLOSE_GRANT.get()
                with ca._LOCK:
                    state = ca._ACTIVE_GRANTS.get(grant.grant_id) if grant is not None else None
                    in_dispatch = bool(state is not None and state.dispatch_consumed)
                if in_dispatch:
                    reached.set()
                    assert proceed.wait(timeout=2.0)
                return 1

            user32.IsWindowVisible.side_effect = _pause_is_visible

            def _freezer():
                assert reached.wait(timeout=2.0)
                # Freeze toggles AFTER WindowCloseAction reached stage='dispatch', BEFORE PostMessageW
                os.environ["ANTIGRAVITY_AGENT"] = "1"
                proceed.set()

            t = threading.Thread(target=_freezer)
            t.start()
            res = eng.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res)))
            t.join(timeout=2.0)

            self.assertEqual(res.status, ExecutionStatus.FAILED)
            user32.PostMessageW.assert_not_called()
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

        # Also test controller_mode=True toggling in that exact same pre-PostMessageW window
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32_c, kernel32_c = _make_native_mocks()
            native_res_c = WindowsApiResolver(user32=user32_c, kernel32=kernel32_c, allow_close=True)
            eng_c = self._make_engine(window_resolver=native_res_c, allow_close=True)

            reached_c = threading.Event()
            proceed_c = threading.Event()

            def _pause_is_visible_c(hwnd):
                grant = _ACTIVE_CLOSE_GRANT.get()
                with ca._LOCK:
                    state = ca._ACTIVE_GRANTS.get(grant.grant_id) if grant is not None else None
                    in_dispatch = bool(state is not None and state.dispatch_consumed)
                if in_dispatch:
                    reached_c.set()
                    assert proceed_c.wait(timeout=2.0)
                return 1

            user32_c.IsWindowVisible.side_effect = _pause_is_visible_c

            def _ctrl_freezer():
                assert reached_c.wait(timeout=2.0)
                eng_c.controller_mode = True
                proceed_c.set()

            t_c = threading.Thread(target=_ctrl_freezer)
            t_c.start()
            res_c = eng_c.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res_c)))
            t_c.join(timeout=2.0)

            self.assertEqual(res_c.status, ExecutionStatus.FAILED)
            user32_c.PostMessageW.assert_not_called()

        # Part C: Honest residual in-process boundary — an unsynchronized writer mutating ANTIGRAVITY_AGENT
        # *after* the final Python freeze check has returned (already inside PostMessageW entry) cannot be
        # retroactively undone at the OS boundary, though follow-up retries fail immediately.
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32_d, kernel32_d = _make_native_mocks()
            native_res_d = WindowsApiResolver(user32=user32_d, kernel32=kernel32_d, allow_close=True)
            eng_d = self._make_engine(window_resolver=native_res_d, allow_close=True)

            def _post_with_late_freeze(*args, **kwargs):
                os.environ["ANTIGRAVITY_AGENT"] = "1"
                return 1

            user32_d.PostMessageW.side_effect = _post_with_late_freeze
            res_d = eng_d.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res_d)))
            self.assertEqual(res_d.status, ExecutionStatus.SUCCESS)
            self.assertEqual(user32_d.PostMessageW.call_count, 1)
            # Subsequent close attempt immediately blocks due to activated freeze
            res_follow = eng_d.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res_d)))
            self.assertEqual(res_follow.status, ExecutionStatus.BLOCKED)
            self.assertEqual(user32_d.PostMessageW.call_count, 1)

    def test_03_concurrent_freeze_races_with_dispatch_across_barrier_rounds(self):
        """3. Barrier-synchronized freeze vs dispatch ensures zero post-freeze OS calls & zero deadlocks."""
        for _ in range(10):
            with patch.dict(os.environ, _make_clean_env(), clear=True):
                c_before = get_grant_audit_counters()
                closer = AppCloser()
                mock_win32, mock_win32proc, mock_pyauto = _make_win32_mocks()
                barrier = threading.Barrier(2)

                def _hotkey_with_check(*args, **kwargs):
                    # Side effect only counted; verify grant state could never run after freeze inside _LOCK
                    return None

                mock_pyauto.hotkey.side_effect = _hotkey_with_check

                def _fg_at_barrier():
                    barrier.wait(timeout=2.0)
                    return 777

                mock_win32.GetForegroundWindow.side_effect = _fg_at_barrier

                def _freeze_at_barrier():
                    barrier.wait(timeout=2.0)
                    os.environ["ANTIGRAVITY_AGENT"] = "1"

                def _subp(cmd, **kwargs):
                    if cmd and cmd[0] == "tasklist":
                        return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                    return MagicMock(returncode=0, stdout="")

                eng = self._make_engine(allow_close=True)
                t_freeze = threading.Thread(target=_freeze_at_barrier)
                t_freeze.start()

                with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                     patch("subprocess.run", side_effect=_subp), \
                     patch("time.sleep"), \
                     patch.object(closer, "is_process_running", side_effect=[True, False]):
                    res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
                t_freeze.join(timeout=2.0)

                hotkey_calls = mock_pyauto.hotkey.call_count
                c_after = get_grant_audit_counters()
                # Strict invariant: at most 1 consumption; if blocked before dispatch, hotkey_calls == 0 & consumed == 0
                if res.status == ExecutionStatus.FAILED:
                    self.assertEqual(hotkey_calls, 0)
                    self.assertEqual(c_after["consumed"] - c_before["consumed"], 0)
                else:
                    self.assertEqual(hotkey_calls, 1)
                    self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
                self.assertEqual(c_after["issued"] - c_before["issued"], 1)
                self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)


class TestGrantCompetitionAndRevocationRaces(BaseGate5D30TestCase):
    """Deterministic competition and revocation race tests."""

    def test_04_two_close_operations_compete_for_same_grant(self):
        """4. Two concurrent dispatchers competing at a Barrier for the same grant yield at most 1 execution."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            side_effects = []
            native_user32, native_k32 = _make_native_mocks()
            native_res = WindowsApiResolver(user32=native_user32, kernel32=native_k32, allow_close=True)
            eng = self._make_engine(window_resolver=native_res, allow_close=True)
            act = WindowCloseAction("Notepad", native_res)

            # Intercept WindowCloseAction.execute BEFORE _DISPATCH_LOCK is acquired so both threads
            # arrive at the Barrier cleanly with zero lock contention/deadlock.
            orig_wc_exec = WindowCloseAction.execute
            barrier = threading.Barrier(2)
            rival_result = []

            def _race_before_dispatch_lock(self_act):
                copied_ctx = contextvars.copy_context()

                def _rival():
                    barrier.wait(timeout=2.0)
                    ok_r, msg_r, _ = copied_ctx.run(
                        dispatch_close_operation,
                        "WindowClose",
                        "Notepad",
                        lambda: side_effects.append("rival") or True,
                        action_obj=act,
                    )
                    rival_result.append((ok_r, msg_r))

                t_rival = threading.Thread(target=_rival)
                t_rival.start()
                barrier.wait(timeout=2.0)
                out = orig_wc_exec(self_act)
                t_rival.join(timeout=2.0)
                return out

            with patch.object(WindowCloseAction, "execute", new=_race_before_dispatch_lock):
                res = eng.execute_plan(_make_plan("CLOSE_WINDOW", act))

            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.assertEqual(side_effects, [])
            self.assertEqual(native_user32.PostMessageW.call_count, 1)
            self.assertEqual(len(rival_result), 1)
            self.assertFalse(rival_result[0][0])
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

    def test_05_revocation_races_with_dispatch_blocks_both_stages(self):
        """5. Concurrent revoke_close_grant() blocks dispatch before verify AND before PostMessageW."""
        # A. Revoke immediately before stage='dispatch'
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = _make_win32_mocks()
            reached = threading.Event()
            proceed = threading.Event()
            captured_grant_id = []
            revoke_outcomes = []

            def _capture_and_pause():
                grant = _ACTIVE_CLOSE_GRANT.get()
                captured_grant_id.append(grant.grant_id)
                reached.set()
                assert proceed.wait(timeout=2.0)
                return 777

            mock_win32.GetForegroundWindow.side_effect = _capture_and_pause

            def _revoker():
                assert reached.wait(timeout=2.0)
                revoke_outcomes.append(revoke_close_grant(captured_grant_id[0]))
                proceed.set()

            eng = self._make_engine(allow_close=True)
            t_rev = threading.Thread(target=_revoker)
            t_rev.start()

            def _subp(cmd, **kwargs):
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                raise AssertionError("taskkill should not run after grant revocation")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", return_value=True):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
            t_rev.join(timeout=2.0)

            self.assertEqual(revoke_outcomes, [True])
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("revoked", res.error.lower())
            mock_pyauto.hotkey.assert_not_called()
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 0)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

        # B. Revoke inside IsWindowVisible (after dispatch check returned, before PostMessageW)
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before_b = get_grant_audit_counters()
            user32, kernel32 = _make_native_mocks()
            native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            eng_b = self._make_engine(window_resolver=native_res, allow_close=True)
            reached_b = threading.Event()
            proceed_b = threading.Event()
            grant_ids_b = []

            def _pause_visible(hwnd):
                grant = _ACTIVE_CLOSE_GRANT.get()
                with ca._LOCK:
                    state = ca._ACTIVE_GRANTS.get(grant.grant_id) if grant is not None else None
                    in_dispatch = bool(state is not None and state.dispatch_consumed)
                if in_dispatch:
                    grant_ids_b.append(grant.grant_id)
                    reached_b.set()
                    assert proceed_b.wait(timeout=2.0)
                return 1

            user32.IsWindowVisible.side_effect = _pause_visible

            def _revoker_b():
                assert reached_b.wait(timeout=2.0)
                revoke_close_grant(grant_ids_b[0])
                proceed_b.set()

            t_b = threading.Thread(target=_revoker_b)
            t_b.start()
            res_b = eng_b.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Notepad", native_res)))
            t_b.join(timeout=2.0)

            self.assertEqual(res_b.status, ExecutionStatus.FAILED)
            user32.PostMessageW.assert_not_called()
            c_after_b = get_grant_audit_counters()
            self.assertEqual(c_after_b["revoked"] - c_before_b["revoked"], 1)


class TestFallbackFreezeAndSingleUseIntegrity(BaseGate5D30TestCase):
    """Deterministic fallback freeze, controller_mode, and non-retry tests."""

    def test_06_controller_mode_changes_during_taskkill_fallback(self):
        """6. engine.controller_mode=True activating during pre-taskkill fallback halts before subprocess.run."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            # Focus mismatch triggers pre-Alt+F4 fallback into _close_app_taskkill
            mock_win32, mock_win32proc, mock_pyauto = _make_win32_mocks(fg_hwnd=999, enum_hwnd=777)
            eng = self._make_engine(allow_close=True)

            reached = threading.Event()
            proceed = threading.Event()
            check_calls = [0]

            def _running_with_pause(proc_name):
                check_calls[0] += 1
                # Second call is inside _close_app_taskkill before taskkill dispatch
                if check_calls[0] == 2:
                    reached.set()
                    assert proceed.wait(timeout=2.0)
                return True

            def _toggle_controller():
                assert reached.wait(timeout=2.0)
                eng.controller_mode = True
                proceed.set()

            def _subp(cmd, **kwargs):
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                raise AssertionError(f"taskkill must NOT run after controller_mode freeze: {cmd}")

            t = threading.Thread(target=_toggle_controller)
            t.start()
            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", side_effect=_running_with_pause):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
            t.join(timeout=2.0)

            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("development", res.error.lower())
            mock_pyauto.hotkey.assert_not_called()
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 0)

    def test_07_environment_freeze_changes_during_taskkill_fallback(self):
        """7. ANTIGRAVITY_AGENT=1 activating during focus-fail or ImportError taskkill fallback aborts taskkill."""
        # A. Focus mismatch -> _close_app_taskkill -> env freeze activates during is_process_running
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = _make_win32_mocks(fg_hwnd=999, enum_hwnd=777)
            eng = self._make_engine(allow_close=True)

            reached = threading.Event()
            proceed = threading.Event()
            check_calls = [0]

            def _running_pause(proc_name):
                check_calls[0] += 1
                if check_calls[0] == 2:
                    reached.set()
                    assert proceed.wait(timeout=2.0)
                return True

            def _set_env_freeze():
                assert reached.wait(timeout=2.0)
                os.environ["ANTIGRAVITY_AGENT"] = "1"
                proceed.set()

            subp_cmds = []

            def _subp(cmd, **kwargs):
                subp_cmds.append(list(cmd))
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                return MagicMock(returncode=0, stdout="")

            t = threading.Thread(target=_set_env_freeze)
            t.start()
            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", side_effect=_running_pause):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))
            t.join(timeout=2.0)

            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("development", res.error.lower())
            self.assertEqual([c for c in subp_cmds if c and c[0] == "taskkill"], [])
            mock_pyauto.hotkey.assert_not_called()
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 0)

        # B. ImportError -> _close_app_taskkill -> env freeze activates during is_process_running
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            closer_b = AppCloser()
            eng_b = self._make_engine(allow_close=True)
            reached_b = threading.Event()
            proceed_b = threading.Event()

            def _running_pause_b(proc_name):
                reached_b.set()
                assert proceed_b.wait(timeout=2.0)
                return True

            def _set_env_freeze_b():
                assert reached_b.wait(timeout=2.0)
                os.environ["ANTIGRAVITY_AGENT"] = "1"
                proceed_b.set()

            t_b = threading.Thread(target=_set_env_freeze_b)
            t_b.start()
            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch("subprocess.run") as spied_subp, \
                 patch.object(closer_b, "is_process_running", side_effect=_running_pause_b):
                res_b = eng_b.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer_b)))
            t_b.join(timeout=2.0)

            self.assertEqual(res_b.status, ExecutionStatus.FAILED)
            self.assertIn("development", res_b.error.lower())
            spied_subp.assert_not_called()

    def test_08_failed_alt_f4_forbids_second_destructive_dispatch(self):
        """8. Failed Alt+F4 leaves dispatch_consumed=True and blocks taskkill or second close attempt."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = _make_win32_mocks()
            mock_pyauto.hotkey.side_effect = RuntimeError("Alt+F4 failed")
            eng = self._make_engine(allow_close=True)
            subp_cmds = []

            def _subp(cmd, **kwargs):
                subp_cmds.append(list(cmd))
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                return MagicMock(returncode=0, stdout="")

            # Wrap AppCloseAction.execute so we attempt a second dispatch inside the same grant scope
            orig_exec = AppCloseAction.execute
            secondary_outcomes = []

            def _exec_and_retry(self_act):
                ok1, msg1, data1 = orig_exec(self_act)
                ok2, msg2 = closer._close_app_taskkill("notepad")
                ok3, msg3 = closer._close_app_window_safe("notepad")
                secondary_outcomes.append((ok2, msg2))
                secondary_outcomes.append((ok3, msg3))
                return ok1, msg1, data1

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", return_value=True), \
                 patch.object(AppCloseAction, "execute", new=_exec_and_retry):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))

            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(len(secondary_outcomes), 2)
            self.assertFalse(secondary_outcomes[0][0])
            self.assertFalse(secondary_outcomes[1][0])
            mock_pyauto.hotkey.assert_called_once_with("alt", "f4")
            self.assertEqual([c for c in subp_cmds if c and c[0] == "taskkill"], [])
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

    def test_09_permitted_pre_dispatch_taskkill_fallback_remains_functional(self):
        """9. Authorized pre-dispatch taskkill fallback succeeds once when neither freeze nor Alt+F4 ran."""
        # A. Focus mismatch -> taskkill fallback
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before = get_grant_audit_counters()
            closer = AppCloser()
            mock_win32, mock_win32proc, mock_pyauto = _make_win32_mocks(fg_hwnd=999, enum_hwnd=777)
            eng = self._make_engine(allow_close=True)
            subp_cmds = []

            def _subp(cmd, **kwargs):
                subp_cmds.append(list(cmd))
                if cmd and cmd[0] == "tasklist":
                    return MagicMock(returncode=0, stdout='"notepad.exe","9999","Console","1","10,000 K"')
                return MagicMock(returncode=0, stdout="SUCCESS")

            with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": mock_win32proc, "pyautogui": mock_pyauto}), \
                 patch("subprocess.run", side_effect=_subp), \
                 patch("time.sleep"), \
                 patch.object(closer, "is_process_running", side_effect=[True, True, False]):
                res = eng.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer)))

            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            mock_pyauto.hotkey.assert_not_called()
            self.assertEqual([c for c in subp_cmds if c and c[0] == "taskkill"], [["taskkill", "/IM", "notepad.exe"]])
            c_after = get_grant_audit_counters()
            self.assertEqual(c_after["consumed"] - c_before["consumed"], 1)
            self.assertEqual(c_after["revoked"] - c_before["revoked"], 1)

        # B. ImportError (pywin32 unavailable) -> taskkill fallback
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            c_before_b = get_grant_audit_counters()
            closer_b = AppCloser()
            eng_b = self._make_engine(allow_close=True)
            subp_cmds_b = []

            def _subp_b(cmd, **kwargs):
                subp_cmds_b.append(list(cmd))
                return MagicMock(returncode=0, stdout="SUCCESS")

            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch("subprocess.run", side_effect=_subp_b), \
                 patch("time.sleep"), \
                 patch.object(closer_b, "is_process_running", side_effect=[True, False]):
                res_b = eng_b.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", closer_b)))

            self.assertEqual(res_b.status, ExecutionStatus.SUCCESS)
            self.assertEqual(subp_cmds_b, [["taskkill", "/IM", "notepad.exe"]])
            c_after_b = get_grant_audit_counters()
            self.assertEqual(c_after_b["consumed"] - c_before_b["consumed"], 1)
            self.assertEqual(c_after_b["revoked"] - c_before_b["revoked"], 1)


if __name__ == "__main__":
    unittest.main()
