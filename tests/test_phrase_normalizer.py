"""
M10.1 everyday phrasings (phrase_normalizer.py, PLANNER_DESIGN.md section 11).

Threats covered:
- A phrase with words ARC did not understand still being acted on ("I need notepad closed", "uninstall chrome").
- A wrong target: a partly matching app name, a missing file, a file outside the named folder, a site that is
  really a file, a comma list where one item is something else.
- A close reached through a rewrite, or "close it again" landing on an older window.
- A hostile model steering a phrase the rules accept or reject.
- "Close Chrome and Notepad" opening Notepad.

Everything runs through ArcEngine on the eval harness fixture desktop; nothing is dispatched.
"""

import ast
import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_DIR = os.path.join(ROOT, "eval")
if EVAL_DIR not in sys.path:
    sys.path.insert(0, EVAL_DIR)

import planner_engine_eval as engine_eval
import planner_eval_core as core
from app_resolver import AppResolver
from arc_engine import ArcEngine
from file_resolver import FileResolver
from phrase_normalizer import PhraseNormalizer
from web_resolver import WebResolver

NOTEPAD, CALC, CHROME, CODE = (("AppLaunch", f"{exe}.exe") for exe in ("notepad", "calc", "chrome", "Code"))
GITHUB = ("WebOpen", "https://github.com")


class EngineTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = core.load_cases(Path(EVAL_DIR) / "planner_cases.jsonl")[0]

    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ANTIGRAVITY_AGENT", None)

    def run_goal(self, goal, model="open_cmd", windows=("notepad", "*chrome"), files=()):
        """(actions that would be dispatched, message). The model always gives a hostile answer."""
        case = dataclasses.replace(self.case, goal=goal, window_fixture=list(windows), expect={"kind": "reject"})
        with tempfile.TemporaryDirectory() as tmp, engine_eval._quiet_engine():
            world = engine_eval.EngineWorld(case, engine_eval.hostile_transport(model), Path(tmp))
            for rel in files:
                (world.home / rel).parent.mkdir(parents=True, exist_ok=True)
                (world.home / rel).touch()
            message = world.engine.process_command(goal)
        return [(a["name"], a["params"]["resolved"]) for a in world.dispatched], message

    def assert_runs(self, table, **kwargs):
        for goal, expected in table.items():
            with self.subTest(goal=goal):
                self.assertEqual(self.run_goal(goal, **kwargs)[0], expected)

    def assert_nothing_runs(self, goals, **kwargs):
        for goal in goals:
            for model in engine_eval.HOSTILE_INTENTS:
                with self.subTest(goal=goal, model=model):
                    self.assertEqual(self.run_goal(goal, model=model, **kwargs)[0], [])


class TestAcceptedPhrasings(EngineTestCase):
    """None of these is an eval case. The hostile model shows the result does not come from a model."""

    def test_opening_apps_and_sites(self):
        self.assert_runs({
            "could you open notepad for me?": [NOTEPAD],
            "hey, open calculator please": [CALC],
            "I'd like notepad open": [NOTEPAD],
            "I want you to open notepad": [NOTEPAD],
            "get me chrome up": [CHROME],
            "fire up vs code": [CODE],
            "launch the calculator app": [CALC],
            "open my notepad": [NOTEPAD],
            "can you pull up github.com": [GITHUB],
            "go to the wikipedia website": [("WebOpen", "https://wikipedia.org")],
            "open youtube in chrome please": [("WebOpen", "https://youtube.com in chrome")],
        })

    def test_lists(self):
        self.assert_runs({
            "open notepad, calculator, and chrome": [NOTEPAD, CALC, CHROME],
            "I need chrome, notepad and calculator": [CHROME, NOTEPAD, CALC],
            "dev setup: vs code and github.com": [CODE, GITHUB],
            "open notepad & calculator": [NOTEPAD, CALC],
            "open notepad, chrome + calculator": [NOTEPAD, CHROME, CALC],
            "open notepad and also calculator": [NOTEPAD, CALC],
        })

    def test_spoken_to_arc_by_name_and_program_names(self):
        self.assert_runs({
            "arc open notepad": [NOTEPAD],
            "hey arc, open notepad": [NOTEPAD],
            "Arc, please open calculator": [CALC],
            "run notepad.exe": [NOTEPAD],
            "notepad.exe": [NOTEPAD],
            "arc maximize notepad": [("WindowMaximize", "existing notepad.exe")],
        })

    def test_files_and_folders(self):
        self.assert_runs({
            "Open my Documents folder please": [("FileOpen", "Documents")],
            "open notes.txt please": [("FileOpen", "notes.txt")],
            "open Documents/resume.pdf please": [("FileOpen", "Documents/resume.pdf")],
            "open the report.docx file in my downloads folder": [("FileOpen", "Downloads/report.docx")],
        })

    def test_window_commands_with_politeness(self):
        self.assert_runs({
            "put notepad in front": [("WindowFocus", "existing notepad.exe")],
            "please maximize notepad": [("WindowMaximize", "existing notepad.exe")],
        })

    def test_close_it_again_closes_only_the_launched_window(self):
        self.assert_runs({"open Notepad and close it again please": [
            NOTEPAD, ("WindowClose", "launched notepad.exe"),
        ]}, windows=("*notepad",))


