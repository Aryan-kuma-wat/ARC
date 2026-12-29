"""
One command for a whole work setup (M46): a folder in VS Code, and two windows side by side once their apps are open.
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

for folder in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import actions
from app_closer import AppCloser
from app_resolver import AppResolver
from executor import Executor
from intent_parser import IntentParser
from models import ExecutionResult, ExecutionStatus
from permission import ApprovalDecision, describe_action
from test_offered_replies import SECOND, OLD, SessionCase


class TestFolderInVsCode(SessionCase):
    def setUp(self):
        super().setUp()
        self.folder = os.path.join(self.world.engine.approved_folders.folders[0], "My Work and Play")
        os.mkdir(self.folder)

    def action(self, app="vs code", folder=None):
        engine = self.world.engine
        return actions.AppLaunchAction(app, engine.app_resolver, engine.executor, folder=folder or self.folder,
                                       file_resolver=engine.file_resolver)

    def test_the_plan_shows_the_folder_and_always_asks(self):
        self.user.decide = lambda request: self.asked.append(request) or ApprovalDecision.DENIED
        for command in (f'open "{self.folder}" in vs code', f'open the folder "{self.folder}" in Visual Studio Code.'):
            with self.subTest(command):
                _reply, _windows, asked = self.say(command)
                self.assertFalse(asked[0].exact_open)
                self.assertEqual(asked[0].steps[0].title, "Open folder in an app")
                self.assertEqual(dict(asked[0].steps[0].details)["Folder"], self.folder)
        self.assertEqual(self.world.dispatched, [])

    def test_a_windows_path_with_a_space_is_read_as_typed(self):
        for command in ('open "C:\\Some Folder\\ARC" in vs code', "open C:\\Some Folder\\ARC in vscode"):
            self.assertEqual(IntentParser().parse(command).entities["folder"], "C:\\Some Folder\\ARC")

    def test_only_a_folder_and_only_vs_code(self):
        path = os.path.join(self.folder, "run.txt")
        with open(path, "w", encoding="utf-8"):
            pass
        for command in (f'open "{path}" in vs code', 'open "--install-extension" in vs code', "open nosuch in vs code",
                        f'open "{self.folder}" in notepad', 'open "\\\\server\\share" in vs code'):
            with self.subTest(command):
                self.assertEqual(self.say(command)[2], [])
        self.assertEqual(self.world.dispatched, [])
        self.assertFalse(self.action(app="notepad").validate()[0])

    def test_the_folder_cannot_change_after_the_plan(self):
        other = os.path.dirname(self.folder)
        for change in (lambda a: a.parameters.update(folder=other), lambda a: setattr(a, "resolved_folder", other),
                       lambda a: setattr(a, "_constructed_folder", other), lambda a: setattr(a, "_constructed_resolved_folder", other),
                       lambda a: os.rename(self.folder, self.folder + "2")):
            action = self.action()
            self.assertEqual(action.validate()[0], True)
            self.assertEqual(dict(describe_action(action).details)["Folder"], self.folder)
            change(action)
            with mock.patch.object(action.executor, "execute_app") as started:
                self.assertFalse(action.execute()[0])
            started.assert_not_called()

    def test_the_executor_checks_again(self):
        programs = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, programs, True)
        code, other = (os.path.join(programs, name) for name in ("Code.exe", "notepad.exe"))
        for program in (code, other):
            with open(program, "w", encoding="utf-8"):
                pass
        link = self.folder + " link"
        cases = [(other, self.folder), (code, "--flag"), (code, ""), (code, self.folder + "3"), (code, code),
                 (code, os.path.join(self.folder, "..", "My Work and Play")), (code, "/" + self.folder),
                 (code, "\\\\server\\share")]
        try:
            os.symlink(self.folder, link, target_is_directory=True)
            cases.append((code, link))
        except OSError:  # Windows without the right to make links
            pass
        real = Executor(trusted_roots=[programs])
        with mock.patch("executor.subprocess.Popen") as started:
            for program, folder in cases:
                with self.subTest(program=program, folder=folder):
                    self.assertFalse(real.execute_app(program, folder=folder)[0])
            started.assert_not_called()
            self.assertEqual(real.execute_app(code, folder=self.folder)[0], True)
        self.assertEqual(started.call_args.args[0], [code, self.folder])

    def test_a_model_cannot_add_a_folder(self):
        rules = self.world.engine.action_registry.get_planner_entity_rules()
        self.assertNotIn("folder", str(rules["OPEN_APP"]))


class TestVsCodeWithItsScriptsOnPath(unittest.TestCase):
    """VS Code's installer offers to add its bin folder to PATH. "where code" then lists two scripts, never Code.exe."""

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.exe = self.write("Microsoft VS Code", "Code.exe")
        self.scripts = [self.write("Microsoft VS Code", "bin", name) for name in ("code", "code.cmd")]

    def write(self, *parts):
        path = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8"):
            pass
        return path

    def resolver(self, **sources):
        return AppResolver(**{"trusted_roots": [self.root], "uwp_index": {}, "start_menu_roots": [], "install_roots": [],
                              "path_dirs": [], "enable_execution_alias": True, **sources})

    def where(self, *paths):
        answer = mock.Mock(returncode=0, stdout="".join(path + "\n" for path in paths))
        return mock.patch("app_resolver.subprocess.run", return_value=answer)

    def test_the_program_is_found_and_not_its_scripts(self):
        shortcut = self.write("Start Menu", "Visual Studio Code.lnk")
        with self.where(*self.scripts):
            for name in ("vs code", "vscode", "code", "visual studio code"):
                with self.subTest(name):
                    self.assertEqual(self.resolver(start_menu_roots=[os.path.dirname(shortcut)]).resolve(name), shortcut)
                    self.assertEqual(self.resolver(install_roots=[self.root]).resolve(name), self.exe)
                    self.assertIsNone(self.resolver().resolve(name))

    def test_the_install_folder_is_used_only_if_nothing_else_was_meant(self):
        with self.where(*self.scripts):
            other = self.write("Vendor", "code.exe")
            self.assertIsNone(self.resolver(install_roots=[os.path.dirname(other)]).resolve("vs code"), "another program")
            shortcuts = [self.write("Menu", f"Visual Studio Code {name}.lnk") for name in ("One", "Two")]
            found = self.resolver(start_menu_roots=[os.path.dirname(shortcuts[0])],
                                  install_roots=[os.path.dirname(self.exe)]).resolve("vs code")
            self.assertIsNone(found, "two shortcuts are ambiguous")

    def test_two_installs_are_never_guessed_between(self):
        self.write("Other", "Code.exe")
        with self.where(*self.scripts):
            self.assertIsNone(self.resolver(install_roots=[self.root]).resolve("vs code"))

    def test_a_program_after_the_scripts_is_still_found(self):
        with self.where(*self.scripts, self.exe):
            self.assertEqual(self.resolver().resolve("vs code"), self.exe)

    def test_a_script_is_no_app_for_any_name(self):
        scripts = [self.write("nodejs", name) for name in ("claude", "claude.cmd", "claude.ps1", "sometool.bat")]
        with self.where(*scripts):
            for name in ("claude", "sometool"):
                self.assertIsNone(self.resolver().resolve(name))

    @unittest.skipUnless(os.name == "nt", "needs where.exe")
    def test_with_the_real_where(self):
        with mock.patch.dict(os.environ, PATH=os.path.dirname(self.scripts[0]) + os.pathsep + os.environ["PATH"]):
            self.assertEqual(self.resolver(install_roots=[self.root]).resolve("vs code"), self.exe)


