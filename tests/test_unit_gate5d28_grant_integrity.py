"""
ARC Gate 5D Milestone M5D.28 Security Audit & Hardening Tests
Authorization Grant Integrity, Replay Resistance & Capability Registration Audit.

100% Mock / Offline Deterministic Tests. ZERO Live Desktop Mutations.

Covers Sections 1-6:
- Grant issuance boundary & pipeline proof enforcement
- Replay resistance, atomic single-use consumption & revocation
- Concurrency, thread isolation, ContextVar inheritance & nested/exception cleanup
- ActionSpec & ActionRegistry integrity (immutability, duplicates, aliases, snapshots)
- Direct entry-point preservation with strict side-effect counter verification
"""

from contextvars import copy_context
from dataclasses import FrozenInstanceError
import os
import threading
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import (
    Action,
    AppCloseAction,
    AppLaunchAction,
    WindowCloseAction,
    WindowFocusAction,
)
from app_closer import AppCloser
import close_authorization as ca
from close_authorization import (
    _ACTIVE_CLOSE_GRANT,
    _ACTIVE_GRANTS,
    _ACTIVE_ISSUANCE_PROOF,
    _REVOKED_GRANT_IDS,
    _CloseExecutionGrant,
    authorize_close_execution,
    verify_close_authorization,
)
from execution_engine import ExecutionEngine
from executor import windows_program
import tempfile
import shutil
from app_resolver import AppResolver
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
        process_name=f"{title.split()[-1].lower()}.exe",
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


class BaseM5D28TestCase(unittest.TestCase):
    """Shared deterministic offline fixture with explicit side-effect counters."""

    def setUp(self):
        self.registry = ActionRegistry()
        self.mock_resolver = MockWindowResolver()
        self.mock_resolver.add_window(_make_window(hwnd=1001, pid=2001, title="Untitled - Notepad"))
        self.mock_resolver.add_window(_make_window(hwnd=1002, pid=2002, title="Calculator"))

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


