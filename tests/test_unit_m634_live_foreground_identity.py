"""
ARC M6.3.4 Live Foreground Identity Binding & Contextual Window Safety Tests

100% offline/mock tests covering all 18 scenarios in Phase 7:
1. External focus switch Notepad -> Chrome; "minimize it" rejects conflict safely.
2. External focus switch Notepad -> Chrome; "close this window" rejects conflict safely.
3. "minimize the active window" binds fresh Chrome foreground identity.
4. Multiple same-app windows remain ambiguous for named targets ("minimize Notepad").
5. Foreground HWND closes before execution -> rejected cleanly.
6. Foreground HWND reused with different PID -> IDENTITY_CHANGED rejected cleanly.
7. Foreground switches between resolution/validation and execution -> FOREGROUND_CHANGED rejected cleanly.
8. Empty-title foreground window fails closed.
9. Missing window_resolver returns structured ExecutionResult FAILED (no unhandled ValueError).
10. Explicit named "minimize Notepad" ignores live Chrome foreground / stored context.
11. Explicit "last opened window" stays distinct from live foreground window.
12. Contextual close ("close this/that/active/current window") routes strictly to WindowCloseAction, never AppCloser.
13. Contextual close retains HMAC close grant requirement and controller-mode freeze.
14. Stale EphemeralForegroundIdentity exceeding TTL is rejected (STALE_OBSERVATION).
15. FAILED / BLOCKED / NOT_VERIFIED operations never update verified context.
16. No raw numeric HWND accepted from NL or Gemini proposals.
17. No ambiguous contextual command reaches native dispatch.
18. Default-deny remains unchanged.
"""