class TestThenSideBySide(SessionCase):
    COMMAND = "open github.com then open calculator then put notepad and chrome side by side"

    def setUp(self):
        super().setUp()
        self.world.engine._APPS_INTERVAL = 5
        self.desktop.get_work_area = lambda hwnd=None: (0, 0, 1536, 816)
        self.outcomes = {}  # app name -> status; the fake launch can't be confirmed, so the rest count as SUCCESS
        self.world._simulated_outcome = self.outcome

    def outcome(self, planned):
        status = self.outcomes.get(planned[-1].parameters.get("app_name"), ExecutionStatus.SUCCESS)
        trace = self.world.engine.execution_engine.trace_logger.get_last_trace()
        if trace is not None:
            trace.status = status
        return ExecutionResult(status=status, message="simulated", action_results=[
            {"action": planned[-1].name, "success": status is not ExecutionStatus.FAILED, "message": "", "data": {}}])

    def show_both(self):
        self.show("notepad", OLD, title="a - Notepad")
        self.show("chrome", SECOND, title="New Tab - Google Chrome")

    def test_the_windows_are_placed_with_a_question_of_their_own(self):
        self.show_both()
        reply, done, asked = self.say(self.COMMAND)
        self.assertEqual([len(request.steps) for request in asked], [2, 6], reply)
        self.assertEqual([call[0] for call in done], ["move", "resize"] * 2)

    def test_no_to_the_first_question_ends_it(self):
        self.show_both()
        self.user.decide = lambda request: self.asked.append(request) or ApprovalDecision.DENIED
        reply, done, asked = self.say(self.COMMAND)
        self.assertEqual((len(asked), done), (1, []), reply)

    def test_a_missing_window_or_a_failed_step_places_nothing(self):
        reply, done, asked = self.say(self.COMMAND)
        self.assertEqual((len(asked), done), (1, []))
        self.assertIn("ARC sees no window of notepad", reply)
        self.show_both()
        for status in (ExecutionStatus.FAILED, ExecutionStatus.NOT_VERIFIED):
            self.outcomes = {"calculator": status}
            reply, done, asked = self.say(self.COMMAND)
            self.assertEqual((len(asked), done), (1, []), reply)
            self.assertIn("did not all work", reply)

    def test_a_step_that_was_held_places_nothing(self):
        self.show_both()
        self.outcomes = {"notepad": ExecutionStatus.PARTIAL}
        for first in ("open notepad then close it then open calculator", "open calculator then open notepad then maximize it"):
            for can_continue in (True, False):
                with self.subTest(first, can_continue=can_continue):
                    self.asked.clear()
                    self.desktop.calls.clear()
                    reply, _traces = self.session.run(first + " then put notepad and chrome side by side", can_continue)
                    self.assertEqual((len(self.asked), self.desktop.calls), (1, []), reply)
                    self.assertIn("did not all work", reply)
        reply, done, asked = self.say("open calculator then open notepad then put notepad and chrome side by side")
        self.assertEqual((len(asked), len(done)), (2, 4), "partly is enough if every step ran: " + reply)

    def test_a_chain_without_its_trace_places_nothing(self):
        self.show_both()
        with mock.patch.object(self.world.engine.execution_engine.trace_logger, "record_chain", side_effect=RuntimeError):
            _reply, done, asked = self.say(self.COMMAND)
        self.assertEqual((len(asked), done), (1, []))

    def test_nothing_opens_while_window_controls_are_off(self):
        self.session.window_setting.on = False
        self.assert_nothing(self.COMMAND, "windows on")

    def test_a_routine_can_be_started_by_name(self):
        self.show_both()
        self.session.history = mock.Mock(on=False, routines=lambda: {"morning work": self.COMMAND}, runs_of=lambda _command: [])
        for line in ("run my morning work", "start my morning work"):
            reply, _windows, asked = self.say(line)
            self.assertEqual(len(asked), 2, f"{line}: {reply}")


