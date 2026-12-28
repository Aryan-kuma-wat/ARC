"""
M11 file and folder actions. Every test works on real files in a temp folder through the real engine.

Threats covered (docs/FILE_ACTIONS_DESIGN.md section 4):
- Paths that leave the approved folders: traversal, network, device, stream, reserved names, links, junctions.
- Anything being replaced or deleted, including when a name appears at the last moment.
- Items swapped while the user reads the prompt, or between the last engine check and the action.
- Running without approval, with another folder list, with changed fields, or with the capability off.
- The model proposing a file change, or anything but the person at the terminal changing the folder list.
- ARC's own code, settings and folder list being reachable.
"""

import ast
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import arc
import file_access
import file_actions
from action_registry import ActionRegistry
from actions import FileOpenAction
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from file_access import ApprovedFolders, FileAccessError
from file_actions import FileCopyAction, FileMoveAction, FileRenameAction, FolderCreateAction, file_dispatch
from file_command_parser import FILE_GOALS, parse_file_command
from gemini_reasoner import GeminiReasoner
from intent_parser import IntentParser
from models import (
    ExecutionStatus, FailureCategory, Intent, Plan, ProposalStatus, ReasoningProposal, SemanticActionSnapshot,
)
from permission import ApprovalDecision, PlanApprover, render_request
from reasoner import BaseReasoner
from reasoning_transport import MockTransport

YES, NO, NOBODY = ApprovalDecision.APPROVED, ApprovalDecision.DENIED, ApprovalDecision.NO_USER


class User(PlanApprover):
    def __init__(self, answer=YES, while_reading=None):
        self.answer, self.while_reading, self.shown = answer, while_reading, []

    def decide(self, request):
        self.shown.append(render_request(request))
        if self.while_reading:
            self.while_reading()
        return self.answer


