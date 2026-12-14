"""
M6.3.18 / M6.3.19 wrong-target regression and invariant tests.

Findings verified and closed in M6.3.19:
- A1 (HIGH): AppResolver uses a single matching implementation (_fuzzy_match);
  discovery sources feed candidates into it and fail closed on 0 or >1 matches.
- A2 (HIGH): window targets match by process identity or whole-word title tokens,
  never raw title substrings or positional/relational words.
- A3 (MEDIUM): CLOSE_APP targets require a known process allowlist mapping and
  reject standalone 'tab'/'tabs' words while preserving 'tableau', 'minitab',
  'tabnine', 'crontab', and 'arc'.
- LOW: Executor.execute_app fails closed when a bare executable is not found by
  shutil.which rather than falling back to Popen([bare_name]).
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actions import (
    AppCloseAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    validate_app_close_target,
)
from app_closer import AppCloser
from app_resolver import AppResolver
from arc_engine import ArcEngine
from executor import Executor
from intent_parser import IntentParser
from models import (
    ExecutionStatus,
    FailureCategory,
    Intent,
    Plan,
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


def _clean_env():
    env = os.environ.copy()
    env.pop("ANTIGRAVITY_AGENT", None)
    return env


def _resolver_with_start_menu(shortcut_names):
    """AppResolver whose only discovery source is a temporary Start Menu folder."""
    tmp = tempfile.mkdtemp(prefix="arc_audit_sm_")
    start_menu = os.path.join(tmp, "Microsoft\\Windows\\Start Menu\\Programs")
    os.makedirs(start_menu, exist_ok=True)
    for name in shortcut_names:
        with open(os.path.join(start_menu, name + ".lnk"), "w", encoding="utf-8"):
            pass
    resolver = AppResolver(
        trusted_roots=[tmp],
        start_menu_roots=[start_menu],
        install_roots=[],
        uwp_index={},
        enable_execution_alias=False,
    )
    resolver._resolve_builtin = lambda _n: None
    env = {"APPDATA": tmp, "PROGRAMDATA": os.path.join(tmp, "absent"), "PATH": ""}
    return resolver, env, tmp


class TestA1LegacyStartMenuFallbackBypassesAmbiguityRejection(unittest.TestCase):
    CASES = [
        (["Visual Studio Code"], "visual studio"),
        (["Microsoft Teams classic", "Microsoft Teams (work or school)"], "microsoft teams"),
        (["Adobe Acrobat Reader", "Adobe Acrobat Distiller"], "adobe acrobat"),
    ]

    def test_unresolved_or_ambiguous_query_fails_closed(self):
        leaks = []
        for shortcuts, query in self.CASES:
            resolver, env, tmp = _resolver_with_start_menu(shortcuts)
            try:
                with patch.dict(os.environ, env):
                    index = resolver._get_app_index()
                    fuzzy = resolver._fuzzy_match(query, list(index.keys()))
                    resolved = resolver.resolve(query)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            # _fuzzy_match already refuses these; resolve() must agree.
            self.assertIsNone(fuzzy, f"precondition: fuzzy matcher refuses {query!r}")
            if resolved is not None:
                leaks.append((query, os.path.basename(resolved)))
        self.assertEqual(leaks, [], f"Wrong or arbitrary app selected: {leaks}")

    def test_open_vs_code_positive_resolution_hermetic(self):
        resolver, env, tmp = _resolver_with_start_menu(["Visual Studio Code"])
        try:
            with patch.dict(os.environ, env):
                resolved = resolver.resolve("vs code")
                self.assertIsNotNone(resolved)
                self.assertTrue(resolved.lower().endswith("visual studio code.lnk"))
                self.assertIsNone(resolver.resolve("visual studio"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_duplicate_shortcut_names_in_subfolders_fail_closed(self):
        tmp = tempfile.mkdtemp(prefix="arc_audit_dup_sm_")
        try:
            dir_a = os.path.join(tmp, "VendorA")
            dir_b = os.path.join(tmp, "VendorB")
            os.makedirs(dir_a, exist_ok=True)
            os.makedirs(dir_b, exist_ok=True)
            for d in (dir_a, dir_b):
                with open(os.path.join(d, "MyTool.lnk"), "w", encoding="utf-8"):
                    pass
            resolver = AppResolver(
                trusted_roots=[tmp],
                start_menu_roots=[tmp],
                install_roots=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            resolver._resolve_builtin = lambda _n: None
            self.assertIsNone(resolver.resolve("mytool"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class _Spy(MockWindowResolver):
    def __init__(self):
        super().__init__()
        self.log = []

    def close_window(self, hwnd):
        self.log.append(("close", hwnd))
        return super().close_window(hwnd)

    def set_foreground_window(self, hwnd):
        self.log.append(("focus", hwnd))
        return super().set_foreground_window(hwnd)


class TestA2WindowTitleSubstringTargeting(unittest.TestCase):
    def test_close_the_right_window_does_not_close_unrelated_title_match(self):
        resolver = _Spy()
        resolver.add_window(WindowInfo(
            hwnd=8, pid=10, title="Copyright notice - Word", process_name="winword.exe",
            class_name="OpusApp", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app") as app_close:
            engine = ArcEngine(window_resolver=resolver, allow_close=True)
            engine.state = ArcEngine.STATE_ACTIVE
            result = engine.process_command_to_result("close the right window")
        self.assertEqual(resolver.log, [])
        app_close.assert_not_called()
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)

    def test_positional_and_relational_words_rejected_at_parse_and_preflight(self):
        parser = IntentParser()
        resolver = _Spy()
        resolver.add_window(WindowInfo(
            hwnd=8, pid=10, title="Copyright notice - Word", process_name="winword.exe",
            class_name="OpusApp", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        resolver.add_window(WindowInfo(
            hwnd=9, pid=11, title="Other Next Left Previous This That", process_name="notepad.exe",
            class_name="Notepad", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        words = ("right", "left", "next", "other", "this", "that", "previous")
        with patch.dict(os.environ, _clean_env(), clear=True):
            engine = ArcEngine(window_resolver=resolver, allow_close=True, allow_focus=True, allow_minimize=True)
            engine.state = ArcEngine.STATE_ACTIVE
            for w in words:
                for cmd in (f"focus the {w} window", f"focus {w}", f"minimize the {w} window"):
                    parsed = parser.parse(cmd)
                    self.assertEqual(parsed.goal, IntentParser.INTENT_UNKNOWN, cmd)
                    res = engine.process_command_to_result(cmd)
                    self.assertEqual(res.status, ExecutionStatus.FAILED, cmd)

                if w not in ("this", "that"):
                    for c_cmd in (f"close the {w} window", f"close {w} window", f"close {w}"):
                        self.assertEqual(parser.parse(c_cmd).goal, IntentParser.INTENT_UNKNOWN, c_cmd)
                        self.assertEqual(engine.process_command_to_result(c_cmd).status, ExecutionStatus.FAILED, c_cmd)
                else:
                    # Bare "close this" / "close that" without foreground identity fails closed
                    self.assertEqual(engine.process_command_to_result(f"close {w}").status, ExecutionStatus.FAILED)

                # Direct Window*Action preflight rejection
                for act in (
                    WindowFocusAction(target=w, window_resolver=resolver),
                    WindowMinimizeAction(target=w, window_resolver=resolver),
                    WindowCloseAction(target=w, window_resolver=resolver),
                    WindowMoveAction(target=w, x=10, y=10, window_resolver=resolver),
                    WindowResizeAction(target=w, width=500, height=400, window_resolver=resolver),
                ):
                    ok, msg = act.validate()
                    self.assertFalse(ok, f"{act.name}({w!r}) must fail validation")
                    self.assertIn("positional or relational", msg.lower())

        self.assertEqual(resolver.log, [])

    def test_whole_word_vs_substring_and_process_identity_matching(self):
        resolver = _Spy()
        resolver.add_window(WindowInfo(
            hwnd=21, pid=201, title="notes.txt - Notepad++", process_name="notepad++.exe",
            class_name="Notepad++", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        resolver.add_window(WindowInfo(
            hwnd=22, pid=202, title="Notepad - online editor - Google Chrome", process_name="chrome.exe",
            class_name="Chrome_WidgetWin_1", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        # Without real notepad.exe open, "notepad" must fail closed (must NOT match Notepad++ or Chrome tab)
        act_missing = WindowFocusAction(target="notepad", window_resolver=resolver)
        ok_m, msg_m = act_missing.validate()
        self.assertFalse(ok_m)
        self.assertIn("Window not found", msg_m)

        # Partial substring "rep" must NOT match "Project Report - Word"
        resolver.add_window(WindowInfo(
            hwnd=23, pid=203, title="Project Report - Word", process_name="WINWORD.EXE",
            class_name="OpusApp", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        # Default process mode must NOT match title word "Report" or substring "rep"
        self.assertFalse(WindowFocusAction(target="rep", window_resolver=resolver).validate()[0])
        self.assertFalse(WindowFocusAction(target="Report", window_resolver=resolver).validate()[0])
        # Explicit match_mode="title" rejects partial substring "rep" but matches whole-word "Report"
        self.assertFalse(WindowFocusAction(target="rep", window_resolver=resolver, match_mode="title").validate()[0])
        act_report = WindowFocusAction(target="Report", window_resolver=resolver, match_mode="title")
        self.assertTrue(act_report.validate()[0])
        self.assertEqual(act_report.resolved_hwnd, 23)

        # Adding real notepad.exe makes "notepad" resolve strictly to hwnd 24 by process identity
        resolver.add_window(WindowInfo(
            hwnd=24, pid=204, title="Untitled - Notepad", process_name="notepad.exe",
            class_name="Notepad", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        act_np = WindowFocusAction(target="notepad", window_resolver=resolver)
        self.assertTrue(act_np.validate()[0])
        self.assertEqual(act_np.resolved_hwnd, 24)

    def test_two_matching_windows_fail_closed_listing_candidates(self):
        resolver = _Spy()
        resolver.add_window(WindowInfo(
            hwnd=31, pid=301, title="Draft A - Notepad", process_name="notepad.exe",
            class_name="Notepad", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        resolver.add_window(WindowInfo(
            hwnd=32, pid=302, title="Draft B - Notepad", process_name="notepad.exe",
            class_name="Notepad", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        act = WindowFocusAction(target="notepad", window_resolver=resolver)
        ok, msg = act.validate()
        self.assertFalse(ok)
        self.assertIn("Ambiguous", msg)
        self.assertIn("Draft A - Notepad", msg)
        self.assertIn("Draft B - Notepad", msg)
        self.assertIn("31", msg)
        self.assertIn("32", msg)
        self.assertEqual(resolver.log, [])


class TestA3NamedTabPhrasesReachAppClose(unittest.TestCase):
    PHRASE_TARGETS = [
        "the youtube tab",
        "the gmail tab",
        "the tab with youtube in it",
        "all tabs except this one",
    ]

    def test_tab_targets_are_not_valid_app_close_targets(self):
        accepted = [t for t in self.PHRASE_TARGETS if validate_app_close_target(t)[0]]
        self.assertEqual(accepted, [])

    def test_unmapped_non_tab_targets_rejected_by_allowlist(self):
        for bad in ("the youtube page", "unknown_app_xyz", "right", "the right window"):
            ok, _ = validate_app_close_target(bad)
            self.assertFalse(ok, bad)

    def test_legitimate_tab_substring_app_names_still_valid(self):
        for name in ("tableau", "minitab", "tabnine", "crontab", "arc"):
            self.assertTrue(validate_app_close_target(name)[0], name)

    def test_close_notepad_and_close_chrome_positive(self):
        closer = AppCloser()
        self.assertEqual(closer.resolve_app_name_to_process("notepad"), "notepad.exe")
        self.assertEqual(closer.resolve_app_name_to_process("chrome"), "chrome.exe")

        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed")) as mock_close, \
             patch("observer.Observer.is_process_running", return_value=False):
            eng = ArcEngine(allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE

            res_np = eng.process_command_to_result("close notepad")
            self.assertEqual(res_np.status, ExecutionStatus.SUCCESS)
            res_ch = eng.process_command_to_result("close chrome")
            self.assertEqual(res_ch.status, ExecutionStatus.SUCCESS)
            self.assertEqual([c[0][0] for c in mock_close.call_args_list], ["notepad", "chrome"])


class TestLowExecutorBareExecutableFailClosed(unittest.TestCase):
    @patch("executor.subprocess.Popen")
    @patch("executor.shutil.which", return_value=None)
    def test_missing_bare_executable_fails_without_popen_fallback(self, mock_which, mock_popen):
        executor = Executor()
        ok, msg = executor.execute_app("nonexistent_bare_tool_m6319")
        self.assertFalse(ok)
        self.assertIn("Failed to launch application", msg)
        mock_which.assert_called_once_with("nonexistent_bare_tool_m6319")
        mock_popen.assert_not_called()


class TestB1NaturalLanguageWindowProcessAllowlist(unittest.TestCase):
    """M6.3.20 B1: Natural-language window targets resolve strictly by process identity unless titled/named explicitly."""

    def _make_desktop(self):
        resolver = _Spy()
        resolver.add_window(WindowInfo(
            hwnd=101, pid=1001, title="Top Secret plan.txt - Notepad", process_name="notepad.exe",
            class_name="Notepad", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=True,
        ))
        resolver.add_window(WindowInfo(
            hwnd=102, pid=1002, title="First draft - Google Docs - Google Chrome", process_name="chrome.exe",
            class_name="Chrome_WidgetWin_1", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        resolver.add_window(WindowInfo(
            hwnd=103, pid=1003, title="Front page.psd - Photoshop", process_name="Photoshop.exe",
            class_name="Photoshop", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        return resolver

    def test_nl_title_words_fail_closed_with_zero_dispatch(self):
        for cmd in (
            "close the top window",
            "close the first window",
            "close the front window",
        ):
            with self.subTest(cmd=cmd):
                resolver = self._make_desktop()
                with patch.dict(os.environ, _clean_env(), clear=True):
                    eng = ArcEngine(window_resolver=resolver, allow_close=True)
                    eng.state = ArcEngine.STATE_ACTIVE
                    res = eng.process_command_to_result(cmd)
                    self.assertNotEqual(res.status, ExecutionStatus.SUCCESS)
                    self.assertEqual(resolver.log, [])

    def test_explicit_titled_and_named_window_commands_and_process_identity_work(self):
        # 1. Explicit quoted titled window closes exact match (HWND 101)
        resolver1 = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng1 = ArcEngine(window_resolver=resolver1, allow_close=True)
            eng1.state = ArcEngine.STATE_ACTIVE
            res1 = eng1.process_command_to_result('close the window titled "Top Secret plan.txt - Notepad"')
            self.assertEqual(res1.status, ExecutionStatus.SUCCESS)
            self.assertEqual(resolver1.log, [("close", 101)])

        # 2. Explicit unquoted named window matches unique whole-word title tokens
        resolver2 = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng2 = ArcEngine(window_resolver=resolver2, allow_close=True)
            eng2.state = ArcEngine.STATE_ACTIVE
            res2 = eng2.process_command_to_result("close the window named Top Secret")
            self.assertEqual(res2.status, ExecutionStatus.SUCCESS)
            self.assertEqual(resolver2.log, [("close", 101)])

        # 3. "close notepad" works by process identity (CLOSE_APP -> notepad.exe)
        with patch.dict(os.environ, _clean_env(), clear=True), \
             patch("app_closer.AppCloser.close_app", return_value=(True, "Closed")) as mock_close, \
             patch("observer.Observer.is_process_running", return_value=False):
            eng3 = ArcEngine(allow_close=True)
            eng3.state = ArcEngine.STATE_ACTIVE
            res3 = eng3.process_command_to_result("close notepad")
            self.assertEqual(res3.status, ExecutionStatus.SUCCESS)
            mock_close.assert_called_once_with("notepad")

        # 4. "close notepad window" targets notepad.exe window by process identity
        resolver4 = self._make_desktop()
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng4 = ArcEngine(window_resolver=resolver4, allow_close=True)
            eng4.state = ArcEngine.STATE_ACTIVE
            res4 = eng4.process_command_to_result("close notepad window")
            self.assertEqual(res4.status, ExecutionStatus.SUCCESS)
            self.assertEqual(resolver4.log, [("close", 101)])

        # 5. Contextual "close this window" / "close that window" remains bound to EphemeralForegroundIdentity (HWND 101)
        for ctx_cmd in ("close this window", "close that window"):
            resolver_ctx = self._make_desktop()
            with patch.dict(os.environ, _clean_env(), clear=True):
                eng_ctx = ArcEngine(window_resolver=resolver_ctx, allow_close=True)
                eng_ctx.state = ArcEngine.STATE_ACTIVE
                res_ctx = eng_ctx.process_command_to_result(ctx_cmd)
                self.assertEqual(res_ctx.status, ExecutionStatus.SUCCESS)
                self.assertEqual(resolver_ctx.log, [("close", 101)])

    def test_explicit_titled_window_ambiguous_fails_closed_listing_candidates(self):
        resolver = _Spy()
        resolver.add_window(WindowInfo(
            hwnd=201, pid=2001, title="Top Secret A - Notepad", process_name="notepad.exe",
            class_name="Notepad", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        resolver.add_window(WindowInfo(
            hwnd=202, pid=2002, title="Top Secret B - Notepad", process_name="notepad.exe",
            class_name="Notepad", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        with patch.dict(os.environ, _clean_env(), clear=True):
            eng = ArcEngine(window_resolver=resolver, allow_close=True)
            eng.state = ArcEngine.STATE_ACTIVE
            res = eng.process_command_to_result('close the window titled "Top Secret"')
            self.assertEqual(res.status, ExecutionStatus.FAILED)
            self.assertIn("Ambiguous", res.message)
            self.assertIn("Top Secret A - Notepad", res.message)
            self.assertIn("Top Secret B - Notepad", res.message)
            self.assertEqual(resolver.log, [])


class TestB2WindowsApiResolverKernel32Injection(unittest.TestCase):
    """M6.3.20 B2: Injecting user32 without kernel32 must fail fast with ValueError."""

    def test_user32_without_kernel32_raises_value_error(self):
        mock_user32 = MagicMock()
        with self.assertRaises(ValueError):
            WindowsApiResolver(user32=mock_user32)

    def test_user32_with_stub_kernel32_does_not_probe_real_os(self):
        mock_user32 = MagicMock()
        mock_user32.IsWindow.return_value = 1
        mock_user32.IsWindowVisible.return_value = 1
        mock_user32.IsIconic.return_value = 0
        mock_user32.IsZoomed.return_value = 0
        mock_user32.IsHungAppWindow.return_value = 0
        mock_user32.GetWindowThreadProcessId.side_effect = (
            lambda h, ptr: ((setattr(ptr._obj, "value", 4) if (ptr and hasattr(ptr, "_obj")) else None) or 1)
        )
        mock_user32.GetWindowTextLengthW.return_value = 7
        mock_user32.GetWindowTextW.side_effect = lambda h, buf, l: setattr(buf, "value", "Notepad") or 7
        mock_user32.GetClassNameW.side_effect = lambda h, buf, l: setattr(buf, "value", "Notepad") or 7
        mock_user32.GetForegroundWindow.return_value = 101
        mock_kernel32 = MagicMock()
        mock_kernel32.OpenProcess.return_value = 0

        resolver = WindowsApiResolver(user32=mock_user32, kernel32=mock_kernel32)
        info = resolver.get_window_by_hwnd(101)
        self.assertIsNotNone(info)
        self.assertIsNone(info.process_name)
        mock_kernel32.OpenProcess.assert_called_once()


if __name__ == "__main__":
    unittest.main()