class TestWindowsWithoutATitle(SessionCase):
    def test_a_browser_bubble_is_not_a_second_window(self):
        self.show("chrome", OLD, title="YouTube - Google Chrome")
        self.show("chrome", SECOND, title="")
        _reply, done, asked = self.say("maximize chrome")
        self.assertEqual(done, [("maximize", OLD)])
        self.assertEqual(dict(asked[0].steps[0].details)["Not included"], "1 without a title")

    def test_a_close_still_asks_which(self):
        self.show("chrome", OLD, title="YouTube - Google Chrome")
        self.show("chrome", SECOND, title="")
        self.assert_nothing("close the chrome window", "Ambiguous target: 2 windows")

    def test_two_with_a_title_are_still_a_question_and_two_without_too(self):
        for titles in (("a - Google Chrome", "b - Google Chrome"), ("", " ")):
            with self.subTest(titles):
                self.show("chrome", OLD, title=titles[0])
                self.show("chrome", SECOND, title=titles[1])
                self.assert_nothing("maximize chrome", "2 windows fit")


class TestClaudeApp(unittest.TestCase):
    def test_only_the_known_packages_are_claude(self):
        self.assertEqual(AppCloser.DEFAULT_PROCESS_NAME_MAP["claude"], "claude.exe")
        for app_id, allowed in (("Claude_pzs8sxrjxfjjc!Claude", True), ("com.squirrel.AnthropicClaude.claude", True),
                                ("Claude_evil!Claude", False),
                                ("com.squirrel.AnthropicClaude.claudeEvil", False), ("com.squirrel.AnthropicClaude.claude.evil", False), ("notepad", False)):
            error = actions._known_app_target_binding_error("claude", f"uwp:{app_id}")
            self.assertEqual(error is None, allowed, app_id)


if __name__ == "__main__":
    unittest.main()