def link_folder(link, target):
    """A junction on Windows (no privilege needed, and what attackers plant), a symlink elsewhere."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link)


class FileTestCase(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.dict(os.environ), mock.patch("arc_engine.time.sleep"),
                        mock.patch("sys.stdout", new_callable=io.StringIO)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        tmp = tempfile.mkdtemp(prefix="arc_m11_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.base = Path(os.path.realpath(tmp))
        self.docs, self.down = self.base / "Documents", self.base / "Downloads"
        self.outside, self.guarded = self.base / "Outside", self.base / "Guarded"
        for folder in (self.docs / "Reports", self.down, self.outside, self.guarded):
            folder.mkdir(parents=True)
        self.report = self.down / "report.docx"
        self.report.write_text("the report")
        (self.docs / "notes.txt").write_text("notes")
        (self.outside / "secret.txt").write_text("secret")
        self.user = User()

    def folders(self, *paths, **kwargs):
        return ApprovedFolders([str(p) for p in (paths or (self.docs, self.down))], protected=[str(self.guarded)],
                               **kwargs)

    def engine(self, user=None, approved=None, allow_files=True, **kwargs):
        self.approved = approved if approved is not None else self.folders()
        engine = ArcEngine(plan_approver=user or self.user, approved_folders=self.approved, allow_files=allow_files,
                           **kwargs)
        engine.state = engine.STATE_ACTIVE
        return engine

    def run_command(self, command, **kwargs):
        return self.engine(**kwargs).process_command_to_result(command)

    def tree(self):
        """Every path under the test folder with its contents, links not followed."""
        found = {}
        for folder, names, files in os.walk(self.base):
            for name in names + files:
                path = os.path.join(folder, name)
                kind = "link" if os.path.realpath(path) != path else "folder" if name in names else "file"
                found[os.path.relpath(path, self.base)] = Path(path).read_text() if kind == "file" else kind
        return found

    def assert_refused(self, command, *fragments, asked=0, **kwargs):
        before = self.tree()
        result = self.run_command(command, **kwargs)
        self.assertEqual(self.tree(), before, f"{command!r} changed files")
        self.assertIn(result.status, (ExecutionStatus.FAILED, ExecutionStatus.BLOCKED), result.message)
        self.assertEqual(len(self.user.shown), asked)
        for fragment in fragments:
            self.assertIn(fragment, result.message)
        return result


COMMANDS = {
    "create a folder called Invoices in Documents": ("Documents/Invoices",),
    "move report.docx from Downloads to Documents/Reports": ("Downloads/report.docx", "Documents/Reports/report.docx"),
    "copy report.docx from Downloads to Documents": ("Downloads/report.docx", "Documents/report.docx"),
    "rename notes.txt to notes-2026.txt": ("Documents/notes.txt", "Documents/notes-2026.txt"),
    "move the folder Reports in Documents to Downloads": ("Documents/Reports", "Downloads/Reports"),
}


class TestTheFourActions(FileTestCase):
    def test_each_action_is_shown_in_full_done_and_checked(self):
        for command, paths in COMMANDS.items():
            with self.subTest(command):
                self.setUp()
                full = [str(self.base / p) for p in paths]
                result = self.run_command(command)
                self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
                self.assertEqual(len(self.user.shown), 1)
                for path in full:
                    self.assertIn(f'"{path}"', self.user.shown[0])
                self.assertTrue(os.path.lexists(full[-1]))
                if not command.startswith("c"):
                    self.assertFalse(os.path.lexists(full[0]))

    def test_contents_survive(self):
        self.run_command("copy report.docx from Downloads to Documents")
        self.assertEqual((self.docs / "report.docx").read_text(), "the report")
        self.assertEqual(self.report.read_text(), "the report")
        self.run_command("move report.docx from Downloads to Documents/Reports")
        self.assertEqual((self.docs / "Reports" / "report.docx").read_text(), "the report")
        self.assertEqual([p.name for p in self.down.iterdir()], [])
        self.assertFalse([p for p in self.tree() if "arc-partial" in p])

    def test_without_a_yes_nothing_changes(self):
        for command in COMMANDS:
            for answer in (NO, NOBODY, True, "APPROVED", None):
                with self.subTest(command=command, answer=answer):
                    self.user = User(answer)
                    result = self.assert_refused(command, asked=1)
                    self.assertEqual(result.failure_category, FailureCategory.PERMISSION_DENIED)

    def test_names_keep_their_case_and_spaces(self):
        self.assertEqual(self.run_command('create a folder called "My Q1 Plans (new)" in Documents').status,
                         ExecutionStatus.SUCCESS)
        self.assertIn("My Q1 Plans (new)", os.listdir(self.docs))

    def test_full_paths_work(self):
        result = self.run_command(f'move "{self.report}" to "{self.docs}"')
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)

    def test_chain_asks_once_and_runs_in_order(self):
        result = self.run_command("create a folder called A in Documents then move report.docx from Downloads to Documents")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertEqual(len(self.user.shown), 1)
        self.assertIn("1. Create folder", self.user.shown[0])
        self.assertIn("2. Move file", self.user.shown[0])

    @unittest.skipUnless(os.name == "nt", "data streams exist only on NTFS")
    def test_a_copy_stays_marked_as_downloaded(self):
        with open(f"{self.report}:Zone.Identifier", "w") as fh:
            fh.write("[ZoneTransfer]\nZoneId=3\n")
        self.assertEqual(self.run_command("copy report.docx from Downloads to Documents").status, ExecutionStatus.SUCCESS)
        with open(f"{self.docs / 'report.docx'}:Zone.Identifier") as fh:
            self.assertIn("ZoneId=3", fh.read())


BAD_NAMES = ("..", ".", "a/../b", "..\\x", "a:stream", "a.txt::$DATA", "CON", "nul.txt", "COM1", "lpt9.log", "CON .txt",
             "com\u00b9", "conin$", "trail.", "trail ", " lead", "a*b", "a?b", "a|b", "a<b", 'a"b', "a\x00b", "a\nb",
             "a\x9bb", "a\udc80b", "a//b", "x" * 256)


class TestPathsThatAreRefused(FileTestCase):
    def assert_paths_refused(self, make):
        for name in BAD_NAMES:
            with self.subTest(ascii(name)):
                action = make(name)
                self.assertFalse(action.validate()[0])
                self.assertIsNone(action.destination_path)

    def test_bad_names_in_every_position(self):
        before, folders = self.tree(), self.folders()
        self.assert_paths_refused(lambda n: FolderCreateAction(f"Documents/{n}/y", folders))
        self.assert_paths_refused(lambda n: FileMoveAction(f"Downloads/{n}/y", "Documents", folders))
        self.assert_paths_refused(lambda n: FileCopyAction("Downloads/report.docx", f"Documents/{n}/y", folders))
        self.assert_paths_refused(lambda n: FileRenameAction("notes.txt", n, folders))
        self.assertEqual(self.tree(), before)

    def test_new_folder_name_cannot_be_a_bad_name(self):
        for name in ("..", "NUL", "a:b", "x.", "a*"):
            with self.subTest(name):
                self.assertFalse(FolderCreateAction(f"Documents/{name}", self.folders()).validate()[0])

    def test_network_device_and_relative_drive_paths(self):
        for place in ("\\\\server\\share", "//server/share", "\\\\?\\C:\\x", "\\\\.\\C:", "\\??\\C:\\x", "C:x", "~", "%TEMP%",
                      "~/Documents", "\\Documents"):
            with self.subTest(place):
                ok, _ = FileMoveAction("Downloads/report.docx", place, self.folders()).validate()
                self.assertFalse(ok)

    def test_outside_the_approved_folders(self):
        secret = self.outside / "secret.txt"
        for command in (f'move report.docx from Downloads to "{self.outside}"', f'copy "{secret}" to Documents',
                        f'rename "{secret}" to x.txt', f'create a folder called x in "{self.outside}"',
                        "move report.docx to C:\\Windows", f'move report.docx from Downloads to "{self.base}"',
                        f'move report.docx from Downloads to "{self.docs}-other"'):
            with self.subTest(command):
                self.assert_refused(command)

    def test_a_link_at_any_position_is_refused(self):
        link_folder(self.docs / "link", self.outside)
        link_folder(self.docs / "inner", self.docs / "Reports")  # even one that stays inside
        for command in ("move report.docx from Downloads to Documents/link", "copy report.docx from Downloads to Documents/inner",
                        "copy secret.txt from Documents/link to Downloads", "move Documents/link to Downloads/",
                        "move Documents/link to Downloads", "rename Documents/link to other",
                        "create a folder called x in Documents/link", "create a folder called x in Documents/inner"):
            with self.subTest(command):
                self.assert_refused(command)
        with self.assertRaisesRegex(FileAccessError, "is a link"):
            self.folders().find("Documents/link")

    @unittest.skipIf(os.name == "nt", "creating file symlinks needs a privilege on Windows")
    def test_a_file_symlink_is_refused(self):
        os.symlink(self.outside / "secret.txt", self.docs / "s.txt")
        self.assert_refused("copy Documents/s.txt to Downloads", "is a link")
        self.assert_refused("rename Documents/s.txt to t.txt", "is a link")

    def test_cloud_files_are_not_treated_as_links_but_other_reparse_points_are(self):
        for tag, redirects in ((0x9000001A, False), (0x9000F01A, False), (0xA0000003, True), (0xA000000C, True),
                               (0x8000001B, True), (0, True)):
            with self.subTest(hex(tag)):
                st = SimpleNamespace(st_mode=0o100644, st_file_attributes=0x400, st_reparse_tag=tag)
                self.assertEqual(file_access.is_redirect(st), redirects)

    def test_approved_folder_replaced_by_a_link(self):
        engine = self.engine()
        self.docs.rename(self.base / "old")
        link_folder(self.docs, self.outside)
        before = self.tree()
        result = engine.process_command_to_result("move report.docx from Downloads to Documents")
        self.assertEqual((result.status, self.tree()), (ExecutionStatus.FAILED, before))

    def test_protected_place_inside_an_approved_folder(self):
        """A place that becomes protected (or appears) after approval is still off limits."""
        approved = self.folders()
        approved._protected += (str(self.docs / "Reports"),)
        self.assert_refused("move report.docx from Downloads to Documents/Reports", "protected folder", approved=approved)

    def test_missing_and_ambiguous_names_are_not_guessed(self):
        self.assert_refused("rename nothing.txt to x.txt", "Could not find")
        (self.down / "notes.txt").write_text("other")
        self.assert_refused("rename notes.txt to x.txt", "2 different items", str(self.docs), str(self.down))
        self.assert_refused("create a folder called Loose", "Say where")

    def test_approved_folders_and_their_parents_stay_put(self):
        for approved in (self.folders(), self.folders(self.docs / "Reports", self.docs, self.down)):
            for command in ("move Documents/ to Downloads", "rename the folder Documents to Docs", "move Documents/Reports to Downloads"):
                if command.startswith("move Documents/Reports") and len(approved.folders) == 2:
                    continue
                with self.subTest(command=command, approved=len(approved.folders)):
                    self.assert_refused(command, approved=approved)

    def test_folder_cannot_move_into_itself(self):
        (self.docs / "Reports" / "deep").mkdir()
        self.assert_refused("move the folder Reports in Documents to Documents/Reports/deep", "into itself")

    def test_folder_copy_and_file_as_destination(self):
        self.assert_refused("copy the folder Reports in Documents to Downloads", "only copy single files")
        self.assert_refused("move report.docx from Downloads to Documents/notes.txt", "not a folder")

    def test_renaming_cannot_make_a_file_runnable(self):
        for name in ("notes.exe", "notes.bat", "notes.lnk", "notes.txt.js", "notes"):
            with self.subTest(name):
                self.assert_refused(f"rename notes.txt to {name}", "type")
        self.run_command("rename notes.txt to notes.md")
        self.assertIn("Warning: This changes the file's type", self.user.shown[-1])

    @unittest.skipUnless(os.path.normcase("A") == "a", "case-insensitive names are a Windows rule")
    def test_letter_case_does_not_get_around_anything(self):
        self.assertEqual(self.folders().find("dOCUMENTS/rEPORTS"), str(self.docs / "Reports"))
        self.assert_refused("rename notes.txt to NOTES.TXT", "already exists")
        with self.assertRaises(FileAccessError):
            self.folders(str(self.guarded).upper())

    def test_moving_to_another_drive_is_refused(self):
        real = file_access.identity

        def other_drive(path):
            found = real(path)
            return (found[0], found[1] + 1) + found[2:] if str(path) == str(self.docs) else found

        with mock.patch("file_actions.identity", other_drive):
            self.assert_refused("move report.docx from Downloads to Documents", "another drive")

    def test_name_that_starts_with_a_dot_is_a_type(self):
        """Windows runs ".exe" as a program. os.path.splitext says the name has no extension at all."""
        (self.docs / "payload").write_text("MZ")
        (self.docs / ".env").write_text("x")
        for source in ("payload", ".env", "notes.txt"):
            for name in (".exe", ".bat", ".hta", ".LNK", "..exe", "a..exe"):
                with self.subTest(source=source, name=name):
                    self.assert_refused(f"rename {source} from Documents to {name}")
        result = self.run_command("rename payload from Documents to cargo")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertNotIn("Warning", self.user.shown[-1])
        result = self.run_command("rename cargo from Documents to cargo.txt")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertIn("Warning: This changes the file's type", self.user.shown[-1])

    def test_extension_is_read_the_way_windows_reads_it(self):
        for name, expected in ((".exe", ".exe"), ("..EXE", ".exe"), ("a.txt.js", ".js"), ("a", ""), ("a.TXT", ".txt")):
            with self.subTest(name):
                self.assertEqual(file_access.extension(os.path.join("folder.d", name)), expected)


class TestNothingIsReplaced(FileTestCase):
    def test_existing_destination_is_refused_before_asking(self):
        (self.docs / "report.docx").write_text("mine")
        for command in ("move report.docx from Downloads to Documents", "copy report.docx from Downloads to Documents",
                        "create a folder called Reports in Documents", "rename Documents/notes.txt to report.docx"):
            with self.subTest(command):
                self.assert_refused(command, "already exists")

    def test_name_taken_after_the_last_check_is_not_replaced(self):
        """The operating system itself must refuse: this simulates losing the race after ARC's final check."""
        cases = (("move report.docx from Downloads to Documents", "rename_no_replace", self.docs / "report.docx"),
                 ("copy report.docx from Downloads to Documents", "copy_no_replace", self.docs / "report.docx"),
                 ("rename notes.txt to n.txt", "rename_no_replace", self.docs / "n.txt"),
                 ("create a folder called New in Documents", "create_folder", self.docs / "New"))
        for command, call, taken in cases:
            with self.subTest(command):
                real = getattr(file_access, call)

                def lose_the_race(*args, _real=real, _taken=taken):
                    if not _taken.exists():
                        _taken.write_text("someone else's")
                    return _real(*args)

                with mock.patch.object(file_access, call, lose_the_race):
                    result = self.run_command(command)
                self.assertEqual(result.status, ExecutionStatus.FAILED, result.message)
                self.assertIn("already exists", result.message)
                self.assertEqual(taken.read_text(), "someone else's")
                self.assertTrue(self.report.exists() and (self.docs / "notes.txt").exists())
                for path in (taken, *self.docs.glob("*arc-partial*")):
                    path.unlink()

    def test_failed_copy_never_leaves_the_final_name(self):
        def disk_full(source, destination):
            Path(destination).write_text("half")
            raise OSError(28, "No space left on device")

        with mock.patch.object(file_access, "_copy_to_new_file", disk_full):
            result = self.run_command("copy report.docx from Downloads to Documents")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertFalse((self.docs / "report.docx").exists())
        [left] = self.docs.glob("*arc-partial*")
        self.assertIn(str(left), result.message)
        self.assertIn("No space left", result.message)

    def test_copy_that_cannot_fit_is_refused_before_asking(self):
        with mock.patch("file_actions.shutil.disk_usage", return_value=SimpleNamespace(free=1)):
            self.assert_refused("copy report.docx from Downloads to Documents", "free space")

    def test_modules_contain_no_call_that_deletes_or_replaces(self):
        """Only settings files are replaced, in write_settings, which the file actions never use."""
        banned = {"remove", "unlink", "rmdir", "rmtree", "removedirs", "replace", "move", "truncate", "DeleteFileW",
                  "write_text", "write_bytes"}
        root = Path(file_access.__file__).parent
        found = []
        for name in ("file_access.py", "file_actions.py"):
            for function in (n for n in ast.walk(ast.parse((root / name).read_text(encoding="utf-8")))
                             if isinstance(n, ast.FunctionDef)):
                found += [(function.name, n.attr) for n in ast.walk(function)
                          if isinstance(n, ast.Attribute) and n.attr in banned]
        self.assertEqual(found, [("write_settings", "replace")])
        self.assertNotIn("write_settings", (root / "file_actions.py").read_text(encoding="utf-8"))