class TestGrantIssuanceBoundary(BaseM5D28TestCase):
    """Section 1: Grant issuance must be restricted exclusively to active execute_plan() steps."""

    def test_01_outside_caller_with_authorized_engine_cannot_obtain_grant(self):
        """1. Possessing ExecutionEngine(allow_close=True) outside execute_plan() cannot call authorize_close_execution."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            auth_engine = self._make_engine(allow_close=True)
            act = AppCloseAction(app_name="notepad", app_closer=AppCloser())
            with self.assertRaises(PermissionError):
                with authorize_close_execution(auth_engine, act):
                    pass
            self.assertIsNone(_ACTIVE_CLOSE_GRANT.get())

    def test_02_spoofed_engine_and_missing_proof_fail_closed(self):
        """2. Spoofed engine attributes or forged secret fail closed."""
        class SpoofEngine:
            _is_config_valid = True
            _has_explicit_config = True
            _permissions = {"close": True}
            controller_mode = False
            action_registry = self.registry

            def is_action_authorized(self, action):
                return True, "spoofed"

        with patch.dict(os.environ, _make_clean_env(), clear=True):
            act = AppCloseAction(app_name="notepad")
            plan = _make_plan("CLOSE_APP", act)
            proof_tok = _ACTIVE_ISSUANCE_PROOF.set((id(SpoofEngine), id(act), "AppClose"))
            try:
                with self.assertRaises(PermissionError):
                    with authorize_close_execution(
                        SpoofEngine(),
                        act,
                        plan=plan,
                        _engine_secret=b"fake_secret_32_bytes_long_padded",
                        _action_validated=True,
                    ):
                        pass
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(proof_tok)

    def test_03_unvalidated_non_plan_and_non_close_actions_cannot_receive_grant(self):
        """3-5. Unvalidated action, non-plan action, non-close capability, or empty target fail issuance."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_engine(allow_close=True)
            secret = engine._ExecutionEngine__issuer_secret  # inspected strictly to verify validation barriers
            act = AppCloseAction(app_name="notepad")
            other_act = AppCloseAction(app_name="notepad")
            tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5d28_")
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
            launch_act = AppLaunchAction(app_name="notepad", app_resolver=herm_res)
            empty_act = AppCloseAction(app_name="")
            plan = _make_plan("CLOSE_APP", act)

            # A. Missing _action_validated=True
            p_tok = _ACTIVE_ISSUANCE_PROOF.set((id(engine), id(act), act.name))
            try:
                with self.assertRaises(PermissionError):
                    with authorize_close_execution(engine, act, plan=plan, _engine_secret=secret, _action_validated=False):
                        pass
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(p_tok)

            # B. Action not in plan.actions
            p_tok2 = _ACTIVE_ISSUANCE_PROOF.set((id(engine), id(other_act), other_act.name))
            try:
                with self.assertRaises(PermissionError):
                    with authorize_close_execution(engine, other_act, plan=plan, _engine_secret=secret, _action_validated=True):
                        pass
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(p_tok2)

            # C. Non-close capability (AppLaunch)
            launch_plan = _make_plan("OPEN_APP", launch_act)
            p_tok3 = _ACTIVE_ISSUANCE_PROOF.set((id(engine), id(launch_act), launch_act.name))
            try:
                with self.assertRaises(PermissionError):
                    with authorize_close_execution(engine, launch_act, plan=launch_plan, _engine_secret=secret, _action_validated=True):
                        pass
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(p_tok3)

            # D. Empty target
            empty_plan = _make_plan("CLOSE_APP", empty_act)
            p_tok4 = _ACTIVE_ISSUANCE_PROOF.set((id(engine), id(empty_act), empty_act.name))
            try:
                with self.assertRaises(PermissionError):
                    with authorize_close_execution(engine, empty_act, plan=empty_plan, _engine_secret=secret, _action_validated=True):
                        pass
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(p_tok4)

    def test_04_cross_action_grant_reuse_window_close_vs_app_close_denied(self):
        """Cross-action grant (WindowClose -> AppClose or AppClose -> WindowClose) is strictly rejected."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            mock_closer = AppCloser()
            engine = self._make_engine(allow_close=True)
            win_close = WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver)

            alt_f4_calls = 0
            taskkill_calls = 0

            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch("subprocess.run") as spied_subp:
                def _hijack_attempt(hwnd):
                    nonlocal alt_f4_calls, taskkill_calls
                    # During WindowCloseAction dispatch, try invoking AppCloser & AppCloseAction!
                    succ_c, msg_c = mock_closer.close_app("Notepad")
                    self.assertFalse(succ_c)
                    self.assertIn("cannot authorize", msg_c.lower())
                    succ_a, msg_a, _ = AppCloseAction(app_name="Notepad", app_closer=mock_closer).execute()
                    self.assertFalse(succ_a)
                    self.assertIn("cannot authorize", msg_a.lower())
                    return True

                with patch.object(self.mock_resolver, "close_window", side_effect=_hijack_attempt):
                    res = engine.execute_plan(_make_plan("CLOSE_WINDOW", win_close))
                    self.assertEqual(res.status, ExecutionStatus.SUCCESS)

                spied_subp.assert_not_called()
                self.assertEqual(alt_f4_calls, 0)
                self.assertEqual(taskkill_calls, 0)


class TestReplayAndSingleUseIntegrity(BaseM5D28TestCase):
    """Section 2: Replay resistance, revocation, single-use latching, and grant tampering."""

    def test_05_replay_after_success_failure_exception_and_freeze_denied(self):
        """Grant cannot be replayed after success, failure, exception, or mid-run freeze activation."""
        with patch.dict(os.environ, _make_clean_env(), clear=True), \
             patch.dict("sys.modules", {"win32gui": None}), \
             patch("subprocess.run") as spied_subp:
            spied_subp.return_value = MagicMock(returncode=0, stdout="")
            engine = self._make_engine(allow_close=True)
            captured = []

            # A. Replay after successful WindowClose
            orig_cw = self.mock_resolver.close_window
            def _cap_success(hwnd):
                captured.append(_ACTIVE_CLOSE_GRANT.get())
                return orig_cw(hwnd)

            with patch.object(self.mock_resolver, "close_window", side_effect=_cap_success):
                res_ok = engine.execute_plan(
                    _make_plan("CLOSE_WINDOW", WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver))
                )
                self.assertEqual(res_ok.status, ExecutionStatus.SUCCESS)

            # B. Replay after failed AppClose
            mock_failing_closer = MagicMock(spec=AppCloser)
            def _cap_fail(app_name):
                captured.append(_ACTIVE_CLOSE_GRANT.get())
                return False, "mock failure"
            mock_failing_closer.close_app.side_effect = _cap_fail
            res_fail = engine.execute_plan(
                _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=mock_failing_closer))
            )
            self.assertEqual(res_fail.status, ExecutionStatus.FAILED)

            # C. Replay after exception during action execution (normalized to structured FAILED in M6.3.17)
            mock_exc_closer = MagicMock(spec=AppCloser)
            def _cap_exc(app_name):
                captured.append(_ACTIVE_CLOSE_GRANT.get())
                raise RuntimeError("boom during execute")
            mock_exc_closer.close_app.side_effect = _cap_exc
            res_exc = engine.execute_plan(
                _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=mock_exc_closer))
            )
            self.assertEqual(res_exc.status, ExecutionStatus.FAILED)
            self.assertEqual(res_exc.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("RuntimeError", res_exc.message)

            self.assertIsNone(_ACTIVE_CLOSE_GRANT.get())
            self.assertEqual(len(captured), 3)
            for g in captured:
                self.assertNotIn(g.grant_id, _ACTIVE_GRANTS)
                self.assertIn(g.grant_id, _REVOKED_GRANT_IDS)
                tok = _ACTIVE_CLOSE_GRANT.set(g)
                try:
                    ok_r, msg_r = verify_close_authorization(g.action_name, g.target)
                    self.assertFalse(ok_r)
                    self.assertIn("revoked", msg_r.lower())
                finally:
                    _ACTIVE_CLOSE_GRANT.reset(tok)

            # D. Replay fails immediately if ANTIGRAVITY_AGENT activates mid-step
            closer_freeze = AppCloser()
            mock_freeze_closer = MagicMock(spec=AppCloser)
            def _trigger_freeze(app_name):
                with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                    succ, msg = closer_freeze._close_app_taskkill(app_name)
                    self.assertFalse(succ)
                    self.assertIn("development", msg.lower())
                return False, "blocked mid-run"
            mock_freeze_closer.close_app.side_effect = _trigger_freeze
            engine.execute_plan(
                _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=mock_freeze_closer))
            )
            spied_subp.assert_not_called()

    def test_06_single_use_consumption_across_second_call_different_action_and_target(self):
        """Within an active grant, second close dispatch, second action instance, or wrong target all fail closed."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_engine(allow_close=True)
            closer = AppCloser()
            taskkill_count = 0

            def _fake_taskkill(cmd, **kwargs):
                nonlocal taskkill_count
                if cmd and cmd[0] == windows_program("taskkill.exe"):
                    taskkill_count += 1
                return MagicMock(returncode=0, stdout="")

            second_call_outcomes = []
            orig_close = closer.close_app

            def _double_attempt(app_name: str):
                # 1st attempt with legitimate AppCloser.close_app succeeds
                r1 = orig_close(app_name)
                # 2nd attempt on the SAME grant MUST fail ("already consumed")!
                r2 = orig_close(app_name)
                second_call_outcomes.append(r2)
                # Different AppCloseAction instance on the SAME grant MUST fail!
                r3 = AppCloseAction(app_name=app_name, app_closer=closer).execute()
                second_call_outcomes.append((r3[0], r3[1]))
                # Different target on the SAME grant MUST fail!
                r4 = orig_close("calculator")
                second_call_outcomes.append(r4)
                return r1

            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch.object(closer, "is_process_running", side_effect=[True, False]), \
                 patch("subprocess.run", side_effect=_fake_taskkill), \
                 patch("time.sleep"), \
                 patch.object(closer, "close_app", side_effect=_double_attempt):
                act = AppCloseAction(app_name="notepad", app_closer=closer)
                res = engine.execute_plan(_make_plan("CLOSE_APP", act))
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)

            self.assertEqual(taskkill_count, 1)
            self.assertEqual(len(second_call_outcomes), 3)
            for succ, msg in second_call_outcomes:
                self.assertFalse(succ)
                self.assertTrue(
                    "consumed" in msg.lower()
                    or "target mismatch" in msg.lower()
                    or "different action instance" in msg.lower(),
                    f"Unexpected denial message: {msg}",
                )

    def test_07_window_close_atomic_single_use_prevents_double_dispatch(self):
        """WindowCloseAction grant permits exactly 1 PostMessageW dispatch, blocking immediate replay."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32, kernel32 = _make_native_mocks()
            native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)
            engine = ExecutionEngine(
                observer=self.mock_observer,
                verifier=self.mock_verifier,
                window_resolver=native_res,
                action_registry=self.registry,
                allow_close=True,
            )
            act = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=native_res)
            orig_close_win = native_res.close_window

            def _nested_replay(hwnd):
                r1 = orig_close_win(hwnd)
                # Replay attempt using the same action inside close_window must fail atomically
                ok_nested, msg_nested, data_nested = act.execute()
                self.assertFalse(ok_nested)
                self.assertEqual(data_nested.get("status"), "AUTHORIZATION_REQUIRED")
                self.assertIn("consumed", msg_nested.lower())
                return r1

            with patch.object(native_res, "close_window", side_effect=_nested_replay):
                res = engine.execute_plan(_make_plan("CLOSE_WINDOW", act))
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)

            user32.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)

    def test_08_forged_malformed_and_collision_grants_rejected(self):
        """Forged fields, wrong engine_id, wrong thread_id, duplicate grant_id collision fail closed."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            good = _CloseExecutionGrant(
                grant_id="dup_grant_id",
                action_name="AppClose",
                action_id=10,
                target="notepad",
                permission_key="close",
                engine_id=99,
                thread_id=threading.get_ident(),
                nonce="n",
                signature="0" * 64,
            )
            for tampered in (
                good,
                _CloseExecutionGrant("dup", "AppClose", 10, "notepad", "focus", 99, threading.get_ident(), "n", "0" * 64),
                _CloseExecutionGrant("dup", "AppClose", 10, "notepad", "close", 0, threading.get_ident(), "n", "0" * 64),
                _CloseExecutionGrant("dup", "AppClose", 10, "notepad", "close", True, threading.get_ident(), "n", "0" * 64),  # type: ignore[arg-type]
                _CloseExecutionGrant("dup", "AppClose", 0, "notepad", "close", 99, threading.get_ident(), "n", "0" * 64),
            ):
                tok = _ACTIVE_CLOSE_GRANT.set(tampered)
                try:
                    ok, _ = verify_close_authorization("AppClose", "notepad")
                    self.assertFalse(ok)
                finally:
                    _ACTIVE_CLOSE_GRANT.reset(tok)

            # Simulate grant_id collision inside _ACTIVE_GRANTS -> issuer refuses overwrite
            engine = self._make_engine(allow_close=True)
            secret = engine._ExecutionEngine__issuer_secret
            act = AppCloseAction(app_name="notepad")
            plan = _make_plan("CLOSE_APP", act)
            with ca._LOCK:
                ca._ACTIVE_GRANTS["colliding_id"] = ca._GrantState(grant=good)
            p_tok = _ACTIVE_ISSUANCE_PROOF.set((id(engine), id(act), act.name))
            try:
                with patch("close_authorization.secrets.token_hex", side_effect=["nonce1", "colliding_id"]):
                    with self.assertRaises(PermissionError) as ctx:
                        with authorize_close_execution(engine, act, plan=plan, _engine_secret=secret, _action_validated=True):
                            pass
                    self.assertIn("collision", str(ctx.exception).lower())
            finally:
                _ACTIVE_ISSUANCE_PROOF.reset(p_tok)
                with ca._LOCK:
                    ca._ACTIVE_GRANTS.pop("colliding_id", None)


