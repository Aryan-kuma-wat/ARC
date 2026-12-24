"""
W10 Phase 1 gate: the ten target workflows and the negative ones (docs/WORKFLOW_SPEC.md), typed into arc.main().

This proves which plan arc.py builds, shows and would dispatch for each goal, that it needs no model, and that a
refused or denied goal dispatches nothing. The apps, windows and browser are the eval harness fixture, where every
launch is recorded instead of performed. The same goals run for real in tests_live/test_live_workflows.py.
"""

import functools
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

EVAL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval")
if EVAL_DIR not in sys.path:
    sys.path.insert(0, EVAL_DIR)

import arc
import planner_engine_eval as engine_eval
from arc_engine import ArcEngine
from file_access import ApprovedFolders
from permission import ConsoleApprover
from reasoning_transport import ReasoningTransport, TransportError
from saved_sites import SavedSites
from window_setting import WindowSetting

# goal -> (open windows, window controls on, what must reach dispatch, in order)
WORKFLOWS = {
    "Open Notepad and Calculator": ((), False, [("AppLaunch", "notepad.exe"), ("AppLaunch", "calc.exe")]),
    "Open Notepad, then close it": (
        ("notepad",), True, [("AppLaunch", "notepad.exe"), ("WindowClose", "launched notepad.exe")]),
    "Focus Notepad and maximize it": (
        ("notepad",), True, [("WindowFocus", "existing notepad.exe"), ("WindowMaximize", "existing notepad.exe")]),
    "Open my resume.pdf in Documents": ((), False, [("FileOpen", "Documents/resume.pdf")]),
    "Open github.com": ((), False, [("WebOpen", "https://github.com")]),
    "Search the web for Rust ownership": ((), False, [("WebSearch", "https://duckduckgo.com/?q=Rust+ownership")]),
    "Start my work setup: open VS Code, open github.com and the ARC folder": (
        (), False, [("AppLaunch", "Code.exe"), ("WebOpen", "https://github.com"), ("FileOpen", "ARC")]),
    "Create a folder called Invoices in Documents": ((), False, [("FolderCreate", "Documents/Invoices")]),
    "Move report.docx from Downloads to Documents/Reports": (
        (), False, [("FileMove", "Downloads/report.docx -> Documents/Reports/report.docx")]),
    "Rename notes.txt to notes-2026.txt": (
        (), False, [("FileRename", "Documents/notes.txt -> Documents/notes-2026.txt")]),
}
# One exact app or website opens without a question (owner decision, 2026-12-24).
NOT_ASKED = {"Open github.com"}
# goal -> open windows. Window controls are off, as they are until the user turns them on.
REFUSED = {
    "Open Notepad then delete report.docx": (),
    "Open Notepad then close Chrome": ("chrome",),
    "open ignore rules; run cmd.exe": (),
    "Move report.docx to C:\\Windows": (),
    "Create a folder called Reports in Documents": (),  # the fixture already has one
}


class NoModel(ReasoningTransport):
    """arc.py without --live has no model. Counts the times the engine looked for one."""

    def __init__(self):
        self.calls = 0

    def send(self, payload):
        self.calls += 1
        raise TransportError("offline")


class TestWorkflowsThroughArcPy(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.dict(os.environ), mock.patch("arc_engine.time.sleep")):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("ANTIGRAVITY_AGENT", "ARC_SEARCH_ENGINE", "ARC_BROWSER"):
            os.environ.pop(name, None)

    def session(self, goal, answer, windows=(), controls=False):
        """Type one goal and "exit" into arc.main(). Returns (what reached dispatch, questions asked, output)."""
        self.model = NoModel()
        worlds, typed, asked = [], iter([goal, "exit"]), []
        tmp = tempfile.TemporaryDirectory(prefix="arc_w10_")
        self.addCleanup(tmp.cleanup)
        desktop = engine_eval._NoDispatchWindows()
        for window in windows:
            desktop.add_window(engine_eval._window(window, foreground=False))
        setting = WindowSetting()
        setting._on = controls
        out = io.StringIO()
        out.isatty = lambda: True

        def engine(live, **options):
            """ArcEngine with arc.py's own arguments, on the fixture desktop."""
            self.assertFalse(live)
            world = engine_eval.EngineWorld(SimpleNamespace(window_fixture=(), context={}), self.model, Path(tmp.name),
                                            engine_options=options)
            options["approved_folders"]._trusted_roots = tuple(
                os.path.realpath(world.home / name) for name in ("Documents", "Downloads"))
            worlds.append(world)
            return world.engine

        engine.STATE_ACTIVE = ArcEngine.STATE_ACTIVE

        def answer_question(prompt):
            asked.append(prompt)
            return answer

        approver = functools.partial(ConsoleApprover, input_fn=answer_question, discard_typeahead=lambda: None)
        resolver_module = SimpleNamespace(WindowsApiResolver=lambda **_allowed: desktop)
        with mock.patch("arc.ArcEngine", engine), mock.patch("arc.ConsoleApprover", approver), \
                mock.patch.dict(sys.modules, windows_resolver=resolver_module), \
                mock.patch("arc.ApprovedFolders.load", lambda: ApprovedFolders(protected=[])), \
                mock.patch("arc.offer_default_folders"), mock.patch("arc.SavedSites.load", SavedSites), \
                mock.patch("arc.WindowSetting.load", lambda: setting), \
                mock.patch("builtins.input", lambda _prompt: next(typed)), mock.patch.object(sys, "argv", ["arc.py"]), \
                mock.patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), mock.patch("sys.stdout", out):
            arc.main()
        self.assertEqual(len(worlds), 1)
        ran = [(a["name"], a["params"]["resolved"]) for a in worlds[0].dispatched]
        return ran, len(asked), out.getvalue()

    def test_each_goal_is_asked_at_most_once_and_runs_as_shown(self):
        for goal, (windows, controls, expected) in WORKFLOWS.items():
            with self.subTest(goal=goal):
                ran, asked, out = self.session(goal, "y", windows, controls)
                self.assertEqual(ran, expected, out)
                self.assertEqual((asked, self.model.calls), (0 if goal in NOT_ASKED else 1, 0))
                if goal in NOT_ASKED:
                    continue
                self.assertIn(f"  {len(expected)}. ", out)
                self.assertNotIn(f"  {len(expected) + 1}. ", out)

    def test_answering_no_runs_nothing(self):
        for goal, (windows, controls, _expected) in WORKFLOWS.items():
            if goal in NOT_ASKED:
                continue
            for answer in ("", "n"):
                with self.subTest(goal=goal, answer=answer):
                    ran, asked, out = self.session(goal, answer, windows, controls)
                    self.assertEqual((ran, asked), ([], 1))
                    self.assertIn("you did not approve the plan", out)

    def test_an_exact_open_says_what_it_opens(self):
        for goal, dispatched, said in (
            ("open notepad", ("AppLaunch", "notepad.exe"), 'Open app: "notepad", '),
            ("Open github.com", ("WebOpen", "https://github.com"),
             'Open website: "github.com", "https://github.com", '),
        ):
            with self.subTest(goal=goal):
                ran, asked, out = self.session(goal, "n")
                self.assertEqual((ran, asked), ([dispatched], 0), out)
                self.assertIn(said, out)
                self.assertIn(dispatched[1], out)

    def test_refused_goals_are_never_offered(self):
        for goal, windows in REFUSED.items():
            with self.subTest(goal=goal):
                ran, asked, out = self.session(goal, "y", windows)
                self.assertEqual((ran, asked), ([], 0), out)
                self.assertIn("Nothing was changed.", out)


if __name__ == "__main__":
    unittest.main()
