"""
History, routines and "continue" (M14 to M16) in the real ``python arc.py`` on a real Windows desktop.

DISPOSABLE CI RUNNER ONLY, like test_live_workflows.py.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests_live.arc_terminal import ArcTerminal
from tests_live.test_live_workflows import DOCUMENTS, DOWNLOADS, WorkflowCase


class TestHistory(WorkflowCase):
    @classmethod
    def setUpClass(cls):
        from file_access import settings_dir

        super().setUpClass()
        if os.path.exists(os.path.join(settings_dir(), "history.db")) and not os.environ.get("CI"):
            raise RuntimeError("ARC has a history here. This lane is only for a disposable machine.")

    def setUp(self):
        super().setUp()
        self.addCleanup(self.forget)
        self.assertIn("The history is on", self.arc.command("history on").report)

    def forget(self):
        self.arc.command("routines remove live check")
        self.arc.command("history clear")
        self.arc.command("history off")

    def test_history_is_kept_for_the_next_session_and_can_be_cleared(self):
        self.allow("notepad.exe")
        self.run_exact_open("open notepad")
        with ArcTerminal() as later:
            later.start()
            self.assertIn("open notepad: done and checked", later.command("history").report)
            reply = later.command("history clear", answer="y")
            self.assertEqual(len(reply.plans), 1)
            self.assertIn("from the history", reply.report)
            self.assertIn("(nothing yet)", later.command("history").report)

    def test_a_routine_asks_and_opens(self):
        self.arc.command("routines add live check: open notepad")
        refused = self.arc.command("run live check", answer="n")
        self.assertEqual((len(refused.plans), self.new("notepad.exe")), (1, set()))
        self.allow("notepad.exe")
        self.run_goal("run live check", "Open app")
        self.assertTrue(self.new("notepad.exe"))
        self.assertIn("ARC checked that it worked 1 of the last 1 times", self.arc.command("routines").report)

    def test_continue_after_a_step_that_did_not_work(self):
        """
        Another program (this test) holds the file of step 2 open, so Windows refuses to move it. ARC tried that step,
        so "continue" offers only the step after it. tests/test_recovery.py covers a step that ARC refused itself.
        """
        first = self.make(DOCUMENTS / "arc-live-m16.txt", b"to rename")
        held = self.make(DOCUMENTS / "arc-live-m16-held.txt", b"to move")
        renamed = self.expect_new(DOCUMENTS / "arc-live-m16-old.txt")
        moved = self.expect_new(DOWNLOADS / held.name)
        with held.open("rb"):
            lines = self.run_goal(f"rename {first.name} in Documents to {renamed.name} then "
                                  f"move {held.name} from Documents to Downloads then open notepad",
                                  "Rename file", "Move file", "Open app")
        self.assertEqual((renamed.read_bytes(), held.read_bytes()), (b"to rename", b"to move"), lines)
        self.assertFalse(moved.exists())
        self.assertEqual(self.new("notepad.exe"), set())
        self.assertIn("1 step is left: open notepad", self.report)
        self.allow("notepad.exe")
        self.run_goal("continue", "Open app")
        self.assertTrue(self.new("notepad.exe"))
        self.assertEqual((held.exists(), moved.exists()), (True, False))
        self.assertIn("There is nothing to continue", self.arc.command("continue").report)

    def test_steps_that_depend_on_each_other_are_refused_without_a_question(self):
        first = self.make(DOCUMENTS / "arc-live-m24.txt", b"first")
        renamed = self.expect_new(DOCUMENTS / "arc-live-m24-old.txt")
        moved = self.expect_new(DOWNLOADS / first.name)
        reply = self.arc.command(f"rename {first.name} in Documents to {renamed.name} then "
                                 f"move {first.name} from Documents to Downloads then open notepad", answer="n")
        self.assertEqual(reply.plans, [])
        self.assertIn("Nothing was run: step 2 uses", reply.report)
        self.assertEqual((first.read_bytes(), renamed.exists(), moved.exists()), (b"first", False, False))
        self.assertEqual(self.new("notepad.exe"), set())


if __name__ == "__main__":
    unittest.main()
