"""
What the installer is built from, checked without building it. tests_live/test_installer.py checks the built one.

Threats covered: a library packed without its licence, a build step that someone else can change after the review, and a
release made from a file that was not tested for that commit.
"""

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from installer import draft_release, third_party_notices

ROOT = Path(__file__).resolve().parent.parent
LICENCE = "\n".join(third_party_notices.IN_PYTHONS_LICENCE.values())

# One phrase of every part that is compiled into python312.dll or packed as one of its modules.
INSIDE_PYTHON = ("Makoto Matsumoto and Takuji Nishimura", "WIDE Project", "Timothy O'Malley <", "Autonomous Zones",
                 "Lance Ellinghouse", "Secret Labs AB", "Marek Majkowski <", "Lucent Technologies", "Don Owens",
                 "Sun Microsystems, Inc. be liable", "MagicStack Inc.", "HACL* Contributors")


class TestNotices(unittest.TestCase):
    def test_a_library_that_nobody_looked_up_is_named(self):
        known = ["python312.dll", "_ssl.pyd", "VCRUNTIME140.dll", "api-ms-win-crt-math-l1-1-0.dll", "libffi-8.dll",
                 "libcrypto-3.dll", "libssl-3-x64.dll", "sqlite3.dll", "_ctypes.pyd", "unicodedata.pyd", "pyexpat.pyd",
                 "_tkinter.pyd", "tcl86t.dll", "base_library.zip", "init.tcl"]
        self.assertEqual(third_party_notices.unknown_libraries(known), [])
        new = ["win32api.pyd", "_cffi_backend.pyd", "PIL\\_imaging.cp312-win_amd64.pyd", "evil.dll", "libcrypto-3.dll.dll",
               "xpython312.dll", "tool.EXE"]
        self.assertEqual(third_party_notices.unknown_libraries(known + new),
                         sorted(name.split("\\")[-1] for name in new))

    def test_the_file_holds_both_parts(self):
        text = third_party_notices.notices(LICENCE)
        for part in ("Expat maintainers", "Stefan Krah", "Mark Adler", LICENCE, *INSIDE_PYTHON):
            self.assertIn(part, text)

    def test_a_licence_that_is_missing_stops_the_build(self):
        for name, words in third_party_notices.IN_PYTHONS_LICENCE.items():
            with self.subTest(name), self.assertRaisesRegex(SystemExit, name):
                third_party_notices.notices(LICENCE.replace(words, ""))
        with self.assertRaisesRegex(SystemExit, "evil.dll"):
            third_party_notices.write("no such folder", ["evil.dll"])
        with mock.patch("sys.version_info", (3, 13, 0)), self.assertRaisesRegex(SystemExit, "another Python"):
            third_party_notices.write("no such folder", [])


class TestBuildSteps(unittest.TestCase):
    def test_every_action_is_pinned_to_one_commit(self):
        """A tag such as v4 can be moved to other code later. A commit cannot."""
        used = [name for file in (ROOT / ".github/workflows").glob("*.yml")
                for name in re.findall(r"uses:\s*(\S+)", file.read_text(encoding="utf-8"))]
        self.assertGreater(len(used), 5)
        self.assertEqual([u for u in used if not re.fullmatch(r"[\w/-]+@[0-9a-f]{40}", u)], [])

    def test_every_build_tool_has_a_hash(self):
        lines = (ROOT / "installer/requirements.txt").read_text(encoding="utf-8").splitlines()
        named = [line for line in lines if line and not line.startswith(("#", " "))]
        self.assertTrue(named)
        self.assertEqual([line for line in named if not re.fullmatch(r"\S+==\S+ \\", line)], [])
        self.assertGreaterEqual(sum("--hash=sha256:" in line for line in lines), len(named))


class TestDraftRelease(unittest.TestCase):
    RUN = {"id": 7, "path": ".github/workflows/tests.yml", "event": "push", "head_branch": "main", "head_sha": "abc",
           "status": "completed", "conclusion": "success", "head_repository": {"full_name": "owner/arc"}}

    def find(self, *runs):
        return draft_release.tested_run([{**self.RUN, **run} for run in runs], "abc", "owner/arc")

    def test_only_a_passed_run_for_this_commit_of_main_counts(self):
        self.assertEqual(self.find({}, {"id": 3, "conclusion": "failure"}), 7)
        for other in ({"path": ".github/workflows/other.yml"}, {"event": "pull_request"}, {"head_branch": "fix/x"},
                      {"event": "workflow_dispatch"}, {"head_sha": "abd"}, {"conclusion": "failure"},
                      {"head_repository": {"full_name": "someone/arc"}},
                      {"status": "in_progress", "conclusion": None}):
            with self.subTest(other), self.assertRaises(SystemExit):
                self.find(other)
        with self.assertRaises(SystemExit):
            self.find({}, {"id": 8, "conclusion": "failure"})  # the newest one decides
        with self.assertRaises(SystemExit):
            self.find()

    def test_the_folder_holds_only_the_installer_of_this_version(self):
        for names, ok in ((["ARC-Setup-1.2.3.exe"], True), (["ARC-Setup-1.2.4.exe"], False), ([], False),
                          (["ARC-Setup-1.2.3.exe", "more.exe"], False)):
            with self.subTest(names), tempfile.TemporaryDirectory() as folder:
                for name in names:
                    (Path(folder) / name).write_bytes(b"x")
                if ok:
                    self.assertEqual(draft_release.installer_in(folder, "1.2.3").name, names[0])
                else:
                    with self.assertRaises(SystemExit):
                        draft_release.installer_in(folder, "1.2.3")

    def test_the_notes_name_the_version_and_the_hash(self):
        template = draft_release.NOTES.read_text(encoding="utf-8")
        text = draft_release.notes(template, draft_release.arc_version(), "f" * 64)
        self.assertIn(f"ARC-Setup-{draft_release.arc_version()}.exe", text)
        self.assertIn("f" * 64, text)
        self.assertIn("not production-ready", text)
        for broken in ("{VERSION}", "{SHA256} {OTHER}"):
            with self.subTest(broken), self.assertRaises(SystemExit):
                draft_release.notes(broken, "1.2.3", "f" * 64)


if __name__ == "__main__":
    unittest.main()