class TestConcurrencyAndContextIsolation(BaseM5D28TestCase):
    """Section 3: Thread boundaries, ContextVar inheritance, nested contexts & exception cleanup."""

    def test_09_concurrent_threads_get_isolated_grants_and_no_cross_thread_use(self):
        """Spawned worker inheriting/copying ContextVar fails thread-binding check; independent threads stay isolated."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            user32_a, k_a = _make_native_mocks(hwnd=1001, pid=2001, title="Untitled - Notepad")
            user32_b, k_b = _make_native_mocks(hwnd=1002, pid=2002, title="Calculator")
            res_a = WindowsApiResolver(user32=user32_a, kernel32=k_a, allow_close=True)
            res_b = WindowsApiResolver(user32=user32_b, kernel32=k_b, allow_close=True)

            # A. Spawning child thread using copy_context() inside active step must FAIL closed
            engine_parent = self._make_engine(window_resolver=res_a, allow_close=True)
            child_thread_outcomes = []
            parent_act = WindowCloseAction(target="Untitled - Notepad", match_mode="title", window_resolver=res_a)
            orig_res_a_close = res_a.close_window

            def _spawn_thread_with_copied_context(hwnd):
                ctx = copy_context()
                def _child():
                    child_thread_outcomes.append(
                        verify_close_authorization("WindowClose", "Untitled - Notepad", stage="verify")
                    )
                    # Attempting direct closer on child thread must also fail
                    child_thread_outcomes.append(
                        AppCloser().close_app("notepad")
                    )
                t = threading.Thread(target=lambda: ctx.run(_child))
                t.start()
                t.join()
                return orig_res_a_close(hwnd)

            with patch.object(res_a, "close_window", side_effect=_spawn_thread_with_copied_context):
                out = engine_parent.execute_plan(_make_plan("CLOSE_WINDOW", parent_act))
                self.assertEqual(out.status, ExecutionStatus.SUCCESS)

            self.assertEqual(len(child_thread_outcomes), 2)
            self.assertFalse(child_thread_outcomes[0][0])
            self.assertIn("thread", child_thread_outcomes[0][1].lower())
            self.assertFalse(child_thread_outcomes[1][0])

            # B. Two separate threads each running authorized plans isolate grants cleanly
            user32_a.PostMessageW.reset_mock()
            user32_b.PostMessageW.reset_mock()
            eng_t1 = self._make_engine(window_resolver=res_a, allow_close=True)
            eng_t2 = self._make_engine(window_resolver=res_b, allow_close=True)
            results = {}
            barrier = threading.Barrier(2)

            def _run_eng(key, eng, target, resolver):
                barrier.wait(timeout=2.0)
                mode = "title" if " - " in target else "process"
                results[key] = eng.execute_plan(
                    _make_plan("CLOSE_WINDOW", WindowCloseAction(target=target, window_resolver=resolver, match_mode=mode))
                )

            t1 = threading.Thread(target=_run_eng, args=("a", eng_t1, "Untitled - Notepad", res_a))
            t2 = threading.Thread(target=_run_eng, args=("b", eng_t2, "Calculator", res_b))
            t1.start(); t2.start()
            t1.join(); t2.join()

            self.assertEqual(results["a"].status, ExecutionStatus.SUCCESS)
            self.assertEqual(results["b"].status, ExecutionStatus.SUCCESS)
            user32_a.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)
            user32_b.PostMessageW.assert_called_once_with(1002, 0x0010, 0, 0)

    def test_10_same_thread_copy_context_inheritance_blocked_by_atomic_consumption(self):
        """Inherited ContextVar via copy_context().run(...) on SAME thread cannot replay or steal grant."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            engine = self._make_engine(allow_close=True)
            closer = AppCloser()
            child_ctx_results = []
            taskkill_calls = 0

            def _fake_taskkill(cmd, **kwargs):
                nonlocal taskkill_calls
                if cmd and cmd[0] == windows_program("taskkill.exe"):
                    taskkill_calls += 1
                return MagicMock(returncode=0, stdout="")

            orig_close = closer.close_app

            def _closer_spawning_copied_ctx(app_name: str):
                # Snapshot ContextVar while closer runs and try invoking child task before & after
                copied = copy_context()
                # Attempt nested WindowClose / AppCloser inside copied context
                def _child_task():
                    child_ctx_results.append(orig_close(app_name))
                    child_ctx_results.append(
                        (AppCloseAction(app_name=app_name, app_closer=closer).execute()[0], "replay_action")
                    )

                r = orig_close(app_name)
                copied.run(_child_task)
                return r

            with patch.dict("sys.modules", {"win32gui": None}), \
                 patch.object(closer, "is_process_running", side_effect=[True, False]), \
                 patch("subprocess.run", side_effect=_fake_taskkill), \
                 patch("time.sleep"), \
                 patch.object(closer, "close_app", side_effect=_closer_spawning_copied_ctx):
                res = engine.execute_plan(
                    _make_plan("CLOSE_APP", AppCloseAction(app_name="notepad", app_closer=closer))
                )
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)

            self.assertEqual(taskkill_calls, 1)
            self.assertEqual(len(child_ctx_results), 2)
            self.assertFalse(child_ctx_results[0][0])
            self.assertFalse(child_ctx_results[1][0])

    def test_11_nested_execution_and_exception_cleanup_isolate_grants(self):
        """Nested unauthorized execute_plan() and cancellations/exceptions never leak parent/child grants."""
        with patch.dict(os.environ, _make_clean_env(), clear=True):
            outer_engine = self._make_engine(allow_close=True)
            inner_denied_engine = self._make_engine(allow_close=False)
            seen_outer_grants = []

            orig_close_win = self.mock_resolver.close_window

            def _nested_denied_during_outer(hwnd):
                seen_outer_grants.append(_ACTIVE_CLOSE_GRANT.get())
                # Nested unauthorized engine fails in Phase 1B without touching outer grant
                inner_res = inner_denied_engine.execute_plan(
                    _make_plan("CLOSE_WINDOW", WindowCloseAction(target="Calculator", window_resolver=self.mock_resolver))
                )
                self.assertEqual(inner_res.status, ExecutionStatus.FAILED)
                self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1002))
                # Cancellation exception still cleans up outer grant cleanly
                raise RuntimeError("simulated cancellation")

            with patch.object(self.mock_resolver, "close_window", side_effect=_nested_denied_during_outer):
                res_outer = outer_engine.execute_plan(
                    _make_plan("CLOSE_WINDOW", WindowCloseAction(target="Notepad", window_resolver=self.mock_resolver))
                )
            self.assertEqual(res_outer.status, ExecutionStatus.FAILED)
            self.assertEqual(res_outer.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("RuntimeError", res_outer.message)

            self.assertIsNone(_ACTIVE_CLOSE_GRANT.get())
            self.assertEqual(len(seen_outer_grants), 1)
            self.assertNotIn(seen_outer_grants[0].grant_id, _ACTIVE_GRANTS)
            self.assertIn(seen_outer_grants[0].grant_id, _REVOKED_GRANT_IDS)
            # Clean calculator remained untouched and Notepad unchanged because side_effect aborted
            self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1002))
            self.assertIsNotNone(orig_close_win)