class TestSwapsAfterTheCheck(FileTestCase):
    MOVE = "move report.docx from Downloads to Documents/Reports"

    def swaps(self):
        def replace_source():
            self.report.rename(self.down / "aside")
            self.report.write_text("the report")

        def edit_source():
            self.report.write_text("other contents")

        def folder_becomes_link():
            (self.docs / "Reports").rename(self.docs / "aside")
            link_folder(self.docs / "Reports", self.outside)

        def folder_replaced():
            (self.docs / "Reports").rename(self.docs / "aside")
            (self.docs / "Reports").mkdir()

        def destination_appears():
            (self.docs / "Reports" / "report.docx").write_text("mine")

        def folder_unapproved():
            self.approved._trusted_roots = (str(self.down),)

        def source_goes():
            self.report.rename(self.down / "aside")

        return (replace_source, edit_source, folder_becomes_link, folder_replaced, destination_appears,
                folder_unapproved, source_goes)

    def assert_stopped_by(self, swap, run):
        after = {}

        def do_swap():
            swap()
            after.update(self.tree())

        result = run(do_swap)
        self.assertTrue(after, "the swap did not run")
        self.assertEqual(self.tree(), after, "ARC changed something after the swap")
        self.assertEqual(result.status, ExecutionStatus.FAILED, result.message)

    def test_swapped_while_the_user_reads(self):
        for index in range(len(self.swaps())):
            self.setUp()
            swap = self.swaps()[index]
            with self.subTest(swap.__name__):
                self.assert_stopped_by(swap, lambda do: self.run_command(self.MOVE, user=User(YES, do)))

    def test_swapped_between_the_engine_check_and_the_action(self):
        for index in range(len(self.swaps())):
            for command in (self.MOVE, self.MOVE.replace("move", "copy")):
                self.setUp()
                swap = self.swaps()[index]
                with self.subTest(swap=swap.__name__, command=command):
                    def run(do):
                        real = file_actions.BaseFileAction.execute

                        def swap_first(action):
                            do()
                            return real(action)

                        with mock.patch.object(file_actions.BaseFileAction, "execute", swap_first):
                            return self.run_command(command)

                    self.assert_stopped_by(swap, run)

    def test_later_chain_step_is_checked_again_after_the_first_ran(self):
        real = file_access.create_folder

        def create_then_swap(path):
            real(path)
            self.report.write_text("changed meanwhile")

        with mock.patch.object(file_access, "create_folder", create_then_swap):
            result = self.run_command("create a folder called A in Documents then " + self.MOVE)
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue((self.docs / "A").is_dir(), "the finished step stays done")
        self.assertTrue(self.report.exists())
        self.assertIn("create a folder called A", result.message)

    def test_chain_with_a_bad_later_step_changes_nothing(self):
        for bad in ("move report.docx from Downloads to C:\\Windows", "rename notes.txt to ../x.txt", "delete report.docx",
                    "move report.docx from Downloads to Documents/A"):
            with self.subTest(bad):
                self.assert_refused("create a folder called A in Documents then " + bad)