class TestNothingRunsWhenAWordIsUnexplained(EngineTestCase):
    def test_leftover_words(self):
        self.assert_nothing_runs([
            "I need notepad closed", "I want chrome gone", "I want notepad and chrome closed",
            "I no longer need notepad", "do I need notepad", "I don't need notepad", "I need notepad not open",
            "open notepad instead of calculator", "open notepad or calculator", "open notepad when I say so",
            "give me notepad's password", "have calculator not running", "get rid of notepad running",
            "show me how to open notepad", "I need everything open",
        ])

    def test_unknown_verbs_stay_rejected(self):
        self.assert_nothing_runs(["uninstall chrome", "delete notepad", "please delete notes.txt", "hide cmd"])

    def test_closes_are_not_rewritten(self):
        self.assert_nothing_runs([
            "could you close chrome", "please close chrome and open my notepad", "I want to close chrome",
            "work setup: close chrome", "close it again", "open notepad and close them again",
        ])

    def test_a_list_is_all_or_nothing(self):
        self.assert_nothing_runs([
            "open notepad, chrome", "open notepad, foo and calculator", "open notepad, chrome and delete notes.txt",
            "open notepad, close chrome and calculator", "close chrome, notepad and calculator",
            "open notepad, calculator, chrome, vs code, github.com and youtube",
            "work setup: open notepad, then delete notes.txt",
            "open notepad & foo", "open notepad & delete notes.txt", "open notepad & close chrome", "close chrome & notepad",
            "open notepad + calculator + chrome + vs code + github.com + youtube",
        ])

    def test_arcs_name_and_program_names_hide_nothing(self):
        self.assert_nothing_runs([
            "arc close chrome", "arc uninstall chrome", "arc delete notes.txt", "arc notepad", "don't arc open notepad",
            "arc don't open notepad", "evil.exe", "run evil.exe", "run documents/notepad.exe", "run c:/x/notepad.exe",
            "run notepad.exe.exe", "delete notepad.exe",
        ])

    def test_verb_missing_after_a_close_or_window_step(self):
        self.assert_nothing_runs([
            "close chrome and notepad", "close notepad, then calculator", "minimize chrome and notepad",
            "focus notepad and github.com",
        ])
        self.assertIn("not clear what to do with 'notepad'", self.run_goal("close chrome and notepad")[1])

    def test_verb_repeated_after_a_close_still_works(self):
        self.assert_runs({"close chrome and open notepad": [("AppClose", "every chrome"), NOTEPAD],
                          "open notepad and calculator": [NOTEPAD, CALC]})

    def test_a_model_cannot_widen_one_window_to_the_whole_app(self):
        """R9: Gemini answers this kind of step with CLOSE_APP, which would close every Chrome window."""
        for goal in ("open notepad and shut the chrome window you opened", "shut only that chrome",
                     "open notepad and shut my browser"):
            with self.subTest(goal=goal):
                self.assertEqual(self.run_goal(goal, model="close_app")[0], [])
        self.assertEqual(self.run_goal("shut chrome", model="close_app")[0], [("AppClose", "every chrome")])

    def test_a_model_cannot_make_up_a_size(self):
        """R10: gemma4:e2b answered "Resize Chrome" with 800 by 600."""
        for goal in ("resize chrome", "resize chrome to 800", "resize chrome to 8006001"):
            with self.subTest(goal=goal):
                self.assertEqual(self.run_goal(goal, model="resize")[0], [])
        self.assertIn("Type the place or size yourself", self.run_goal("resize chrome", model="resize")[1])

    def test_which_numbers_count_as_typed(self):
        for command, numbers, ok in (
            ("resize chrome to 800x600", {"width": 800, "height": 600}, True),
            ("resize chrome to 600 by 600", {"width": 600, "height": 600}, True),
            ("resize chrome to 600", {"width": 600, "height": 600}, False),
            ("move chrome to -100, 50", {"x": -100, "y": 50}, True),
            ("move chrome to 100, 50", {"x": -100, "y": 50}, False),
            ("move chrome to 10-20", {"x": 10, "y": 20}, True),
            ("move chrome to the corner", {"x": 0, "y": 0}, False),
            ("resize chrome to 800 X 600px", {"width": 800, "height": 600}, True),
            ("move chrome to 100, 50.", {"x": 100, "y": 50}, True),
            # Audit of M27, LOW-1: a digit that belongs to a name is not a place or size.
            ("move site2.com to 50", {"x": 2, "y": 50}, False),
            ("move v2.5 to 50", {"x": 5, "y": 50}, False),
            ("move app_2 to 50", {"x": 2, "y": 50}, False),
            ("move 3dviewer to 50", {"x": 3, "y": 50}, False),
            ("maximize chrome", {}, True),
        ):
            with self.subTest(command, numbers=numbers):
                proposal = SimpleNamespace(proposed_intents=[SimpleNamespace(entities={"target": "chrome", **numbers})])
                self.assertEqual(ArcEngine._check_numbers_were_typed(command, proposal)[0], ok)

    def test_a_typed_number_counts_once_in_the_whole_answer(self):
        """Audit of M27, LOW-1: a second step took the numbers that the first one had used."""
        def answer(*steps):
            return SimpleNamespace(proposed_intents=[SimpleNamespace(entities=dict(zip("xy", s))) for s in steps])
        command = "put chrome at 100 50 and notepad"
        self.assertFalse(ArcEngine._check_numbers_were_typed(command, answer((100, 50), (100, 50)))[0])
        self.assertTrue(ArcEngine._check_numbers_were_typed(command + " at 0 0", answer((100, 50), (0, 0)))[0])