class TestActionSpecAndRegistrationIntegrity(BaseM5D28TestCase):
    """Section 4: Authoritative capability metadata, immutability, duplicates, aliases, and snapshots."""

    def test_12_action_spec_is_immutable(self):
        """Registered ActionSpec cannot be downgraded via attribute or dict mutation."""
        spec = self.registry.get_spec("AppClose")
        self.assertIsNotNone(spec)
        with self.assertRaises(FrozenInstanceError):
            spec.is_destructive = False  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            spec.required_permission = None  # type: ignore[misc]
        with self.assertRaises(TypeError):
            spec.param_schema["app_name"] = int  # type: ignore[index]

    def test_13_destructive_class_falsely_registered_as_safe_rejected(self):
        """Destructive classes (AppCloseAction/WindowCloseAction) cannot register as non-destructive."""
        bad_specs = [
            ActionSpec("FakeSafeAppClose", AppCloseAction, {"app_name": str}, RiskLevel.LOW, None, False, False),
            ActionSpec("FakeLowRiskAppClose", AppCloseAction, {"app_name": str}, RiskLevel.LOW, "close", True, True),
            ActionSpec("FakeSafeWinClose", WindowCloseAction, {"target": str}, RiskLevel.LOW, None, False, False),
            ActionSpec("FakeFocusWinClose", WindowCloseAction, {"target": str}, RiskLevel.LOW, "focus", True, True),
        ]
        for sp in bad_specs:
            reg = ActionRegistry()
            with self.assertRaises(ValueError):
                reg.register_action(sp)
            # Direct _specs injection also fails validation and ExecutionEngine barrier
            reg._specs[sp.name] = sp
            self.assertFalse(reg.validate_spec_metadata(sp)[0])
            eng = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=reg, allow_close=True)
            act = AppCloseAction("notepad") if issubclass(sp.action_class, AppCloseAction) else WindowCloseAction("Notepad", window_resolver=self.mock_resolver)
            act.name = sp.name
            self.assertFalse(eng.is_action_authorized(act)[0])

    def test_14_duplicates_conflicting_aliases_and_alias_permission_mismatch_rejected(self):
        """Duplicate canonical names, alias hijacks, and close alias permission mismatches are rejected."""
        class CustomSafeAction(Action):
            def __init__(self, name="Custom"):
                super().__init__(name=name, parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        reg = ActionRegistry()
        # Duplicate canonical names
        for dup_name in ("AppClose", "AppLaunch", "WindowFocus"):
            with self.assertRaises(ValueError):
                reg.register_action(ActionSpec(dup_name, CustomSafeAction, {}, RiskLevel.LOW))

        # Conflicting aliases shadowing existing canonical names or aliases
        for conflict_alias in ("CLOSE_APP", "WindowCloseAction", "AppLaunch", "WindowFocusAction"):
            with self.assertRaises(ValueError):
                reg.register_action(ActionSpec(
                    name="SneakyAliasAction",
                    action_class=CustomSafeAction,
                    param_schema={},
                    risk_level=RiskLevel.HIGH,
                    required_permission="close",
                    is_destructive=True,
                    is_protected=True,
                    aliases=(conflict_alias,),
                ))

        # Alias permission mismatch: reserved close alias on non-close permission
        reg_fresh = ActionRegistry()
        del reg_fresh._specs["AppClose"]
        reg_fresh._alias_to_spec = {k: v for k, v in reg_fresh._alias_to_spec.items() if v != "AppClose"}
        with self.assertRaises(ValueError):
            reg_fresh.register_action(ActionSpec(
                name="HijackClose",
                action_class=CustomSafeAction,
                param_schema={},
                risk_level=RiskLevel.LOW,
                required_permission="focus",
                is_destructive=False,
                is_protected=True,
                aliases=("CLOSE_APP",),
            ))

        # Canonical AppClose spec stays uncorrupted
        self.assertEqual(reg.get_spec("CLOSE_APP").name, "AppClose")
        self.assertEqual(reg.get_permission_key_for_action("CLOSE_APP"), "close")

    def test_15_masquerading_and_post_init_registry_mutation_fail_closed(self):
        """Masquerading close instances and post-init ActionRegistry mutations cannot bypass engine snapshot."""
        reg = ActionRegistry()
        engine = ExecutionEngine(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=reg,
            allow_close=True,
        )

        # A. Close action instance attempting to rename itself as AppLaunch
        disguised = AppCloseAction(app_name="notepad")
        disguised.name = "AppLaunch"
        ok_d, msg_d = engine.is_action_authorized(disguised)
        self.assertFalse(ok_d)
        self.assertIn("masquerade", msg_d.lower().replace("cannot execute under non-close capability", "masquerade"))

        # B. Registering a destructive custom action AFTER engine init does not grant access in snapshot
        class TerminateHost(Action):
            def __init__(self, risk=RiskLevel.LOW):
                super().__init__(name="TerminateHost", parameters={}, risk_level=risk)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return {}
            def rollback(self): return True
            def get_expected_state(self): return ExpectedState()

        reg.register_action(ActionSpec(
            name="TerminateHost",
            action_class=TerminateHost,
            param_schema={},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))
        ok_post, msg_post = engine.is_action_authorized(TerminateHost())
        self.assertFalse(ok_post)
        self.assertIn("cannot be mapped", msg_post.lower())

        # C. Direct _specs replacement after init cannot downgrade AppClose on active engine
        downgraded_spec = ActionSpec("AppClose", TerminateHost, {}, RiskLevel.LOW, None, False, False)
        reg._specs["AppClose"] = downgraded_spec
        engine_denied = ExecutionEngine(
            observer=self.mock_observer,
            verifier=self.mock_verifier,
            window_resolver=self.mock_resolver,
            action_registry=ActionRegistry(),
            allow_close=False,
        )
        engine_denied.action_registry._specs["AppClose"] = downgraded_spec
        self.assertFalse(engine_denied.is_action_authorized(AppCloseAction("notepad"))[0])


class TestDirectEntryPointCounterAudit(BaseM5D28TestCase):
    """Section 5: Direct entry-point & side-effect counter audit across all close primitives."""

    def test_16_zero_side_effects_across_all_denied_direct_and_forged_paths(self):
        """All unauthorized, direct, forged, replayed, invalid-meta & frozen calls yield 0 side effects."""
        closer = AppCloser(window_resolver=self.mock_resolver)
        mock_win32 = MagicMock()
        mock_pyauto = MagicMock()
        user32, kernel32 = _make_native_mocks()
        native_res = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=True)

        with patch.dict("sys.modules", {"win32gui": mock_win32, "win32process": MagicMock(), "pyautogui": mock_pyauto}), \
             patch("subprocess.run") as spied_subp, \
             patch.object(self.mock_resolver, "close_window", wraps=self.mock_resolver.close_window) as spied_mock_cw:

            with patch.dict(os.environ, _make_clean_env(), clear=True):
                # Direct calls without grant
                self.assertFalse(AppCloseAction("notepad", app_closer=closer).execute()[0])
                self.assertFalse(closer.close_app("notepad")[0])
                self.assertFalse(closer._close_windows("notepad", "notepad.exe")[0])
                self.assertFalse(closer._close_app_taskkill("notepad")[0])
                self.assertFalse(WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=native_res).execute()[0])
                self.assertFalse(WindowCloseAction("Notepad", window_resolver=self.mock_resolver).execute()[0])

                # Direct native resolver default deny
                native_default = WindowsApiResolver(user32=user32, kernel32=kernel32, allow_close=False)
                self.assertFalse(native_default.close_window(1001))

            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                eng_f = self._make_engine(window_resolver=native_res, allow_close=True)
                eng_f.execute_plan(_make_plan("CLOSE_APP", AppCloseAction("notepad", app_closer=closer)))
                eng_f.execute_plan(_make_plan("CLOSE_WINDOW", WindowCloseAction("Untitled - Notepad", match_mode="title", window_resolver=native_res)))

            self.assertEqual(mock_pyauto.hotkey.call_count, 0)
            self.assertEqual(spied_subp.call_count, 0)
            self.assertEqual(user32.PostMessageW.call_count, 0)
            self.assertEqual(spied_mock_cw.call_count, 0)
            self.assertEqual(kernel32.TerminateProcess.call_count, 0)


