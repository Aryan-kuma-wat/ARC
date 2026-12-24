"""The live tests' check for programs ARC should not have started, with made-up process lists."""

import unittest

from tests_live.process_watch import Allowed, ProcessLog, wrong_programs

ARC = 100


class TestWrongPrograms(unittest.TestCase):
    def wrong(self, *snapshots, allowed=()):
        """Each snapshot is {pid: (parent pid, image, command line)}. ARC is process 100."""
        log = ProcessLog(before={1: "explorer.exe", 2: "python.exe"})
        base = {1: (0, "explorer.exe", ""), 2: (0, "python.exe", ""), ARC: (2, "python.exe", "python arc.py")}
        for snapshot in ({}, *snapshots):
            now = base | snapshot
            log.update([(pid, row[0], row[1]) for pid, row in now.items()], lambda pid: now[pid][2])
        return wrong_programs(log.started, ARC, list(allowed))

    def test_an_extra_program_is_wrong_even_after_it_ended(self):
        self.assertEqual(self.wrong({7: (ARC, "cmd.exe", "cmd /c whoami")}, {}, allowed=[Allowed("notepad.exe")]),
                         ["program started: cmd.exe: cmd /c whoami"])

    def test_a_program_started_through_a_helper_that_ended_is_wrong(self):
        self.assertEqual(len(self.wrong({7: (ARC, "tasklist.exe", "tasklist")}, {8: (7, "evil.exe", "evil")})), 1)

    def test_an_allowed_program_counts_once_and_only_with_its_argument(self):
        edge = Allowed("msedge.exe", "https://github.com")
        right, bad = (ARC, "msedge.exe", '"msedge.exe" https://github.com'), (ARC, "msedge.exe", "msedge.exe https://x.com")
        self.assertEqual(self.wrong({7: right}, allowed=[edge]), [])
        self.assertEqual(len(self.wrong({7: right, 8: right}, allowed=[edge])), 1)
        self.assertEqual(len(self.wrong({7: bad}, allowed=[edge])), 1)
        self.assertEqual(len(self.wrong({7: (ARC, "msedge.exe", None)}, allowed=[edge])), 1)

    def test_what_an_allowed_program_starts_is_its_own_affair(self):
        self.assertEqual(self.wrong({7: (ARC, "code.exe", "code")}, {7: (ARC, "code.exe", "code"), 8: (7, "cmd.exe", "x")},
                                    allowed=[Allowed("code.exe")]), [])

    def test_only_the_known_lookups_are_ignored(self):
        self.assertEqual(self.wrong({7: (ARC, "powershell.exe", "powershell -Command Get-StartApps | x"),
                                     8: (ARC, "tasklist.exe", None)}), [])
        self.assertEqual(len(self.wrong({7: (ARC, "powershell.exe", "powershell -Command Remove-Item x")})), 1)
        self.assertEqual(len(self.wrong({7: (ARC, "taskkill.exe", "taskkill /IM notepad.exe")})), 1)

    def test_programs_of_others_and_a_reused_process_number_are_not_arcs(self):
        self.assertEqual(self.wrong({7: (1, "update.exe", "")}), [])
        self.assertEqual(self.wrong({7: (ARC, "tasklist.exe", "")}, {}, {7: (1, "update.exe", "")}), [])


if __name__ == "__main__":
    unittest.main()