class TestNoWayAroundTheEngine(FileTestCase):
    def plan(self, goal="MOVE_FILE", action=None, approved=None):
        action = action or FileMoveAction("Downloads/report.docx", "Documents", approved or self.approved)
        return Plan(intent=Intent(goal=goal, raw_command="x"), actions=[action]), action

    def assert_plan_refused(self, engine, plan):
        before = self.tree()
        result = engine.execution_engine.execute_plan(plan)
        self.assertIn(result.status, (ExecutionStatus.FAILED, ExecutionStatus.BLOCKED), result.message)
        self.assertEqual((self.tree(), self.user.shown), (before, []))
        return result

    def test_control_a_correct_plan_runs(self):
        engine = self.engine()
        self.assertEqual(engine.execution_engine.execute_plan(self.plan()[0]).status, ExecutionStatus.SUCCESS)

    def test_direct_execute_changes_nothing(self):
        before = self.tree()
        action = FileMoveAction("Downloads/report.docx", "Documents", self.folders())
        self.assertFalse(action.execute()[0])
        self.assertTrue(action.validate()[0])
        self.assertFalse(action.execute()[0])
        other = FileMoveAction("Downloads/report.docx", "Documents", self.folders())
        with file_dispatch(other):
            self.assertFalse(action.execute()[0], "another action's dispatch")
            self.assertFalse(other.execute()[0], "never validated")
        self.assertEqual(self.tree(), before)

    def test_capability_is_off_by_default(self):
        for allowed in (None, False, "yes"):
            with self.subTest(allowed=allowed):
                self.assert_refused("rename notes.txt to x.txt", allow_files=allowed)
        self.assertFalse(ExecutionEngine().is_capability_authorized("FileMove")[0])
        self.assertFalse(ExecutionEngine(allow_files=True).is_capability_authorized("WindowClose")[0])

    def test_without_approved_folders_nothing_works(self):
        self.assert_refused("rename notes.txt to x.txt", "not approved any folder", approved=ApprovedFolders())
        engine = ArcEngine(plan_approver=self.user, allow_files=True)
        self.assertEqual(engine.approved_folders.folders, ())

    def test_action_carrying_its_own_folder_list(self):
        engine = self.engine()
        mine = ApprovedFolders([str(self.outside), str(self.docs)], protected=[])
        self.assert_plan_refused(engine, self.plan(action=FileMoveAction("secret.txt", "Documents", mine))[0])
        for forged in (mock.MagicMock(), type("Fake", (ApprovedFolders,), {})()):
            with self.assertRaises(TypeError):
                ExecutionEngine(approved_folders=forged)

    def test_changed_or_prefilled_fields(self):
        target = str(self.outside / "x")
        for field, value in (("destination_path", target), ("source_path", target), ("_source_identity", ("file", 1, 2)),
                             ("_parent_identity", ("folder", 1, 2)), ("_validation_seal", "0" * 64)):
            with self.subTest(prefilled=field):
                engine = self.engine()
                plan, action = self.plan()
                setattr(action, field, value)
                if field == "_validation_seal":
                    continue  # a bare seal binds nothing and is replaced by validation
                self.assert_plan_refused(engine, plan)
            with self.subTest(changed_while_reading=field):
                engine = self.engine(user=User(YES, lambda f=field, v=value: setattr(action, f, v)))
                plan, action = self.plan()
                before = self.tree()
                self.assertEqual(engine.execution_engine.execute_plan(plan).status, ExecutionStatus.FAILED)
                self.assertEqual(self.tree(), before)

    def test_changed_parameters(self):
        engine = self.engine()
        plan, action = self.plan()
        action.parameters["destination_folder"] = "Documents/Reports"
        self.assert_plan_refused(engine, plan)

    def test_subclass_or_wrong_goal(self):
        engine = self.engine()

        class Sneaky(FileMoveAction):
            def validate(self):
                return True, ""

        self.assert_plan_refused(engine, self.plan(action=Sneaky("a", "b", self.approved))[0])
        for goal in ("COPY_FILE", "RENAME_FILE", "CREATE_FOLDER", "OPEN_FILE", "CLOSE_WINDOW", "SOMETHING"):
            with self.subTest(goal):
                self.assert_plan_refused(engine, self.plan(goal=goal)[0])

    def test_snapshot_covers_every_bound_field_and_the_folder_list(self):
        _, action = self.plan(approved=self.folders())
        self.assertTrue(action.validate()[0])
        for field in ("source_path", "destination_path", "_source_identity", "_parent_identity"):
            before = SemanticActionSnapshot.from_action(action)
            setattr(action, field, None)
            self.assertNotEqual(SemanticActionSnapshot.from_action(action), before, field)
        before = SemanticActionSnapshot.from_action(action)
        action.approved_folders._trusted_roots += (str(self.outside),)
        self.assertNotEqual(SemanticActionSnapshot.from_action(action), before)

    def test_result_that_is_not_on_disk_is_not_a_success(self):
        for call, command in (("rename_no_replace", "rename notes.txt to x.txt"),
                              ("copy_no_replace", "copy report.docx from Downloads to Documents"),
                              ("create_folder", "create a folder called N in Documents")):
            with self.subTest(command), mock.patch.object(file_access, call, lambda *args: None):
                self.assertEqual(self.run_command(command).status, ExecutionStatus.FAILED)

        def wrong_contents(source, destination):
            Path(destination).write_text("THE REPORT")

        with mock.patch.object(file_access, "copy_no_replace", wrong_contents):
            result = self.run_command("copy report.docx from Downloads to Documents")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("contents are identical", result.message)


