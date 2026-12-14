"""
M6.3.18 independent audit: confirmed wrong-target findings, as regression tests.

Each test asserts the fail-closed behaviour ARC should have. They are marked
``xfail(strict=True)`` because the current code still exhibits the defect; when a
fix lands, the test starts passing, strict xfail turns that into a failure, and the
marker must be removed. That keeps the finding from being silently forgotten.

Findings:
- A1 (HIGH): AppResolver legacy Start Menu fallback returns the first token match
  after ``_fuzzy_match`` has rejected the query as ambiguous or unmatched.
- A2 (HIGH): window targets match on raw title substrings, so "close the right
  window" closes a window titled "Copyright notice - Word".
- A3 (MEDIUM): tab phrasings that name a site still pass ``validate_app_close_target``.
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from actions import validate_app_close_target
from app_resolver import AppResolver
from arc_engine import ArcEngine
from models import ExecutionStatus, WindowDisplayState, WindowInfo
from window_resolver import MockWindowResolver


def _resolver_with_start_menu(shortcut_names):
    """AppResolver whose only discovery source is a temporary Start Menu folder."""
    tmp = tempfile.mkdtemp(prefix="arc_audit_sm_")
    start_menu = os.path.join(tmp, "Microsoft\\Windows\\Start Menu\\Programs")
    os.makedirs(start_menu, exist_ok=True)
    for name in shortcut_names:
        with open(os.path.join(start_menu, name + ".lnk"), "w", encoding="utf-8"):
            pass
    resolver = AppResolver(trusted_roots=[tmp])
    resolver._check_execution_alias = lambda _n: None
    resolver._find_uwp_app = lambda _n: None
    resolver._resolve_builtin = lambda _n: None
    env = {"APPDATA": tmp, "PROGRAMDATA": os.path.join(tmp, "absent"), "PATH": ""}
    return resolver, env, tmp


class TestA1LegacyStartMenuFallbackBypassesAmbiguityRejection(unittest.TestCase):
    CASES = [
        (["Visual Studio Code"], "visual studio"),
        (["Microsoft Teams classic", "Microsoft Teams (work or school)"], "microsoft teams"),
        (["Adobe Acrobat Reader", "Adobe Acrobat Distiller"], "adobe acrobat"),
    ]

    @pytest.mark.xfail(strict=True, reason="A1: legacy _resolve_start_menu returns first token match")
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


class _Spy(MockWindowResolver):
    def __init__(self):
        super().__init__()
        self.log = []

    def close_window(self, hwnd):
        self.log.append(("close", hwnd))
        return super().close_window(hwnd)


class TestA2WindowTitleSubstringTargeting(unittest.TestCase):
    @pytest.mark.xfail(strict=True, reason="A2: 'right' matches 'Copyright' in a window title")
    def test_close_the_right_window_does_not_close_unrelated_title_match(self):
        resolver = _Spy()
        resolver.add_window(WindowInfo(
            hwnd=8, pid=10, title="Copyright notice - Word", process_name="winword.exe",
            class_name="OpusApp", display_state=WindowDisplayState.NORMAL,
            is_visible=True, is_responsive=True, is_foreground=False,
        ))
        with patch("app_closer.AppCloser.close_app") as app_close:
            engine = ArcEngine(window_resolver=resolver, allow_close=True)
            engine.state = ArcEngine.STATE_ACTIVE
            result = engine.process_command_to_result("close the right window")
        self.assertEqual(resolver.log, [])
        app_close.assert_not_called()
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)


class TestA3NamedTabPhrasesReachAppClose(unittest.TestCase):
    PHRASE_TARGETS = [
        "the youtube tab",
        "the gmail tab",
        "the tab with youtube in it",
        "all tabs except this one",
    ]

    @pytest.mark.xfail(strict=True, reason="A3: named-tab phrases pass validate_app_close_target")
    def test_tab_targets_are_not_valid_app_close_targets(self):
        accepted = [t for t in self.PHRASE_TARGETS if validate_app_close_target(t)[0]]
        self.assertEqual(accepted, [])

    def test_legitimate_tab_substring_app_names_still_valid(self):
        for name in ("tableau", "minitab", "tabnine", "crontab", "arc"):
            self.assertTrue(validate_app_close_target(name)[0], name)


if __name__ == "__main__":
    unittest.main()
