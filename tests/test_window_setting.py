"""
M13.1 "windows on" / "windows off".

Threats covered:
- Window controls being on without the person's yes: by default, from a damaged or forged file, with no
  terminal, from an odd approver answer, or from a plan or model.
- An engine built while the setting is off having any window permission.
- Turning it on skipping the per-step prompt.
- "windows off" not taking effect.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import arc
from file_access import ApprovedFolders
from models import ExecutionStatus
from permission import ApprovalDecision, PlanApprover
from saved_sites import SavedSites
from trace_logger import TraceLogger
from window_resolver import MockWindowResolver
from window_setting import WindowSetting, WindowSettingError

YES, NO = ApprovalDecision.APPROVED, ApprovalDecision.DENIED
CAPABILITIES = ("WindowFocus", "WindowMinimize", "WindowMaximize", "WindowRestore", "WindowMove", "WindowResize",
                "WindowClose", "AppClose")


class Answers(PlanApprover):
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def decide(self, request):
        self.asked.append(request)
        return self.answers.pop(0)


class SettingCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="arc_m131_")
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "settings", "window_controls.json")

    def load(self):
        return WindowSetting.load(self.path)

    def write(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)


class TestSetting(SettingCase):
    def test_off_by_default_and_remembered(self):
        self.assertFalse(self.load().on)
        self.load().change(True)
        self.assertTrue(self.load().on)
        self.load().change(False)
        self.assertFalse(self.load().on)

    def test_only_an_exact_true_turns_it_on(self):
        for text in ('{"window_controls": 1}', '{"window_controls": "true"}', '{"window_controls": [true]}',
                     '{"window_controls": null}', "true", "[]", "{}", "", "{", "[" * 100000):
            with self.subTest(text=text[:40]):
                self.write(text)
                setting = self.load()
                self.assertFalse(setting.on)
                self.assertIn("could not be read", setting.load_error)
                with self.assertRaises(WindowSettingError):
                    setting.change(True)
                self.assertFalse(setting.on)
                with open(self.path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), text, "a damaged file is never overwritten")

    def test_failed_save_never_turns_it_on_but_always_turns_it_off(self):
        setting = self.load()
        with mock.patch("window_setting.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(WindowSettingError):
                setting.change(True)
            self.assertFalse(setting.on)
        setting.change(True)
        with mock.patch("window_setting.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(WindowSettingError):
                setting.change(False)
        self.assertFalse(setting.on)

    def test_only_a_bool_is_accepted(self):
        for value in (1, "on", None):
            with self.subTest(value=value), self.assertRaises(WindowSettingError):
                self.load().change(value)


class TestCommand(SettingCase):
    def test_on_needs_an_explicit_yes(self):
        for answer in (NO, ApprovalDecision.NO_USER, True, "APPROVED", None):
            with self.subTest(answer=answer):
                setting, user = self.load(), Answers(answer)
                self.assertIn("stay off", arc.handle_windows_command("windows on", setting, user))
                self.assertFalse(setting.on)
                self.assertFalse(os.path.exists(self.path))
                self.assertIn("close", user.asked[0].steps[0].title)
                self.assertIn("lose unsaved work", user.asked[0].steps[0].warning)

    def test_on_and_off(self):
        setting = self.load()
        self.assertIn("are on", arc.handle_windows_command(" Windows  ON ", setting, Answers(YES)))
        self.assertTrue(self.load().on)
        self.assertIn("are off", arc.handle_windows_command("windows off", setting, Answers()))
        self.assertFalse(self.load().on)

    def test_anything_else_is_not_this_command(self):
        for command in ("windows on now", "turn windows on", "windows onn", "open notepad then windows on",
                        "window on", "windows settings", ""):
            with self.subTest(command=command):
                self.assertIsNone(arc.handle_windows_command(command, self.load(), Answers()))


class TestEngine(SettingCase):
    def engine(self, on, user):
        setting = self.load()
        if on:
            setting.change(True)
        with mock.patch.dict(sys.modules, windows_resolver=mock.Mock(
                WindowsApiResolver=lambda **allowed: self.resolver_flags.append(allowed) or MockWindowResolver())):
            self.resolver_flags = []
            return arc.build_engine(False, user, ApprovedFolders(), SavedSites(), setting)

    def test_off_gives_no_window_permission(self):
        engine = self.engine(False, Answers())
        self.assertIsNone(engine.window_resolver)
        self.assertEqual(self.resolver_flags, [])
        for name in CAPABILITIES:
            with self.subTest(name=name):
                self.assertFalse(engine.execution_engine.is_capability_authorized(name)[0])

    def test_on_gives_every_window_permission_and_keeps_the_prompt(self):
        user = Answers()
        engine = self.engine(True, user)
        self.assertEqual(len(self.resolver_flags[0]), 7)
        self.assertTrue(all(value is True for value in self.resolver_flags[0].values()))
        for name in CAPABILITIES:
            with self.subTest(name=name):
                self.assertTrue(engine.execution_engine.is_capability_authorized(name)[0])
        self.assertIs(engine.execution_engine._plan_approver, user)

    @unittest.skipIf(os.name == "nt", "windows can be controlled there")
    def test_on_without_windows_stays_unauthorized(self):
        setting = self.load()
        setting.change(True)
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            engine = arc.build_engine(False, Answers(), ApprovedFolders(), SavedSites(), setting)
        self.assertIn("do not work on this computer", out.getvalue())
        self.assertFalse(engine.execution_engine.is_capability_authorized("WindowClose")[0])


class TestSession(SettingCase):
    """arc.main with a real settings file and recorded engines."""

    def run_session(self, *typed, answers=()):
        built, lines = [], iter(typed)
        real = arc.build_engine

        def build(*args):
            with mock.patch.dict(sys.modules, windows_resolver=mock.Mock(
                    WindowsApiResolver=lambda **allowed: MockWindowResolver())):
                built.append(real(*args))
            return built[-1]

        folders = ApprovedFolders()
        with mock.patch("arc.build_engine", build), \
                mock.patch("window_setting.settings_dir", lambda: os.path.dirname(self.path)), \
                mock.patch("arc.ApprovedFolders.load", lambda: folders), mock.patch("arc.offer_default_folders"), \
                mock.patch("arc.SavedSites.load", SavedSites), \
                mock.patch("arc.ConsoleApprover", lambda **_options: Answers(*answers)), \
                mock.patch("builtins.input", lambda _prompt: next(lines)), \
                mock.patch.object(sys, "argv", ["arc.py"]), \
                mock.patch.dict(os.environ), mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            os.environ.pop("ANTIGRAVITY_AGENT", None)
            arc.main()
        return built, out.getvalue()

    def test_refused_window_step_says_how_to_allow_it(self):
        for command in ("close chrome", "minimize chrome", "focus notepad"):
            with self.subTest(command=command):
                _built, out = self.run_session(command, "exit")
                self.assertIn("Not run: window controls are off. Type 'windows on'", out)

    def test_change_takes_effect_at_once_with_a_new_engine(self):
        built, _out = self.run_session("windows on", "windows off", "exit", answers=[YES])
        states = [e.execution_engine.is_capability_authorized("WindowClose")[0] for e in built]
        self.assertEqual(states, [False, True, False])

    def test_no_answer_keeps_the_same_engine(self):
        built, out = self.run_session("windows on", "exit", answers=[NO])
        self.assertEqual(len(built), 1)
        self.assertIn("stay off", out)

    def test_command_is_not_reachable_through_the_engine(self):
        """The same words inside a chain are not a setting change."""
        built, _out = self.run_session("open notepad then windows on", "exit")
        self.assertEqual(len(built), 1)
        self.assertFalse(self.load().on)


class TestTwoWindows(SettingCase):
    """The terminal and the window can be open together. What one takes back, the other must not use or save again."""

    def setUp(self):
        super().setUp()
        self.home = os.path.dirname(os.path.dirname(self.path))
        for module in ("file_access", "saved_sites", "window_setting", "execution_memory"):
            patch = mock.patch(f"{module}.settings_dir", lambda: os.path.dirname(self.path))
            patch.start()
            self.addCleanup(patch.stop)
        for patch in (mock.patch("file_access.default_protected_folders", lambda: ()),
                      mock.patch.dict(sys.modules, windows_resolver=mock.Mock(
                          WindowsApiResolver=lambda **allowed: MockWindowResolver()))):
            patch.start()
            self.addCleanup(patch.stop)

    def session(self, *answers):
        return arc.Session(Answers(*answers))

    def test_a_removed_folder_is_gone_in_the_other_window_and_stays_gone(self):
        x, y = (os.path.join(os.path.realpath(self.home), name) for name in "xy")
        os.mkdir(x)
        os.mkdir(y)
        one, two = self.session(YES), self.session(YES)
        self.assertIn("Added", one.answer(f"folders add {x}"))
        self.assertIn("x", two.answer("folders"))
        self.assertIn("Removed", one.answer(f"folders remove {x}"))
        self.assertIn("Added", two.answer(f"folders add {y}"))
        for session in (one, two, self.session()):
            session.answer("folders")
            self.assertEqual(session.folders.folders, (y,))

    def test_saved_sites_are_shared(self):
        one, two = self.session(), self.session()
        one.answer("sites add bank https://bank.example")
        two.answer("sites add news https://news.example")
        one.answer("sites remove bank")
        two.answer("sites add blog https://blog.example")
        self.assertEqual(set(self.session().saved_sites.sites), {"news", "blog"})
        one, two = SavedSites.load(), SavedSites.load()  # both read before either writes
        one.remove("news")
        two.add("shop", "https://shop.example")
        self.assertEqual(set(SavedSites.load().sites), {"blog", "shop"})

    def test_windows_off_reaches_the_other_window_before_its_next_command(self):
        one, two = self.session(YES), self.session()
        allowed = lambda s: s.engine.execution_engine.is_capability_authorized("WindowClose")[0]  # noqa: E731
        one.answer("windows on")
        two.answer("help me")
        self.assertTrue(allowed(two))
        one.answer("windows off")
        two.answer("close notepad")
        self.assertFalse(allowed(two))

    def test_off_that_could_not_be_saved_stays_off_here(self):
        one = self.session(YES, YES)
        one.answer("windows on")
        with mock.patch("window_setting.os.replace", side_effect=OSError("disk full")):
            one.answer("windows off")
        one.answer("windows")
        self.assertFalse(one.window_setting.on)
        one.answer("windows on")
        one.answer("windows")
        self.assertTrue(one.window_setting.on)


class TestRefusalWording(unittest.TestCase):
    REFUSAL = "Action 'AppClose' (capability 'close') is not authorized by the engine policy."

    def test_never_hides_a_step_that_ran(self):
        logger = TraceLogger()
        trace = logger.start_trace("x", "CLOSE_APP", ["AppClose"])
        logger.end_trace(trace.execution_id, ExecutionStatus.FAILED)
        off = WindowSetting()
        self.assertIn("windows on", arc.explain_windows_off(self.REFUSAL, [trace], off))
        self.assertEqual(arc.explain_windows_off(self.REFUSAL, [], off), self.REFUSAL)
        logger.record_step(trace.execution_id, "AppClose", {}, None)
        self.assertEqual(arc.explain_windows_off(self.REFUSAL, [trace], off), self.REFUSAL)

    def test_settings_file_is_plain_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "w.json")
            WindowSetting(path).change(True)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"window_controls": True})


if __name__ == "__main__":
    unittest.main()