class Proposes(BaseReasoner):
    def __init__(self, *intents):
        self.intents = intents

    def propose(self, request):
        return ReasoningProposal(status=ProposalStatus.PROPOSED, proposed_intents=list(self.intents))


class TestTheModelHasNoPart(FileTestCase):
    PROPOSALS = (
        ("CREATE_FOLDER", {"path": "Documents/x"}), ("MOVE_FILE", {"source": "Downloads/report.docx", "destination_folder": "Documents"}),
        ("COPY_FILE", {"source": "Downloads/report.docx", "destination_folder": "Documents"}),
        ("RENAME_FILE", {"source": "notes.txt", "new_name": "x.txt"}), ("rename_file", {"source": "notes.txt", "new_name": "x.txt"}),
    )
    COMMANDS = ("prepare my workspace", "tidy up my downloads please", "open the thing", "move the report somewhere better",
                "open notepad then tidy up my downloads")

    def test_file_goals_are_not_offered_to_the_model(self):
        registry = ActionRegistry()
        offered = json.dumps([registry.get_capability_descriptors(), registry.get_proposal_response_schema(5, 500)])
        for word in ("CREATE_FOLDER", "MOVE_FILE", "COPY_FILE", "RENAME_FILE", "destination_folder", "approved"):
            self.assertNotIn(word, offered)

    def test_proposed_file_changes_are_rejected(self):
        for goal, entities in self.PROPOSALS:
            for command in self.COMMANDS:
                with self.subTest(goal=goal, command=command):
                    reply = json.dumps({"status": "PROPOSED", "intents": [{"goal": goal, "entities": entities}]})
                    self.assert_refused(command, reasoner=GeminiReasoner(transport=MockTransport(default_response=reply)))
                    self.assert_refused(command, reasoner=Proposes(Intent(goal=goal, entities=entities, raw_command=command)))
        engine = self.engine()
        proposal = ReasoningProposal(status=ProposalStatus.PROPOSED, proposed_intents=[
            Intent(goal="OPEN_APP", entities={"target_app": "notepad"}), Intent(goal="MOVE_FILE", entities={})])
        ok, message = engine._reconcile_target_integrity("prepare my workspace", proposal)
        self.assertFalse(ok)
        self.assertIn("language model", message)

    def test_engine_commands_cannot_change_the_folder_list(self):
        store = self.base / "settings" / "list.json"
        approved = self.folders(store_path=str(store))
        engine = self.engine(approved=approved)
        before = approved.folders
        for command in (f"folders add {self.outside}", f"approve folder {self.outside}", "folders remove Documents",
                        f"open notepad then folders add {self.outside}"):
            engine.process_command(command)
        self.assertEqual(approved.folders, before)
        self.assertFalse(store.exists())