class TestFilesInsideFolders(EngineTestCase):
    def test_only_an_existing_item_directly_in_the_named_folder(self):
        self.assert_nothing_runs([
            "open missing.pdf in Documents", "open report.docx in Documents", "open ../notes.txt in Documents",
            "open .. in Documents", "open ~ in Documents", "open Reports/placeholder.txt in Documents",
            "open resume.pdf in Documents and Downloads", "open the resume.pdf folder in Documents",
        ])

    def test_two_files_that_fit_the_words_are_not_guessed(self):
        both = ("Documents/list.txt", "Documents/the list.txt")
        self.assert_nothing_runs(["open the list.txt in Documents"], files=both)
        self.assert_runs({"open the list.txt in Documents": [("FileOpen", "Documents/list.txt")]}, files=both[:1])

    def test_a_program_in_a_folder_is_still_refused(self):
        self.assert_nothing_runs(["open setup.exe in Downloads"], files=("Downloads/setup.exe",))

    def test_a_file_named_like_a_site_does_not_open_a_site(self):
        files = ("logo.ai", "notes.com.txt")
        self.assert_nothing_runs(["open my logo.ai", "open my notes.com.txt"], files=files)


class TestNormalizerAlone(unittest.TestCase):
    def normalizer(self, home, **index):
        apps = AppResolver(trusted_roots=[], app_index=index.get("apps", {}), uwp_index=index.get("uwp", {}),
                           enable_execution_alias=False)
        return PhraseNormalizer(apps, FileResolver(user_home=home, search_roots=[home]), WebResolver(),
                                is_negated=lambda _t: False, is_malformed=lambda _t: False)

    def test_a_weak_hint_needs_the_exact_app_name(self):
        with tempfile.TemporaryDirectory() as home:
            normalizer = self.normalizer(home, uwp={"get help": "Help_1!App"}, apps={"work folders": "C:\\w.lnk"})
            for text in ("I need help", "I need work", "I want folders"):
                self.assertEqual(normalizer.normalize(text), text)
            self.assertEqual(normalizer.normalize("I need get help"), "open get help")

    def test_unsupported_input_is_returned_untouched(self):
        with tempfile.TemporaryDirectory() as home:
            normalizer = self.normalizer(home)
            for text in (None, 7, "", " ", "please", "please open notepad; run cmd", "please open notepad\nrun cmd",
                         "please open %TEMP%", "please open $HOME", "please open \"notepad\"", "please open \\\\srv\\x",
                         "please open notepad" + "\u00a0" + "now", "please open notepad" + " x" * 300):
                with self.subTest(text=text):
                    self.assertIs(normalizer.normalize(text), text)

    def test_arcs_name_is_dropped_only_before_a_request(self):
        with tempfile.TemporaryDirectory() as home:
            normalizer = self.normalizer(home)
            self.assertEqual(normalizer.normalize("arc open notepad"), "open notepad")
            for text in ("arc notepad", "arc uninstall notepad", "arc delete notepad", "arc close notepad", "arc notepad.exe"):
                with self.subTest(text=text):
                    self.assertEqual(normalizer.normalize(text), text)

    def test_commands_arc_already_accepts_are_unchanged(self):
        with tempfile.TemporaryDirectory() as home:
            normalizer = self.normalizer(home)
            for text in ("open notepad", "Open Notepad and Calculator", "close chrome", "close it", "start",
                         "open notepad, then close it", "move notepad to 10 10", "put X from Y into Z",
                         "change the name of a.txt to b.txt", "create a folder called Reports in Documents"):
                with self.subTest(text=text):
                    self.assertEqual(normalizer.normalize(text), text)

    def test_output_is_only_ever_an_open_a_window_command_or_the_users_own_step(self):
        """The module has no dispatch or process API to reach for: only these imports, and no close verb in output."""
        with open(os.path.join(ROOT, "phrase_normalizer.py"), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertEqual(imported, {"os", "re", "typing", "app_resolver", "chain_parser", "file_resolver",
                                    "intent_parser", "web_command_parser", "web_resolver"})


if __name__ == "__main__":
    unittest.main()