import json
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from actions import WindowCloseAction, WindowMinimizeAction
from arc_engine import ArcEngine
from context_resolver import ContextResolver
from gemini_reasoner import GeminiReasoner, parse_and_validate_proposal
from intent_parser import IntentParser
from models import (
    Context,
    EphemeralForegroundIdentity,
    ExecutionStatus,
    FailureCategory,
    Intent,
    ProposalStatus,
    ResolutionStatus,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


class _SpyMockWindowResolver(MockWindowResolver):
    """MockWindowResolver recording all window mutation dispatches."""

    def __init__(self):
        super().__init__()
        self.calls = []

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
        return super().close_window(hwnd)

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        self.calls.append(("move", hwnd, x, y))
        return super().move_window(hwnd, x, y)

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        self.calls.append(("resize", hwnd, width, height))
        return super().resize_window(hwnd, width, height)


class _StubTransport:
    def __init__(self, payload: dict):
        self.payload = payload

    def send(self, request):
        return json.dumps(self.payload)


class TestM634LiveForegroundIdentityBinding(unittest.TestCase):
    """Scenarios 1–18 for M6.3.4 live foreground binding and fail-closed safety."""

    def _make_desktop(self):
        wr = _SpyMockWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        wr.add_window(WindowInfo(
            hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        return wr

    def test_01_external_focus_switch_rejects_minimize_it_conflict_safely(self):
        wr = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE

            r1 = eng.process_command_to_result("focus Notepad")
            self.assertEqual(r1.status, ExecutionStatus.SUCCESS)
            self.assertEqual(eng.context_store.get_context().active_app, "notepad")

            # User switches focus externally to Chrome
            wr.add_window(WindowInfo(
                hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            wr.calls.clear()

            r2 = eng.process_command_to_result("minimize it")
            self.assertEqual(r2.status, ExecutionStatus.FAILED)
            self.assertEqual(r2.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with current foreground", r2.message.lower())
            self.assertEqual(wr.calls, [])
            # Neither window was minimized
            self.assertEqual(wr.get_window_by_hwnd(101).display_state, WindowDisplayState.NORMAL)
            self.assertEqual(wr.get_window_by_hwnd(102).display_state, WindowDisplayState.NORMAL)

    def _typing_in_arc(self, own=103, **allowed):
        """ARC opened Notepad last, and the user has to be in ARC's window to type the next command."""
        wr = self._make_desktop()
        wr.add_window(WindowInfo(
            hwnd=103, pid=2003, title="C:\\ARC\\ARC.exe", class_name="ConsoleWindowClass",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=True,
        ))
        wr.is_own_window = lambda window: window.hwnd == own
        eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_minimize=True, allow_maximize=True,
                        allow_close=True, allow_move=True)
        eng.state = ArcEngine.STATE_ACTIVE
        eng.context_store._context.active_app = eng.context_store._context.last_opened_app = "notepad"
        return eng, wr

    def test_it_is_the_last_app_while_the_user_types_in_arcs_own_window(self):
        """Home computer, 0.9.0: "open settings", then "maximize it" was refused because ARC.exe was in front."""
        for command, call in (("maximize it", ("maximize", 101)), ("minimize it", ("minimize", 101)),
                              ("move it to 40 50", ("move", 101, 40, 50))):
            with self.subTest(command), patch.dict(os.environ, _clean_env(), clear=True):
                eng, wr = self._typing_in_arc()
                result = eng.process_command_to_result(command)
                self.assertEqual((result.status, wr.calls), (ExecutionStatus.SUCCESS, [call]), result.message)

    def test_arc_never_closes_the_window_it_runs_in(self):
        """Audit of M33, MEDIUM-1: with no app remembered, "close it" closed the terminal that ran ARC."""
        for remembered in (None, "notepad"):
            for command in ("close it", "minimize it", "close active window", "close window ARC.exe"):
                if remembered and command == "minimize it":
                    continue  # that is Notepad
                with self.subTest(command, remembered=remembered), patch.dict(os.environ, _clean_env(), clear=True):
                    eng, wr = self._typing_in_arc()
                    eng.context_store._context.active_app = eng.context_store._context.last_opened_app = remembered
                    result = eng.process_command_to_result(command)
                    self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
                    self.assertEqual(wr.calls, [], result.message)
        with patch.dict(os.environ, _clean_env(), clear=True):
            _eng, wr = self._typing_in_arc()
            action = WindowCloseAction(target="ARC.exe", window_resolver=wr, match_mode="title")
            self.assertEqual(action.validate(), (False, action._OWN_WINDOW))
            wr.is_own_window = lambda _window: False
            self.assertTrue(action.validate()[0])
            wr.is_own_window = lambda _window: True  # known only after the check
            ok, message, data = action.execute()
            self.assertEqual((ok, message, data["status"], wr.calls), (False, action._OWN_WINDOW, "SAFETY_BLOCKED", []))

    def test_closing_is_never_redirected_to_the_last_app(self):
        """Every close goal, also one that no typed command produces."""
        eng, wr = self._typing_in_arc()
        for goal in ("CLOSE", "CLOSE_WINDOW"):  # a tab is refused before that
            with self.subTest(goal):
                intent = Intent(goal=goal, entities={"target": "it"}, raw_command="close it")
                got, answer = ContextResolver().resolve(intent, eng.context_store.get_context(), window_resolver=wr)
                self.assertEqual((got, answer.status), (intent, ResolutionStatus.AMBIGUOUS))
                self.assertIn("closes every window", answer.clarification_message)

    def test_arcs_own_window_in_front_changes_nothing_else(self):
        def second_notepad(wr):
            wr.add_window(WindowInfo(
                hwnd=104, pid=2004, title="notes - Notepad", class_name="Notepad", is_visible=True,
                is_responsive=True, display_state=WindowDisplayState.NORMAL, is_foreground=False))

        def another_app_last(eng):
            eng.context_store._context.last_opened_app = "chrome"
        nothing = lambda _x: None
        for name, command, own, prepare_windows, prepare_engine, why in (
                ("another program's window is in front", "maximize it", None, nothing, nothing, "conflicts with"),
                ("closing would close every window", "close it", 103, nothing, nothing, "closes every window"),
                ("this window may be ARC's", "minimize the window", 103, nothing, nothing, ""),
                ("two Notepads", "maximize it", 103, second_notepad, nothing, ""),
                ("two apps to choose from", "maximize it", 103, nothing, another_app_last, "which item")):
            with self.subTest(name), patch.dict(os.environ, _clean_env(), clear=True):
                eng, wr = self._typing_in_arc(own)
                prepare_windows(wr)
                prepare_engine(eng)
                result = eng.process_command_to_result(command)
                self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
                self.assertIn(why, result.message.lower())
                self.assertEqual(wr.calls, [])

    def test_02_external_focus_switch_rejects_close_this_window_conflict_safely(self):
        wr = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close:
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE

            self.assertEqual(eng.process_command_to_result("focus Notepad").status, ExecutionStatus.SUCCESS)
            wr.add_window(WindowInfo(
                hwnd=102, pid=2002, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
                is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            wr.calls.clear()

            res = eng.process_command_to_result("close this window")
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("conflicts with current foreground", res.message.lower())
            self.assertEqual(wr.calls, [])
            mock_app_close.assert_not_called()

    def test_03_minimize_the_active_window_binds_fresh_chrome_foreground_identity(self):
        wr = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"  # stale stored app

            res = eng.process_command_to_result("minimize the active window")
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("minimize", 102)])
            self.assertEqual(wr.get_window_by_hwnd(102).display_state, WindowDisplayState.MINIMIZED)
            self.assertEqual(wr.get_window_by_hwnd(101).display_state, WindowDisplayState.NORMAL)
            # Ephemeral HWND/PID never persisted into ContextStore
            ctx = eng.context_store.get_context()
            self.assertFalse(hasattr(ctx, "hwnd"))
            self.assertFalse(hasattr(ctx, "pid"))

    def test_04_multiple_same_app_windows_remain_ambiguous_for_named_target(self):
        wr = _SpyMockWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Notes A - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        ))
        wr.add_window(WindowInfo(
            hwnd=103, pid=2003, title="Notes B - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=wr, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            res = eng.process_command_to_result("minimize Notepad")
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("Ambiguous target", res.message)
            self.assertEqual(wr.calls, [])

    def test_05_foreground_hwnd_closes_before_execution_rejected(self):
        wr = self._make_desktop()
        fg_id = EphemeralForegroundIdentity(
            hwnd=102, pid=2002, title="New Tab - Google Chrome",
            observed_at_monotonic=time.monotonic(), require_still_foreground=True,
        )
        act = WindowMinimizeAction(target="New Tab - Google Chrome", window_resolver=wr, foreground_identity=fg_id)
        self.assertTrue(act.validate()[0])

        wr.remove_window(102)
        ok, msg, data = act.execute()
        self.assertFalse(ok)
        self.assertEqual(data.get("status"), "STALE_TARGET")
        self.assertIn("stale or closed", msg.lower())
        self.assertEqual(wr.calls, [])

    def test_06_foreground_hwnd_reused_with_different_pid_rejected(self):
        wr = self._make_desktop()
        fg_id = EphemeralForegroundIdentity(
            hwnd=102, pid=2002, title="New Tab - Google Chrome",
            observed_at_monotonic=time.monotonic(), require_still_foreground=True,
        )
        act = WindowMinimizeAction(target="New Tab - Google Chrome", window_resolver=wr, foreground_identity=fg_id)
        self.assertTrue(act.validate()[0])

        # Same HWND recycled for a different PID
        wr.add_window(WindowInfo(
            hwnd=102, pid=9999, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        ok, msg, data = act.execute()
        self.assertFalse(ok)
        self.assertEqual(data.get("status"), "IDENTITY_CHANGED")
        self.assertIn("identity changed", msg.lower())
        self.assertEqual(wr.calls, [])

    def test_07_foreground_switches_between_resolution_and_execution_rejected(self):
        wr = self._make_desktop()
        fg_id = EphemeralForegroundIdentity(
            hwnd=102, pid=2002, title="New Tab - Google Chrome",
            observed_at_monotonic=time.monotonic(), require_still_foreground=True,
        )
        act = WindowMinimizeAction(target="New Tab - Google Chrome", window_resolver=wr, foreground_identity=fg_id)
        self.assertTrue(act.validate()[0])

        # User switches focus to Notepad before execute()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        ok, msg, data = act.execute()
        self.assertFalse(ok)
        self.assertEqual(data.get("status"), "FOREGROUND_CHANGED")
        self.assertIn("foreground window changed", msg.lower())
        self.assertEqual(wr.calls, [])

    def test_08_empty_title_foreground_window_fails_closed(self):
        wr = _SpyMockWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=301, pid=3001, title="", class_name="CustomClass",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=wr, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            res = eng.process_command_to_result("minimize it")
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("no identifiable title", res.message.lower())
            self.assertEqual(wr.calls, [])

    def test_09_missing_window_resolver_returns_structured_failure_never_raises(self):
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine()  # window_resolver is None by default
            self.assertIsNone(eng.window_resolver)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "notepad"

            for cmd in ("minimize it", "minimize Notepad", "close this window", "close window Notepad"):
                with self.subTest(cmd=cmd):
                    res = eng.process_command_to_result(cmd)
                    self.assertEqual(res.status, ExecutionStatus.FAILED)
                    self.assertEqual(res.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    self.assertIn("unavailable", res.message.lower())

                    msg_str = eng.process_command(cmd)
                    self.assertIn("unavailable", msg_str.lower())

    def test_10_explicit_named_target_independent_of_foreground_context(self):
        wr = self._make_desktop()  # Chrome (102) is foreground, Notepad (101) is background
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=wr, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "chrome"

            res = eng.process_command_to_result("minimize Notepad")
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("minimize", 101)])

    def test_11_explicit_last_opened_window_distinct_from_current_foreground(self):
        wr = self._make_desktop()  # Chrome (102) is foreground
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=wr, allow_minimize=True)
            eng.state = ArcEngine.STATE_ACTIVE
            eng.context_store._context.active_app = "chrome"
            eng.context_store._context.last_opened_app = "notepad"
            eng.context_store._context.active_app_from_focus = True

            res = eng.process_command_to_result("minimize the last opened window")
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("minimize", 101)])

    def test_12_and_13_contextual_close_routes_through_window_close_retains_hmac_and_freeze(self):
        parser = IntentParser()
        for phrase in (
            "close this window",
            "close that window",
            "close the active window",
            "close the current window",
        ):
            parsed = parser.parse(phrase)
            self.assertEqual(parsed.goal, "CLOSE_WINDOW", f"Phrase {phrase!r} routed to {parsed.goal}")

        # Preserve CLOSE_APP / CLOSE_WINDOW / EXIT distinctions
        self.assertEqual(parser.parse("close Notepad").goal, "CLOSE_APP")
        self.assertEqual(parser.parse("close window Notepad").goal, "CLOSE_WINDOW")
        self.assertEqual(parser.parse("exit").goal, "EXIT")

        wr = self._make_desktop()
        # 12: Routes through WindowCloseAction cleanly, never AppCloser
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as mock_app_close:
            eng = ArcEngine(window_resolver=wr, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            res = eng.process_command_to_result("close the active window")
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            self.assertEqual(wr.calls, [("close", 102)])
            mock_app_close.assert_not_called()

        # 13a: Controller-mode freeze blocks contextual CLOSE_WINDOW
        wr2 = self._make_desktop()
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            eng_frozen = ArcEngine(window_resolver=wr2, allow_close=True)
            eng_frozen.state = ArcEngine.STATE_ACTIVE
            res_frozen = eng_frozen.process_command_to_result("close this window")
            self.assertEqual(res_frozen.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res_frozen.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.assertEqual(wr2.calls, [])

        # 13b: Direct WindowCloseAction with foreground binding still requires HMAC grant
        with patch.dict(os.environ, _clean_env(), clear=True):
            fg_id = EphemeralForegroundIdentity(
                hwnd=102, pid=2002, title="New Tab - Google Chrome",
                observed_at_monotonic=time.monotonic(), require_still_foreground=True,
            )
            wc = WindowCloseAction(
                target="New Tab - Google Chrome", window_resolver=wr2, foreground_identity=fg_id
            )
            self.assertTrue(wc.validate()[0])
            exec_ok, exec_msg, exec_data = wc.execute()
            self.assertFalse(exec_ok)
            self.assertEqual(exec_data.get("status"), "AUTHORIZATION_REQUIRED")
            self.assertIn("missing ExecutionEngine", exec_msg)

    def test_14_stale_observation_exceeding_ttl_rejected(self):
        wr = self._make_desktop()
        stale_fg = EphemeralForegroundIdentity(
            hwnd=102,
            pid=2002,
            title="New Tab - Google Chrome",
            observed_at_monotonic=time.monotonic() - 10.0,
            require_still_foreground=True,
            ttl_seconds=2.0,
        )
        act = WindowMinimizeAction(
            target="New Tab - Google Chrome", window_resolver=wr, foreground_identity=stale_fg
        )
        ok_val, val_msg = act.validate()
        self.assertFalse(ok_val)
        self.assertIn("ttl", val_msg.lower())

        ok_exec, exec_msg, exec_data = act.execute()
        self.assertFalse(ok_exec)
        self.assertEqual(exec_data.get("status"), "STALE_OBSERVATION")
        self.assertEqual(wr.calls, [])

    def test_15_failed_blocked_not_verified_do_not_update_verified_context(self):
        wr = self._make_desktop()
        # Blocked close preserves active_app
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            eng_b = ArcEngine(window_resolver=wr, allow_close=True)
            eng_b.state = ArcEngine.STATE_ACTIVE
            eng_b.context_store._context.active_app = "Google Chrome"
            res_b = eng_b.process_command_to_result("close this window")
            self.assertEqual(res_b.status, ExecutionStatus.BLOCKED)
            self.assertEqual(eng_b.context_store.get_context().active_app, "Google Chrome")

        # Failed default-deny does not alter active_app
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng_f = ArcEngine(window_resolver=wr)
            eng_f.state = ArcEngine.STATE_ACTIVE
            eng_f.context_store._context.active_app = "Google Chrome"
            res_f = eng_f.process_command_to_result("minimize it")
            self.assertEqual(res_f.status, ExecutionStatus.FAILED)
            self.assertEqual(eng_f.context_store.get_context().active_app, "Google Chrome")

        # NOT_VERIFIED close (window remains present after dispatch) must not clear active_app
        wr.set_simulate_false_success(102, True)
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng_nv = ArcEngine(window_resolver=wr, allow_close=True)
            eng_nv.execution_engine.observer.timeout_seconds = 0.05
            eng_nv.state = ArcEngine.STATE_ACTIVE
            eng_nv.context_store._context.active_app = "Google Chrome"
            res_nv = eng_nv.process_command_to_result("close this window")
            self.assertIn(res_nv.status, (ExecutionStatus.FAILED, ExecutionStatus.NOT_VERIFIED))
            self.assertEqual(eng_nv.context_store.get_context().active_app, "Google Chrome")

    def test_16_no_raw_numeric_hwnd_accepted_from_nl_or_gemini(self):
        parser = IntentParser()
        for cmd in ("focus 101", "minimize 101", "maximize 101", "restore 101", "move 101 to 10 20", "resize 101 to 800 600"):
            self.assertEqual(parser.parse(cmd).goal, IntentParser.INTENT_UNKNOWN, f"Raw numeric {cmd!r} should reject")

        prop = parse_and_validate_proposal(json.dumps({
            "status": "PROPOSED",
            "intents": [{"goal": "MINIMIZE_WINDOW", "entities": {"target": "102"}}],
        }))
        self.assertEqual(prop.status, ProposalStatus.INVALID)

        # Direct ArcEngine._validate_intents_supported defense-in-depth + numbered title never hits HWND 101
        wr = self._make_desktop()
        eng = ArcEngine(window_resolver=wr, allow_focus=True, allow_minimize=True, allow_close=True)
        eng.state = ArcEngine.STATE_ACTIVE
        ok, err = eng._validate_intents_supported([Intent(goal="MINIMIZE_WINDOW", entities={"target": "102"})])
        self.assertFalse(ok)
        self.assertIn("raw numeric", err.lower())
        with patch.dict(os.environ, _clean_env(), clear=True):
            res_focus_num = eng.process_command_to_result("focus window 101")
            self.assertEqual(res_focus_num.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.calls, [])

    def test_17_and_18_no_ambiguous_contextual_dispatch_and_default_deny_unchanged(self):
        wr = self._make_desktop()
        resolver = WindowsApiResolver()
        self.assertFalse(resolver._allow_focus)
        self.assertFalse(resolver._allow_minimize)
        self.assertFalse(resolver._allow_close)

        with patch.dict(os.environ, _clean_env(), clear=True):
            # 17: Ambiguous contextual Gemini command blocked before execution
            reasoner = GeminiReasoner(transport=_StubTransport({
                "status": "PROPOSED",
                "intents": [{"goal": "MINIMIZE_WINDOW", "entities": {"target": "it"}}],
            }))
            eng_amb = ArcEngine(reasoner=reasoner, window_resolver=wr, allow_minimize=True)
            eng_amb.state = ArcEngine.STATE_ACTIVE
            eng_amb.context_store._context.active_app = "notepad"  # conflicts with Chrome foreground
            amb_res = eng_amb.process_command_to_result("minimize it")
            self.assertEqual(amb_res.status, ExecutionStatus.FAILED)
            self.assertEqual(wr.calls, [])

            # 18: Default-deny blocks valid "minimize the active window"
            eng_default = ArcEngine(window_resolver=wr)
            eng_default.state = ArcEngine.STATE_ACTIVE
            den_res = eng_default.process_command_to_result("minimize the active window")
            self.assertEqual(den_res.status, ExecutionStatus.FAILED)
            self.assertEqual(den_res.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("not authorized", den_res.message.lower())
            self.assertEqual(wr.calls, [])


if __name__ == "__main__":
    unittest.main()