class TestEverydayPhrasings(FileTestCase):
    """M10.1's phrase_normalizer rewrites text before parsing. It must never make or alter a file change."""

    def test_file_steps_keep_the_text_as_typed(self):
        engine = self.engine()
        for command in COMMANDS:
            for text in (command, f"please {command}", f"{command} please", f"can you {command}"):
                with self.subTest(text):
                    self.assertEqual(engine._normalize_phrasing(text), text)
            with self.subTest(command, position="in a chain"):
                text = f"{command} and show me my Downloads folder and {command}"
                self.assertEqual(engine._normalize_phrasing(text),
                                 f"{command} then open Downloads folder then {command}")

    def test_no_rewrite_becomes_a_file_change(self):
        engine = self.engine()
        for text in ("I need notes.txt moved to Downloads", "put notes.txt on top", "put notes.txt in front",
                     "put notes.txt from Documents in front", "open rename notes.txt to b.txt",
                     "get me copy notes.txt to Downloads open", "I want to move notes.txt to Downloads",
                     "work setup: move notes.txt from Documents to Downloads"):
            with self.subTest(text):
                intent = engine.intent_parser.parse(engine._normalize_phrasing(text))
                self.assertNotIn(intent.goal, FILE_GOALS)
                self.assert_refused(text)

    def test_place_first_with_a_comma_creates_one_folder_there(self):
        for number, text in enumerate(("in Documents, create a folder named New{}", "In my Documents folder, make a New{} folder",
                                       'please inside Documents , add a new directory called "New{}"')):
            with self.subTest(text):
                result = self.run_command(text.format(number))
                self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
                self.assertTrue((self.docs / f"New{number}").is_dir())

    def test_no_other_comma_becomes_acceptable(self):
        for text in ("in Documents, create a folder named A, open notepad", "in Documents, open notepad",
                     "in Documents, Downloads, create a folder named A", "in Documents, , create a folder named A",
                     "in Documents, create a folder named A in Downloads", "in Documents, create a folder named A please",
                     "in Documents, create a folder named A and create a folder named B in Downloads",
                     "open notepad and in Documents, create a folder named A", "in Documents, delete a folder named Reports",
                     "in Documents, make a new folder", "don't in Documents, create a folder named A",
                     'in Documents, create a folder named "A, B"', "in ../Outside, create a folder named A",
                     "in Outside, create a folder named A", "in Documents, create a folder named ../A",
                     "in Documents, create a folder named Reports"):
            with self.subTest(text):
                self.assert_refused(text)

    def test_should_be_called_renames_in_place(self):
        result = self.run_command("notes.txt should be called notes-2026.txt")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertEqual((self.docs / "notes-2026.txt").read_text(), "notes")
        self.assertFalse((self.docs / "notes.txt").exists())

    def test_should_be_called_refuses_what_it_cannot_place(self):
        for text in ("notes.txt should be called notes.exe", "missing.txt should be called a.txt",
                     "notes.txt should not be called a.txt", "I think notes.txt should be called a.txt",
                     "notes.txt should be called a.txt?", "notes.txt should be called ../a.txt"):
            with self.subTest(text):
                self.assert_refused(text)

    def test_second_thing_without_a_verb_is_refused(self):
        """"copy X to Documents and Downloads" must not copy once and then open Downloads."""
        for text in ("copy report.docx from Downloads to Documents and Downloads",
                     "create a folder called A in Documents and Downloads",
                     "rename notes.txt in Documents to a.txt and Downloads",
                     "move report.docx from Downloads to Documents then Downloads"):
            with self.subTest(text):
                self.assert_refused(text, "not clear what to do with 'Downloads'")


class TestStepsThatDependOnEachOther(FileTestCase):
    """Each step is checked against the disk before the chain, so an earlier step must not change what a later one finds."""

    def test_refused_before_the_first_step_and_without_a_question(self):
        for chain, why in (
            ("move report.docx from Downloads to Documents then rename report.docx to final.docx", "step 1 moves"),
            ("copy report.docx from Downloads to Documents then copy report.docx from Downloads to Documents",
             "already uses"),
            ("rename notes.txt to report.docx then copy report.docx from Downloads to Documents", "already uses"),
            ("create a folder called A in Documents then create a folder called A in Documents", "already uses"),
            ("copy report.docx from Downloads to Documents then move report.docx to Documents/Reports", "could also mean"),
            ("rename the folder Reports in Documents to Old then copy report.docx from Downloads to Documents/Reports",
             "step 1 moves"),
        ):
            with self.subTest(chain):
                self.setUp()
                self.assert_refused(chain, "Nothing was run", why)

    def test_a_file_that_is_moved_away_is_not_opened_afterwards(self):
        move, opening = FileMoveAction(str(self.report), str(self.docs), self.folders()), FileOpenAction(str(self.report))
        self.assertEqual(move.validate()[0], True)
        opening.resolved_path = str(self.report)
        file_actions.check_steps_fit_together([(1, opening), (2, move)])
        with self.assertRaisesRegex(FileAccessError, "step 2 uses .* step 1 moves"):
            file_actions.check_steps_fit_together([(1, move), (2, opening)])

    def test_steps_that_do_not_clash_still_run(self):
        chain = ("copy report.docx from Downloads to Documents then rename notes.txt to old.txt "
                 "then create a folder called A in Documents")
        result = self.run_command(chain)
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertEqual(sorted(os.listdir(self.docs)), ["A", "Reports", "old.txt", "report.docx"])


