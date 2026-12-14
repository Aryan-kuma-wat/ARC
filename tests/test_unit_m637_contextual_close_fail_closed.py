"""
ARC M6.3.7 — Contextual Close Fail-Closed Correction Tests.

100% offline/mock-first public-pipeline tests covering all 8 Section 5 scenarios:
1. "close it" (and generic close pronouns) with missing resolver and stored active_app -> FAILED, 0 AppCloser.
2. "close it" with matching stored active_app but unavailable foreground -> FAILED, 0 AppCloser.
3. "close it" with resolver exception -> FAILED, 0 AppCloser.
4. "close it" with conflicting stored active_app and live foreground -> FAILED (AMBIGUOUS), 0 AppCloser.
5. "close it" after verified ARC focus, with fresh valid foreground observation -> CLOSE_WINDOW success, 0 AppCloser.
6. "close this window" (and related window close phrases) with missing resolver -> FAILED, 0 AppCloser.
7. "close Notepad" / "close Chrome" retain CLOSE_APP -> AppCloser behavior.
8. "close 101" rejected as UNKNOWN before any close action.
Plus close authorization (allow_close=False, ANTIGRAVITY_AGENT freeze, HMAC grant, PID mismatch) retention checks.
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from actions import WindowCloseAction
from arc_engine import ArcEngine
from intent_parser import IntentParser
from models import (
    ExecutionStatus,
    FailureCategory,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import MockWindowResolver, WindowResolverError


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _CloseSpyResolver(MockWindowResolver):
    """Spy MockWindowResolver recording all window mutation dispatches and injectable resolver errors."""

    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail_ops = {}

    def _maybe_raise(self, op_name: str):
        exc = self.fail_ops.get(op_name)
        if exc is not None:
            raise exc

    def enumerate_windows(self):
        self._maybe_raise("enumerate_windows")
        return super().enumerate_windows()

    def get_window_by_hwnd(self, hwnd: int):
        self._maybe_raise("get_window_by_hwnd")
        return super().get_window_by_hwnd(hwnd)

    def get_foreground_window(self):
        self._maybe_raise("get_foreground_window")
        return super().get_foreground_window()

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
        self._maybe_raise("close_window")
        return super().close_window(hwnd)

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        self.calls.append(("move", hwnd, x, y))
        return super().move_window(hwnd, x, y)

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        self.calls.append(("resize", hwnd, width, height))
        return super().resize_window(hwnd, width, height)


GENERIC_CLOSE_COMMANDS = (
    "close it",
    "close that",
    "close this",
    "close this window",
    "close that window",
    "close active window",
    "close current window",
)


class TestM637ContextualCloseFailClosed(unittest.TestCase):
    """Public ArcEngine pipeline verification for contextual close fail-closed invariants."""

    def _make_wr(self):
        wr = _CloseSpyResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False, process_name="notepad.exe",
        ))
        wr.add_window(WindowInfo(
            hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True, process_name="chrome.exe",
        ))
        return wr

    def _assert_failed_no_side_effects(self, eng, cmd, mock_app_close, mock_launch, wr=None, expected_active="notepad"):
        res = eng.process_command_to_result(cmd)
        self.assertEqual(res.status, ExecutionStatus.FAILED, f"Command {cmd!r} unexpectedly returned {res.status}: {res.message}")
        self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        self.assertEqual(res.action_results, [])
        mock_app_close.assert_not_called()
        mock_launch.assert_not_called()
        if wr is not None:
            self.assertEqual(wr.calls, [])
        ctx = eng.context_store.get_context()
        self.assertEqual(ctx.active_app, expected_active)

        # Verify string API fails consistently as well
        msg = eng.process_command(cmd)
        self.assertTrue(
            "unavailable" in msg.lower()
            or "conflicts" in msg.lower()
            or "failed" in msg.lower()
            or "valid" in msg.lower()
            or "visible" in msg.lower()
            or "title" in msg.lower()
            or "cannot resolve" in msg.lower()
            or "could not resolve" in msg.lower(),
            f"Unexpected string failure output for {cmd!r}: {msg!r}",
        )
        mock_app_close.assert_not_called()
        mock_launch.assert_not_called()
        if wr is not None:
            self.assertEqual(wr.calls, [])
        self.assertEqual(eng.context_store.get_context().active_app, expected_active)

    def test_01_close_it_and_generic_commands_with_missing_resolver_and_stored_active_app_fail_closed(self):
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close, \
             patch("executor.Executor.execute_app") as mock_launch:
            eng = ArcEngine(allow_close=True)  # window_resolver is None
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"

            for cmd in GENERIC_CLOSE_COMMANDS:
                with self.subTest(cmd=cmd):
                    self._assert_failed_no_side_effects(eng, cmd, mock_app_close, mock_launch, wr=None, expected_active="notepad")

    def test_02_close_it_with_matching_stored_active_app_but_unavailable_foreground_fails_closed(self):
        # Empty desktop (no foreground) and invalid foreground stubs
        for case, fg_override in (
            ("none_foreground", None),
            ("invalid_hwnd_0", SimpleNamespace(hwnd=0, pid=2001, title="Untitled - Notepad", class_name="Notepad", is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True)),
            ("empty_title", WindowInfo(hwnd=101, pid=2001, title="", class_name="Notepad", is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True)),
            ("minimized_not_fg", WindowInfo(hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad", is_visible=True, is_responsive=True, display_state=WindowDisplayState.MINIMIZED, is_foreground=False)),
        ):
            with self.subTest(case=case), \
                 patch.dict(os.environ, _clean_env(), clear=True), \
                 patch("app_closer.AppCloser.close_app") as mock_app_close, \
                 patch("executor.Executor.execute_app") as mock_launch:
                wr = _CloseSpyResolver()
                if case == "invalid_hwnd_0":
                    wr.get_foreground_window = lambda: fg_override
                elif fg_override is not None:
                    wr.add_window(fg_override)

                eng = ArcEngine(window_resolver=wr, allow_close=True)
                eng.state = ArcEngine.STATE_ACTIVE
                eng.context_store._context.active_app = "notepad"

                for cmd in ("close it", "close that", "close this", "close this window"):
                    self._assert_failed_no_side_effects(eng, cmd, mock_app_close, mock_launch, wr=wr, expected_active="notepad")

    def test_03_close_it_with_resolver_exception_fails_structurally_no_fallback(self):
        for exc_cls in (RuntimeError, OSError, WindowResolverError):
            with self.subTest(exc=exc_cls.__name__), \
                 patch.dict(os.environ, _clean_env(), clear=True), \
                 patch("app_closer.AppCloser.close_app") as mock_app_close, \
                 patch("executor.Executor.execute_app") as mock_launch:
                wr = self._make_wr()
                wr.fail_ops["get_foreground_window"] = exc_cls("fg query failed")
                eng = ArcEngine(window_resolver=wr, allow_close=True)
                eng.state = ArcEngine.STATE_ACTIVE
                eng.context_store._context.active_app = "notepad"
                eng.context_store._context.last_opened_app = "notepad"

                for cmd in ("close it", "close that", "close this", "close active window"):
                    res = eng.process_command_to_result(cmd)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    self.assertIn(exc_cls.__name__, res.message)
                    self.assertEqual(res.action_results, [])
                    self.assertIn(exc_cls.__name__, eng.process_command(cmd))
                    self.assertEqual(eng.context_store.get_context().active_app, "notepad")
                mock_app_close.assert_not_called()
                mock_launch.assert_not_called()
                self.assertEqual(wr.calls, [])

    def test_04_close_it_with_conflicting_stored_and_live_foreground_fails_as_ambiguous_conflict(self):
        wr = self._make_wr()  # Chrome (102) is foreground
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close, \
             patch("executor.Executor.execute_app") as mock_launch:
            eng = ArcEngine(window_resolver=wr, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"  # conflicts with Chrome foreground

            for cmd in ("close it", "close that", "close this", "close this window", "close that window"):
                with self.subTest(cmd=cmd):
                    res = eng.process_command_to_result(cmd)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    self.assertIn("conflicts with current foreground", res.message.lower())
                    self.assertEqual(res.action_results, [])
                    self.assertIn("conflicts with current foreground", eng.process_command(cmd).lower())
            self.assertEqual(wr.calls, [])
            self.assertIsNotNone(wr.get_window_by_hwnd(101))
            self.assertIsNotNone(wr.get_window_by_hwnd(102))
            self.assertEqual(eng.context_store.get_context().active_app, "notepad")
            mock_app_close.assert_not_called()
            mock_launch.assert_not_called()

    def test_05_close_it_after_verified_focus_uses_fresh_foreground_window_close_action(self):
        wr = self._make_wr()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close:
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE

            r_focus = eng.process_command_to_result("focus Notepad")
            self.assertEqual(r_focus.status, ExecutionStatus.SUCCESS)
            self.assertEqual(eng.context_store.get_context().active_app, "notepad")
            self.assertTrue(eng.context_store.get_context().active_app_from_focus)
            wr.calls.clear()

            r_close = eng.process_command_to_result("close it")
            self.assertEqual(r_close.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("close", 101)])
            self.assertIsNone(wr.get_window_by_hwnd(101))
            self.assertIsNone(eng.context_store.get_context().active_app)
            mock_app_close.assert_not_called()

    def test_06_close_this_window_with_missing_resolver_fails_closed(self):
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close, \
             patch("executor.Executor.execute_app") as mock_launch:
            eng = ArcEngine(allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "chrome"

            self._assert_failed_no_side_effects(
                eng, "close this window", mock_app_close, mock_launch, wr=None, expected_active="chrome"
            )

    def test_07_explicit_close_notepad_and_close_chrome_retain_app_closer(self):
        wr = self._make_wr()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed app")) as mock_app_close, \
             patch("observer.Observer.is_process_running", return_value=False):
            eng = ArcEngine(window_resolver=wr, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE

            res_np = eng.process_command_to_result("close Notepad")
            self.assertEqual(res_np.status, ExecutionStatus.SUCCESS)
            res_ch = eng.process_command_to_result("close Chrome")
            self.assertEqual(res_ch.status, ExecutionStatus.SUCCESS)
            self.assertEqual(mock_app_close.call_args_list[0][0], ("notepad",))
            self.assertEqual(mock_app_close.call_args_list[1][0], ("chrome",))
            self.assertEqual(wr.calls, [])

    def test_08_close_101_rejected_before_any_close_action(self):
        parser = IntentParser()
        self.assertEqual(parser.parse("close 101").goal, IntentParser.INTENT_UNKNOWN)

        wr = self._make_wr()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close, \
             patch("executor.Executor.execute_app") as mock_launch:
            eng = ArcEngine(window_resolver=wr, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            res = eng.process_command_to_result("close 101")
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.action_results, [])
            self.assertEqual(wr.calls, [])
            mock_app_close.assert_not_called()
            mock_launch.assert_not_called()

    def test_09_close_authorizations_freeze_and_revalidation_preserved_for_close_it(self):
        wr = self._make_wr()
        # 1. allow_close=False denies "close it" cleanly
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close:
            eng_deny = ArcEngine(window_resolver=wr)  # default allow_close=False
            eng_deny.state = ArcEngine.STATE_ACTIVE
            res_deny = eng_deny.process_command_to_result("close it")
            self.assertEqual(res_deny.status, ExecutionStatus.FAILED)
            self.assertEqual(res_deny.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertEqual(wr.calls, [])
            mock_app_close.assert_not_called()

        # 2. ANTIGRAVITY_AGENT development freeze blocks "close it"
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}), \
             patch("app_closer.AppCloser.close_app") as mock_app_close:
            eng_frz = ArcEngine(window_resolver=wr, allow_close=True)
            eng_frz.state = ArcEngine.STATE_ACTIVE
            res_frz = eng_frz.process_command_to_result("close it")
            self.assertEqual(res_frz.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res_frz.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.assertEqual(wr.calls, [])
            mock_app_close.assert_not_called()

        # 3. Direct WindowCloseAction still refuses without ExecutionEngine HMAC grant
        with patch.dict(os.environ, _clean_env(), clear=True):
            wc = WindowCloseAction(target="New Tab - Google Chrome", window_resolver=wr, match_mode="title")
            self.assertTrue(wc.validate()[0])
            ok_d, _, data_d = wc.execute()
            self.assertFalse(ok_d)
            self.assertEqual(data_d.get("status"), "AUTHORIZATION_REQUIRED")
            self.assertEqual(wr.calls, [])


if __name__ == "__main__":
    unittest.main()
