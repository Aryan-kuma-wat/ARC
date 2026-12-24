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

    def test_continue_after_a_step_that_could_not_run(self):
        """Step 1 renames the file that step 2 needs, so step 2 is refused when its turn comes."""
        first = self.make(DOCUMENTS / "arc-live-m16.txt", b"first")
        renamed = self.expect_new(DOCUMENTS / "arc-live-m16-old.txt")
        moved = self.expect_new(DOWNLOADS / first.name)
        lines = self.run_goal(f"rename {first.name} in Documents to {renamed.name} then "
                              f"move {first.name} from Documents to Downloads then open notepad",
                              "Rename file", "Move file", "Open app")
        self.assertTrue(renamed.exists() and not moved.exists(), lines)
        self.assertEqual(self.new("notepad.exe"), set())
        self.assertIn("2 steps are left", self.report)
        first.write_bytes(b"second")
        self.allow("notepad.exe")
        self.run_goal("continue", "Move file", "Open app")
        self.assertEqual((renamed.read_bytes(), moved.read_bytes()), (b"first", b"second"))
        self.assertTrue(self.new("notepad.exe"))
        self.assertIn("There is nothing to continue", self.arc.command("continue").report)


if __name__ == "__main__":
    unittest.main()