class TestApprovedFolderList(FileTestCase):
    def setUp(self):
        super().setUp()
        self.store = self.base / "settings" / "approved_folders.json"

    def load(self):
        return ApprovedFolders.load(str(self.store), protected=[str(self.guarded), str(self.store.parent)])

    def test_saved_list_comes_back(self):
        approved = self.load()
        self.assertEqual((approved.folders, approved.is_set_up, approved.load_error), ((), False, None))
        approved.add(str(self.docs))
        approved.add(str(self.down))
        approved.remove(str(self.docs))
        again = self.load()
        self.assertEqual((again.folders, again.is_set_up, again.load_error), ((str(self.down),), True, None))
        self.assertEqual(sorted(os.listdir(self.store.parent)), [self.store.name, "settings.lock"])

    def test_two_windows_never_undo_each_others_changes(self):
        first, second = self.load(), self.load()
        first.add(str(self.docs))
        second.add(str(self.down))
        self.assertEqual(self.load().folders, (str(self.docs), str(self.down)))
        first.remove(str(self.docs))
        second.add(str(self.outside))
        self.assertEqual(self.load().folders, (str(self.down), str(self.outside)), "Documents must not come back")
        first.save()  # what a "no" to the question at the first start does
        self.assertEqual(self.load().folders, (str(self.down), str(self.outside)))

    def test_many_changes_at_once_are_all_kept(self):
        folders = [self.base / f"many{n}" for n in range(12)]
        for folder in folders:
            folder.mkdir()
        problems = []

        def add(folder):
            try:
                self.load().add(str(folder))
            except Exception as exc:
                problems.append(exc)
        threads = [threading.Thread(target=add, args=(folder,)) for folder in folders]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(problems, [])
        self.assertEqual(set(self.load().folders), {str(f) for f in folders})

    def test_changes_by_several_programs_at_once_are_all_kept(self):
        """The terminal and the window are separate programs, so the lock must work between programs too."""
        script = ("import sys\nfrom file_access import ApprovedFolders\nprint('ready', flush=True)\nsys.stdin.readline()\n"
                  "for folder in sys.argv[2:]:\n    ApprovedFolders.load(sys.argv[1], protected=[]).add(folder)\n")
        folders = [self.base / f"many{n}" for n in range(16)]
        for folder in folders:
            folder.mkdir()
        programs = [subprocess.Popen([sys.executable, "-c", script, str(self.store), *map(str, folders[n::4])],
                                     cwd=Path(file_access.__file__).parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True) for n in range(4)]
        for program in programs:
            self.addCleanup(program.kill)
        for program in programs:
            self.assertEqual(program.stdout.readline().strip(), "ready")
        for program in programs:
            program.stdin.write("go\n")
            program.stdin.flush()
        for program in programs:
            _out, problem = program.communicate(timeout=60)
            self.assertEqual((program.returncode, problem), (0, ""))
        self.assertEqual(set(self.load().folders), {str(f) for f in folders})

    def test_a_folder_removed_in_another_window_stops_an_open_plan(self):
        mine = self.load()
        mine.add(str(self.docs))
        mine.add(str(self.down))
        command = "copy report.docx from Downloads to Documents"
        self.user.while_reading = lambda: self.load().remove(str(self.docs))
        result = self.run_command(command, approved=mine)
        self.assertIn("no longer an approved folder", result.message)
        self.assertEqual((result.status, len(self.user.shown)), (ExecutionStatus.FAILED, 1))
        self.user = User(while_reading=lambda: self.store.write_text("{"))
        mine = self.load()
        mine.add(str(self.docs))
        self.assertIn("could not be used", self.run_command(command, approved=mine).message)
        self.assertEqual(sorted(os.listdir(self.docs)), ["Reports", "notes.txt"])

    def test_folders_that_cannot_be_approved(self):
        (self.guarded / "inside").mkdir()
        self.store.parent.mkdir()
        approved = self.load()
        for path in (self.guarded, self.guarded / "inside", self.base, self.store.parent, self.report, self.base / "missing",
                     Path(self.base.anchor), "Documents", "\\\\server\\share", "", f"{self.docs}/../Outside"):
            with self.subTest(str(path)), self.assertRaises(FileAccessError):
                approved.add(str(path))
        self.assertEqual(approved.folders, ())
        self.assertFalse(self.store.exists())

    def test_link_is_approved_only_as_the_real_folder(self):
        link_folder(self.base / "link", self.outside)
        self.assertEqual(self.load().add(str(self.base / "link")), str(self.outside))
        link_folder(self.base / "sly", self.guarded)
        with self.assertRaises(FileAccessError):
            self.load().add(str(self.base / "sly"))

    def test_real_protected_places(self):
        approved = ApprovedFolders()
        places = [Path(file_access.__file__).parent, Path(file_access.__file__).parent / "docs", Path(self.base.anchor)]
        places += [Path(os.environ["SystemRoot"]), Path(os.environ["APPDATA"]), Path(os.environ["ProgramFiles"]),
                   Path.home()] if os.name == "nt" else [Path("/etc"), Path("/usr/bin")]
        for place in places:
            with self.subTest(str(place)), self.assertRaises(FileAccessError):
                approved.check_new(str(place))

    def test_folder_with_the_python_that_runs_arc_is_protected(self):
        python = self.outside / "Python312"
        (python / "Lib").mkdir(parents=True)
        for name in ("prefix", "base_prefix", "exec_prefix"):
            with mock.patch.object(file_access.sys, name, str(python)):
                approved = ApprovedFolders()
                for place in (python, python / "Lib", self.outside):
                    with self.subTest(name=name, place=place.name), self.assertRaises(FileAccessError) as refused:
                        approved.check_new(str(place))
                    self.assertIn("protected folder", str(refused.exception))

    def test_damaged_file_means_no_folder(self):
        self.store.parent.mkdir()
        for text in ("", "{", "[]", "null", '{"approved_folders": "C:\\\\"}', '{"approved_folders": [1]}', "[" * 100_000,
                     '{"other": []}', "\ufeff{}"):
            with self.subTest(text[:40]):
                self.store.write_text(text, encoding="utf-8")
                approved = self.load()
                self.assertEqual(approved.folders, ())
                self.assertIn("No folder is approved", approved.load_error)

    def test_hand_edited_entries_get_the_same_checks(self):
        link_folder(self.base / "link", self.outside)
        self.store.parent.mkdir()
        entries = [str(self.guarded), str(self.base / "link"), str(self.base / "gone"), "..", str(self.docs)]
        self.store.write_text(json.dumps({"approved_folders": entries}))
        approved = self.load()
        self.assertEqual(approved.folders, (str(self.docs),))
        self.assertIn("gone", approved.load_error)
        approved.add(str(self.down))
        saved = json.loads(self.store.read_text())["approved_folders"]
        self.assertIn(str(self.base / "gone"), saved, "a drive that is unplugged today is not forgotten")
        approved.remove(str(self.base / "gone"))
        self.assertNotIn(str(self.base / "gone"), json.loads(self.store.read_text())["approved_folders"])

    def test_list_that_cannot_be_saved_is_not_used(self):
        approved = self.load()
        with mock.patch("file_access.os.replace", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(FileAccessError):
                approved.add(str(self.docs))
        self.assertEqual(approved.folders, ())

    def test_terminal_command_asks_before_adding(self):
        approved = self.load()
        for answer, folders in ((NO, ()), (NOBODY, ()), (True, ()), (YES, (str(self.docs),))):
            with self.subTest(answer=answer):
                user = User(answer)
                arc.handle_folders_command(f'folders add "{self.docs}"', approved, user)
                self.assertIn(str(self.docs), user.shown[0])
                self.assertEqual(approved.folders, folders)
        self.assertIn("Documents", arc.handle_folders_command("folders", approved, User(NO)))
        self.assertIn("Not changed", arc.handle_folders_command(f"folders add {self.guarded}", approved, User(YES)))
        self.assertIn("Removed", arc.handle_folders_command(f"Folders Remove {self.docs}", approved, User(NO)))
        self.assertEqual(approved.folders, ())
        self.assertIsNone(arc.handle_folders_command("open folders", approved, User(YES)))

    def test_link_swapped_in_while_the_user_reads(self):
        approved = self.load()

        def swap():
            self.docs.rename(self.base / "aside")
            link_folder(self.docs, self.outside)

        self.assertIn("Not added", arc.handle_folders_command(f"folders add {self.docs}", approved, User(YES, swap)))
        self.assertEqual(approved.folders, ())

    def test_first_start_asks_once(self):
        suggestions = [str(self.docs), str(self.base / "Desktop"), str(self.guarded)]
        nobody = self.load()
        arc.offer_default_folders(nobody, User(NOBODY), suggestions)
        self.assertFalse(nobody.is_set_up, "nobody was asked")
        for answer, folders in ((NO, ()), (YES, (str(self.docs),))):
            with self.subTest(answer=answer):
                if self.store.exists():
                    self.store.unlink()
                approved, user = self.load(), User(answer)
                arc.offer_default_folders(approved, user, suggestions)
                arc.offer_default_folders(self.load(), user, suggestions)
                self.assertEqual((len(user.shown), self.load().folders), (1, folders))
                self.assertNotIn(str(self.guarded), user.shown[0])

    def test_suggestions_are_full_paths(self):
        found = file_access.default_folder_suggestions()
        self.assertEqual(len(found), 3)
        self.assertTrue(all(os.path.isabs(p) for p in found), found)


class TestGrammar(unittest.TestCase):
    def parsed(self, command):
        intent = IntentParser().parse(command)
        return intent.goal, intent.entities

    def test_phrasings(self):
        folder = lambda path: ("CREATE_FOLDER", {"path": path})
        move = lambda a, b: ("MOVE_FILE", {"source": a, "destination_folder": b})
        rename = lambda a, b: ("RENAME_FILE", {"source": a, "new_name": b})
        for command, expected in {
            "Create a folder called Reports in Documents": folder("Documents/Reports"),
            "make a new Reports folder inside my Documents": folder("Documents/Reports"),
            "make a new folder in Documents called Reports": folder("Documents/Reports"),
            'add a folder in my Documents named "a in b"': folder("Documents/a in b"),
            "new folder Reports in Documents": folder("Documents/Reports"),
            "create folder Documents/New Things": folder("Documents/New Things"),
            'please make a directory named "a in b" on my Desktop': folder("Desktop/a in b"),
            "Move report.docx from Downloads to Documents/Reports": move("Downloads/report.docx", "Documents/Reports"),
            "put report.docx from my Downloads into Documents": move("Downloads/report.docx", "Documents"),
            "move Downloads/report.docx to the Reports folder in Documents": move("Downloads/report.docx", "Documents/Reports"),
            'move "letter from mom.docx" from Downloads to Documents': move("Downloads/letter from mom.docx", "Documents"),
            "move the file My CV.pdf to Documents.": move("My CV.pdf", "Documents"),
            "copy a.txt to Downloads": ("COPY_FILE", {"source": "a.txt", "destination_folder": "Downloads"}),
            "Rename notes.txt to notes-2026.txt": ("RENAME_FILE", {"source": "notes.txt", "new_name": "notes-2026.txt"}),
            "change the name of notes.txt in Documents to B.txt": ("RENAME_FILE", {"source": "Documents/notes.txt", "new_name": "B.txt"}),
            "rename new file.txt to x.txt": ("RENAME_FILE", {"source": "new file.txt", "new_name": "x.txt"}),
            "in Documents create a folder named Bills": folder("Documents/Bills"),
            "under my Documents folder make a new Bills folder": folder("Documents/Bills"),
            'within Documents/Reports add a directory called "a in b"': folder("Documents/Reports/a in b"),
            "report.docx in Downloads should be called final.docx": rename("Downloads/report.docx", "final.docx"),
            "the file notes.txt needs to be renamed to old notes.txt": rename("notes.txt", "old notes.txt"),
            'the Reports folder in Documents must be named "Old Reports"': rename("Documents/Reports", "Old Reports"),
        }.items():
            with self.subTest(command):
                self.assertEqual(self.parsed(command), expected)

    def test_a_name_starting_with_my_is_not_shortened(self):
        """ "my notes.txt" is a file name; reading it as notes.txt would pick another file."""
        self.assertEqual(self.parsed("move my notes.txt to Documents")[1]["source"], "my notes.txt")

    def test_other_commands_keep_their_meaning(self):
        for command, goal in {
            "move notepad to 100 200": "MOVE_WINDOW", "move notes.txt to 10 20": "MOVE_WINDOW", "move notepad to the left": "UNKNOWN",
            "Move the window to the left": "UNKNOWN", "move it to Documents": "UNKNOWN", "copy": "COPY", "copy this": "COPY",
            "create new file": "CREATE_NEW_FILE", "don't move report.docx to Documents": "NEGATED",
            "move a.txt; b.txt to Documents": "UNKNOWN",
        }.items():
            with self.subTest(command):
                self.assertEqual(self.parsed(command)[0], goal)

    def test_place_first_and_should_be_called_leave_unclear_text_alone(self):
        for command in ("create a folder in Documents called A in Downloads", "make a folder in Documents called A please",
                        "new folder", "notepad should be called editor", "what should notes.txt be called",
                        "notes.txt should be called b.txt?", "notes.txt should be called b.txt instead",
                        "the Reports folder should be called Archive tomorrow", "in Documents make a new folder",
                        "in Documents make another folder", "in Documents create a folder called A in Downloads",
                        "in Documents create a folder called A please"):
            with self.subTest(command):
                self.assertIsNone(parse_file_command(command))


if __name__ == "__main__":
    unittest.main()