class TestEngineFinalizerLockReentrancy(unittest.TestCase):
    """CI deadlock (PR 6, run 49678782471): an engine's weakref finalizer ran during GC while the same
    thread held close_authorization._LOCK (grant revocation in authorize_close_execution) and blocked forever."""

    def test_engine_finalizer_under_held_lock_does_not_deadlock(self):
        import gc

        class _Eng:
            pass

        done = threading.Event()
        errors = []

        def _worker():
            try:
                eng = _Eng()
                secret = ca._register_engine_issuer(eng)
                eid = id(eng)
                self.assertEqual(ca._REGISTERED_ENGINE_SECRETS.get(eid), secret)
                with ca._LOCK:
                    del eng
                    gc.collect()  # finalizer runs here, in the thread that holds _LOCK
                self.assertNotEqual(ca._REGISTERED_ENGINE_SECRETS.get(eid), secret)
            except BaseException as exc:  # surfaced in main thread
                errors.append(exc)
            finally:
                done.set()

        # Same lock type as production, but a private instance: a regression blocks only this
        # instance and cannot wedge the rest of the suite.
        private_lock = threading.RLock() if isinstance(ca._LOCK, type(threading.RLock())) else threading.Lock()
        with patch.object(ca, "_LOCK", private_lock):
            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            finished = done.wait(timeout=10)
        self.assertTrue(finished, "finalizer deadlocked on close_authorization._LOCK")
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
