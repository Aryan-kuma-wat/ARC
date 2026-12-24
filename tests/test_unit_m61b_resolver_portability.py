"""
Unit tests for ARC M6.1B: Resolver Portability & Execution Safety.

All tests are offline/mocked and make zero live desktop or registry mutations.
"""

import ast
import inspect
import os
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import AppLaunchAction, FileOpenAction, WebOpenAction
from app_resolver import AppResolver
from arc_engine import ArcEngine
from executor import Executor, outside_terminal, windows_program
from file_resolver import FileResolver
from models import Intent
from planner import Planner
import web_resolver as web_resolver_mod
from web_resolver import WebResolver


class TestExecutorSubprocessSafety(unittest.TestCase):
    """M6.1B Phase 2: Executor uses shell=False and argv lists safely."""

    def test_executor_module_never_uses_shell_true(self):
        source = inspect.getsource(Executor)
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                self.assertIsInstance(node.value, ast.Constant)
                self.assertIs(node.value.value, False)

    @patch("executor.subprocess.Popen")
    def test_execute_app_exe_path_with_spaces_uses_shell_false_list(self, mock_popen):
        with tempfile.TemporaryDirectory() as tmpdir:
            app_dir = os.path.realpath(os.path.join(tmpdir, "My Custom App"))
            os.makedirs(app_dir, exist_ok=True)
            exe_path = os.path.join(app_dir, "app launcher.exe")
            with open(exe_path, "wb") as f:
                f.write(b"MZ")
            executor = Executor(trusted_roots=(app_dir,))
            ok, msg = executor.execute_app(exe_path)

            self.assertTrue(ok, msg)
            mock_popen.assert_called_once_with([exe_path], shell=False, **outside_terminal(""))

    @patch("executor.subprocess.Popen")
    def test_execute_app_unicode_exe_path_uses_shell_false_list(self, mock_popen):
        with tempfile.TemporaryDirectory() as tmpdir:
            unicode_dir = os.path.realpath(os.path.join(tmpdir, "Jöhn Dœ", "App"))
            os.makedirs(unicode_dir, exist_ok=True)
            exe_path = os.path.join(unicode_dir, "tést_app_αβ.exe")
            with open(exe_path, "wb") as f:
                f.write(b"MZ")
            executor = Executor(trusted_roots=(unicode_dir,))
            ok, msg = executor.execute_app(exe_path)

            self.assertTrue(ok, msg)
            mock_popen.assert_called_once_with([exe_path], shell=False, **outside_terminal(""))

    @patch("executor.subprocess.Popen")
    def test_execute_app_uwp_uses_explorer_argv_shell_false(self, mock_popen):
        executor = Executor()
        ok, msg = executor.execute_app("uwp:Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")

        self.assertTrue(ok, msg)
        mock_popen.assert_called_once_with(
            [windows_program("explorer.exe"), r"shell:AppsFolder\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"],
            shell=False, **outside_terminal(""),
        )

    @patch("executor.subprocess.Popen")
    @patch("executor.shutil.which", return_value=r"C:\Windows\System32\notepad.exe")
    def test_execute_app_bare_command_resolves_without_shell(self, mock_which, mock_popen):
        executor = Executor()
        ok, msg = executor.execute_app("notepad")

        self.assertTrue(ok, msg)
        mock_which.assert_called_once_with("notepad")
        mock_popen.assert_called_once_with([r"C:\Windows\System32\notepad.exe"], shell=False, **outside_terminal(""))

    def test_execute_app_missing_executable_fails_cleanly_without_mock(self):
        executor = Executor()
        missing_path = os.path.join(tempfile.gettempdir(), "arc_nonexistent_binary_9f3c.exe")
        if os.path.exists(missing_path):
            self.skipTest("Unexpectedly found sentinel missing binary")

        ok, msg = executor.execute_app(missing_path)
        self.assertFalse(ok)
        self.assertIn("Failed to launch application", msg)

    @patch("executor.subprocess.Popen", side_effect=OSError("Access denied"))
    def test_execute_app_launch_failure_propagates_error_honestly(self, mock_popen):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            tool_path = os.path.join(real_tmp, "tool.exe")
            with open(tool_path, "wb") as f:
                f.write(b"MZ")
            executor = Executor(trusted_roots=(real_tmp,))
            ok, msg = executor.execute_app(tool_path)

            self.assertFalse(ok)
            self.assertIn("Access denied", msg)
            mock_popen.assert_called_once_with([tool_path], shell=False, **outside_terminal(""))

    @patch("executor.subprocess.Popen")
    def test_execute_app_rejects_batch_scripts_without_shell_fallback(self, mock_popen):
        executor = Executor()
        for script_path in (r"C:\tools\run.cmd", r"C:\tools\run.bat"):
            ok, msg = executor.execute_app(script_path)
            self.assertFalse(ok)
            self.assertIn("without a shell", msg)
        mock_popen.assert_not_called()

    @patch("executor.subprocess.Popen", side_effect=FileNotFoundError("Not found"))
    def test_execute_app_shell_metacharacter_input_passed_as_literal_not_shell(self, mock_popen):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            trusted_cmd = os.path.join(real_tmp, "notepad & calc.exe")
            with open(trusted_cmd, "wb") as f:
                f.write(b"MZ")
            executor = Executor(trusted_roots=(real_tmp,))
            # Bare unfound metacharacter string fails closed without falling back to Popen([bare_name])
            bare_cmd = "notepad.exe & calc.exe"
            with patch("executor.shutil.which", return_value=None):
                ok_bare, _ = executor.execute_app(bare_cmd)
            self.assertFalse(ok_bare)
            mock_popen.assert_not_called()

            # Trusted resolved/qualified path with metacharacters is passed as literal argv with shell=False
            ok, _ = executor.execute_app(trusted_cmd)
            self.assertFalse(ok)
            mock_popen.assert_called_once_with([trusted_cmd], shell=False, **outside_terminal(""))

    def test_started_programs_stay_out_of_arcs_terminal(self):
        """A program must not print into the terminal where ARC shows plans, or read the answer typed there."""
        own_window = {"creationflags": getattr(subprocess, "CREATE_NEW_CONSOLE", 0)}
        # The new console too: an unreadable header may belong to a console program.
        silent = dict(own_window, **dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL))

        if os.name == "nt":
            self.assertNotEqual(own_window["creationflags"], 0)

        def program(subsystem):
            return b"MZ".ljust(0x3C, b"\0") + (0x80).to_bytes(4, "little") + bytes(0x40) + b"PE\0\0" + bytes(88) + \
                bytes([subsystem, 0]) + bytes(64)

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.exe")
            for content, expected in ((program(3), own_window), (program(2), silent), (b"MZ", silent), (b"", silent),
                                      (b"\xff" * 200, silent)):
                with self.subTest(content=content[-70:-60]):
                    with open(path, "wb") as fh:
                        fh.write(content)
                    self.assertEqual(outside_terminal(path), expected)
            self.assertEqual(outside_terminal(os.path.join(tmp, "missing.exe")), silent)
        if os.name == "nt":
            system = os.path.join(os.environ["SystemRoot"], "System32")
            self.assertEqual(outside_terminal(os.path.join(system, "cmd.exe")), own_window)
            self.assertEqual(outside_terminal(os.path.join(system, "notepad.exe")), silent)


class TestFileResolverPortabilityAndAmbiguity(unittest.TestCase):
    """M6.1B Phase 3: Portable user-home roots and fail-closed file ambiguity."""

    def test_file_resolver_has_no_machine_specific_ashu_path(self):
        source = inspect.getsource(FileResolver)
        self.assertNotIn("ASHU", source.upper())
        resolver = FileResolver()
        for root in resolver.search_roots:
            self.assertNotIn("ASHU", root.upper())
            self.assertFalse(FileResolver._is_filesystem_root(root))

    def test_file_resolver_discovers_files_inside_user_home(self):
        with tempfile.TemporaryDirectory() as tmp_home:
            docs_dir = os.path.join(tmp_home, "Documents")
            proj_dir = os.path.join(tmp_home, "Projects", "notes")
            os.makedirs(docs_dir, exist_ok=True)
            os.makedirs(proj_dir, exist_ok=True)

            target_in_home = os.path.join(proj_dir, "architecture_plan.txt")
            with open(target_in_home, "w", encoding="utf-8") as fh:
                fh.write("notes")

            resolver = FileResolver(user_home=tmp_home)
            matches = resolver.search_by_name("architecture_plan.txt")

            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0][0], target_in_home)
            self.assertTrue(matches[0][1])

    def test_documents_kept_in_onedrive(self):
        """Windows decides where Documents is. A leftover folder of that name in the home folder is not it."""
        with tempfile.TemporaryDirectory() as tmp_home:
            real, old = os.path.join(tmp_home, "OneDrive", "Documents"), os.path.join(tmp_home, "Documents")
            for folder in (real, old):
                os.makedirs(folder)
                with open(os.path.join(folder, "resume.pdf"), "w", encoding="utf-8") as fh:
                    fh.write("x")
            wanted = os.path.join(real, "resume.pdf")
            with patch("file_resolver.user_folders", return_value={"Documents": real}), \
                    patch("file_resolver.Path.home", return_value=tmp_home):
                resolver = FileResolver()
            self.assertEqual(resolver.resolve("documents"), real)
            for ref in ("Documents/resume.pdf", "~/Documents/resume.pdf", "documents\\resume.pdf"):
                with self.subTest(ref=ref):
                    self.assertEqual(resolver.resolve(ref), wanted)
            for ref in ("Documents/missing.pdf", "Documents//etc/passwd", "Documents/C:\\Windows\\win.ini"):
                with self.subTest(ref=ref):
                    self.assertIsNone(resolver.resolve(ref))

    def test_file_resolver_skips_filesystem_root_injection(self):
        drive_root = os.path.abspath(os.sep)
        with tempfile.TemporaryDirectory() as tmp_home:
            resolver = FileResolver(user_home=tmp_home, search_roots=[drive_root, tmp_home])
            for root in resolver.search_roots:
                self.assertFalse(FileResolver._is_filesystem_root(root))

    def test_multiple_matching_files_fail_closed_in_action_registry_and_planner(self):
        with tempfile.TemporaryDirectory() as tmp_home:
            desk = os.path.join(tmp_home, "Desktop")
            docs = os.path.join(tmp_home, "Documents")
            os.makedirs(desk, exist_ok=True)
            os.makedirs(docs, exist_ok=True)

            f1 = os.path.join(desk, "quarterly_report.txt")
            f2 = os.path.join(docs, "quarterly_report.txt")
            for fp in (f1, f2):
                with open(fp, "w", encoding="utf-8") as fh:
                    fh.write("data")

            resolver = FileResolver(user_home=tmp_home)
            mock_exec = MagicMock(spec=Executor)

            # 1. FileResolver reports all matches
            results = resolver.search_by_name("quarterly_report.txt")
            self.assertEqual(len(results), 2)

            # 2. Direct FileOpenAction.validate() fails closed on ambiguity
            action = FileOpenAction(path_ref="quarterly_report.txt", file_resolver=resolver, executor=mock_exec)
            valid, msg = action.validate()
            self.assertFalse(valid)
            self.assertIn("Ambiguous file reference", msg)
            self.assertIsNone(action.resolved_path)

            # 3. Direct FileOpenAction.execute() never launches executor
            ok, exec_msg, _ = action.execute()
            self.assertFalse(ok)
            self.assertIn("Ambiguous file reference", exec_msg)
            mock_exec.execute_file.assert_not_called()

            # 4. ActionRegistry / Planner for OPEN_TARGET also fails closed instead of taking results[0]
            registry = ActionRegistry()
            herm_app_res = AppResolver(
                trusted_roots=(tmp_home,),
                app_index={},
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            planner = Planner(app_resolver=herm_app_res, file_resolver=resolver, action_registry=registry)
            plan = planner.create_plan(Intent(goal="OPEN_TARGET", entities={"target": "quarterly_report.txt"}))
            self.assertFalse(plan.is_valid)
            self.assertIn("Ambiguous file reference", plan.validation_error)

    def test_unique_match_and_extension_safety_preserved(self):
        with tempfile.TemporaryDirectory() as tmp_home:
            docs = os.path.join(tmp_home, "Documents")
            os.makedirs(docs, exist_ok=True)
            allowed = os.path.join(docs, "unique_notes.txt")
            blocked = os.path.join(docs, "dangerous_payload.ps1")
            with open(allowed, "w", encoding="utf-8") as fh:
                fh.write("ok")
            with open(blocked, "w", encoding="utf-8") as fh:
                fh.write("echo hi")

            resolver = FileResolver(user_home=tmp_home)
            mock_exec = MagicMock(spec=Executor)

            act_ok = FileOpenAction(path_ref="unique_notes.txt", file_resolver=resolver, executor=mock_exec)
            valid_ok, _ = act_ok.validate()
            self.assertTrue(valid_ok)
            # M7.2: resolved_path is the canonical real path (links resolved; on Windows 8.3 short names such
            # as RUNNER~1 in %TEMP% expanded), which is exactly what the executor re-checks and opens.
            self.assertEqual(act_ok.resolved_path, os.path.realpath(allowed))

            act_blocked = FileOpenAction(path_ref="dangerous_payload.ps1", file_resolver=resolver, executor=mock_exec)
            valid_blk, msg_blk = act_blocked.validate()
            self.assertFalse(valid_blk)
            self.assertIn("not supported for security reasons", msg_blk)


class TestWebResolverPortabilityAndUrls(unittest.TestCase):
    """M6.1B Phase 4: Portable multi-browser discovery and strict URL handling."""

    def _mock_installed_map(self, installed_paths):
        norm_set = {os.path.normcase(os.path.normpath(p)) for p in installed_paths}
        return lambda p: os.path.normcase(os.path.normpath(p)) in norm_set

    def test_explicit_browser_preference_overrides_auto_discovery(self):
        edge_exe = r"C:\PF\Microsoft\Edge\Application\msedge.exe"
        firefox_exe = r"C:\PF\Mozilla Firefox\firefox.exe"
        env = {"PROGRAMFILES": r"C:\PF", "PROGRAMFILES(X86)": "", "LOCALAPPDATA": ""}

        with patch.dict(os.environ, env, clear=False), \
             patch("web_resolver.os.path.isfile", side_effect=self._mock_installed_map([edge_exe, firefox_exe])):
            resolver = WebResolver(preferred_browser="firefox")
            url, browser = resolver.resolve("https://example.org/docs")

            self.assertEqual(url, "https://example.org/docs")
            self.assertEqual(browser, firefox_exe)

    def test_browser_discovery_order_edge_chrome_firefox_brave(self):
        edge_exe = r"C:\PF\Microsoft\Edge\Application\msedge.exe"
        chrome_exe = r"C:\PF\Google\Chrome\Application\chrome.exe"
        firefox_exe = r"C:\PF\Mozilla Firefox\firefox.exe"
        brave_exe = r"C:\PF\BraveSoftware\Brave-Browser\Application\brave.exe"
        env = {"PROGRAMFILES": r"C:\PF", "PROGRAMFILES(X86)": "", "LOCALAPPDATA": ""}

        ordered_sets = [
            ([edge_exe, chrome_exe, firefox_exe, brave_exe], edge_exe),
            ([chrome_exe, firefox_exe, brave_exe], chrome_exe),
            ([firefox_exe, brave_exe], firefox_exe),
            ([brave_exe], brave_exe),
        ]
        for installed, expected in ordered_sets:
            with self.subTest(expected=expected):
                with patch.dict(os.environ, env, clear=False), \
                     patch("web_resolver.os.path.isfile", side_effect=self._mock_installed_map(installed)):
                    resolver = WebResolver()
                    self.assertEqual(resolver.resolve_browser(), expected)

    def test_windows_default_http_handler_fallback_via_registry(self):
        custom_browser = r"C:\CustomBrowser\Application\custom_browser.exe"
        env = {"PROGRAMFILES": r"C:\None", "PROGRAMFILES(X86)": "", "LOCALAPPDATA": ""}

        mock_winreg = MagicMock()
        mock_winreg.HKEY_CURRENT_USER = object()
        mock_winreg.HKEY_CLASSES_ROOT = object()

        fake_reg = {
            (mock_winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"): {
                "ProgId": ("CustomHTTP", 1)
            },
            (mock_winreg.HKEY_CLASSES_ROOT, r"CustomHTTP\shell\open\command"): {
                "": (f'"{custom_browser}" --single-argument %1', 1)
            },
        }

        def fake_open_key(hive, subkey):
            if (hive, subkey) not in fake_reg:
                raise OSError("Registry key not found")
            ctx = MagicMock()
            ctx.__enter__.return_value = (hive, subkey)
            ctx.__exit__.return_value = False
            return ctx

        def fake_query_value_ex(key_obj, val_name):
            entries = fake_reg.get(key_obj, {})
            if val_name not in entries:
                raise OSError("Value not found")
            return entries[val_name]

        mock_winreg.OpenKey.side_effect = fake_open_key
        mock_winreg.QueryValueEx.side_effect = fake_query_value_ex

        with patch.dict(os.environ, env, clear=False), \
             patch.object(web_resolver_mod, "winreg", mock_winreg), \
             patch("web_resolver.os.path.isfile", side_effect=self._mock_installed_map([custom_browser])):
            resolver = WebResolver()
            url, browser = resolver.resolve("github")
            self.assertEqual(url, "https://github.com")
            self.assertEqual(browser, custom_browser)

    def test_no_browser_available_returns_none_and_clear_action_error(self):
        env = {"PROGRAMFILES": r"C:\None", "PROGRAMFILES(X86)": "", "LOCALAPPDATA": ""}
        mock_winreg = MagicMock()
        mock_winreg.OpenKey.side_effect = OSError("Absent")

        with patch.dict(os.environ, env, clear=False), \
             patch.object(web_resolver_mod, "winreg", mock_winreg), \
             patch("web_resolver.os.path.isfile", return_value=False):
            resolver = WebResolver()
            self.assertIsNone(resolver.resolve_browser())
            self.assertEqual(resolver.resolve("https://example.com"), (None, None))

            action = WebOpenAction(website_ref="https://example.com", web_resolver=resolver, executor=MagicMock())
            valid, msg = action.validate()
            self.assertFalse(valid)
            self.assertIn("Browser not found", msg)

    def test_valid_url_preservation_invalid_schemes_and_no_com_rewrite(self):
        edge_exe = r"C:\PF\Microsoft\Edge\Application\msedge.exe"
        env = {"PROGRAMFILES": r"C:\PF", "PROGRAMFILES(X86)": "", "LOCALAPPDATA": ""}

        with patch.dict(os.environ, env, clear=False), \
             patch("web_resolver.os.path.isfile", side_effect=self._mock_installed_map([edge_exe])):
            resolver = WebResolver()

            # Valid explicit URLs preserve path/query/fragment case
            mixed_case = "https://Example.COM/Docs/Path?Query=TestValue#SectionTwo"
            self.assertEqual(resolver.resolve(mixed_case), ("https://Example.COM/Docs/Path?Query=TestValue#SectionTwo", edge_exe))
            self.assertEqual(resolver.resolve("http://localhost:8080/api"), ("http://localhost:8080/api", edge_exe))
            self.assertEqual(resolver.resolve("docs.python.org/3/library"), ("https://docs.python.org/3/library", edge_exe))

            # Unsupported/malformed schemes rejected
            for bad_url in (
                "javascript:alert(1)",
                "file:///C:/Windows/System32/cmd.exe",
                "data:text/html,<script>1</script>",
                "vbscript:msgbox(1)",
                "ftp://files.example.com/archive.zip",
                "https://",
                "https://example.com:99999",
                "--new-window",
            ):
                url, browser = resolver.resolve(bad_url)
                self.assertIsNone(url, f"Expected None URL for {bad_url!r}")
                self.assertEqual(browser, edge_exe)

            # Arbitrary unknown hostnames must NOT be silently rewritten into .com
            for unknown_token in ("myintranet", "foobar", "customhost"):
                url, browser = resolver.resolve(unknown_token)
                self.assertIsNone(url, f"Unknown token {unknown_token!r} must not rewrite to .com")
                self.assertEqual(browser, edge_exe)

                action = WebOpenAction(website_ref=unknown_token, web_resolver=resolver, executor=MagicMock())
                valid, msg = action.validate()
                self.assertFalse(valid)
                self.assertIn("Could not resolve destination", msg)


class TestDesktopAppsListedWithStoreApps(unittest.TestCase):
    """W10: Get-StartApps also lists desktop apps, by an id that does not say which program starts."""

    def resolver(self, tmp, apps, ids):
        index = {}
        for name, image in apps.items():
            index[name] = os.path.join(os.path.realpath(tmp), image)
            open(index[name], "w").close()
        return AppResolver(trusted_roots=(tmp,), app_index=index, uwp_index=ids, enable_execution_alias=False), index

    def test_known_app_resolves_to_its_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            resolver, index = self.resolver(tmp, {"visual studio code": "Code.exe"},
                                            {"visual studio code": "Microsoft.VisualStudioCode"})
            for name in ("vs code", "vscode", "Visual Studio Code"):
                with self.subTest(name=name):
                    self.assertEqual(resolver.resolve(name), index["visual studio code"])
                    action = AppLaunchAction(name, app_resolver=resolver, executor=Executor(trusted_roots=(tmp,)))
                    self.assertTrue(action.validate()[0], action.validate()[1])

    def test_known_app_without_a_program_is_still_refused(self):
        resolver, _index = self.resolver("", {}, {"visual studio code": "Microsoft.VisualStudioCode"})
        self.assertIsNone(resolver.resolve("vs code"))

    def test_store_apps_and_unknown_apps_are_unchanged(self):
        ids = {"spotify": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify", "some tool": "Vendor.SomeTool"}
        with tempfile.TemporaryDirectory() as tmp:
            resolver, _index = self.resolver(tmp, {"spotify": "Spotify.exe", "some tool": "Update.exe"}, ids)
            for name, app_id in ids.items():
                with self.subTest(name=name):
                    self.assertEqual(resolver.resolve(name), f"uwp:{app_id}")


class TestCommonDirectoryReferences(unittest.TestCase):
    """M9.2.1: a reference that merely contains "documents", "home", ... must not open that whole folder."""

    COMMON = ("Desktop", "Downloads", "Documents", "Pictures", "Videos", "Music")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        for name in self.COMMON:
            os.makedirs(os.path.join(self.home, name))
        self.resume = self._file("Documents", "resume.pdf")
        self.report = self._file("Downloads", "report.docx")
        self.word = self._file("WINWORD.EXE")
        self.resolver = FileResolver(user_home=self.home)

    def _file(self, *parts):
        path = os.path.join(self.home, *parts)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x")
        return path

    def _command(self, command):
        """Run a command through the engine; return the paths it tried to open. No app may launch."""
        executor = MagicMock(spec=Executor)
        executor.prevalidate_launch_path.side_effect = Executor(trusted_roots=(self.home,)).prevalidate_launch_path
        executor.execute_file.return_value = (True, "opened")
        engine = ArcEngine(executor=executor)
        engine.file_resolver = engine.planner.file_resolver = self.resolver
        engine.app_resolver = engine.planner.app_resolver = AppResolver(
            trusted_roots=(self.home,), app_index={"word": self.word}, uwp_index={}, enable_execution_alias=False
        )
        engine.execution_engine.observer.capture_pre_execution_snapshot = lambda _expected: {}
        engine.execution_engine.observer.observe_state = lambda _expected: {}
        engine.state = engine.STATE_ACTIVE
        engine.process_command(command)
        executor.execute_app.assert_not_called()
        return [c.args[0] for c in executor.execute_file.call_args_list]

    def test_plain_folder_names_still_resolve(self):
        for name in self.COMMON:
            low = name.lower()
            for ref in (low, name, f"my {low}", f"the {low}", f"{low} folder", f"my {low} folder",
                        f"the {low} directory", f"folder {low}"):
                with self.subTest(ref=ref):
                    self.assertEqual(self.resolver.resolve(ref), os.path.join(self.home, name))
        self.assertEqual(self.resolver.resolve("my home folder"), self.home)

    def test_paths_inside_a_common_folder_resolve_to_the_file(self):
        for ref in (self.resume, os.path.join("Documents", "resume.pdf"), os.path.join("~", "Documents", "resume.pdf")):
            with self.subTest(ref=ref):
                self.assertEqual(os.path.normpath(self.resolver.resolve(ref)), self.resume)

    def test_missing_full_path_is_not_replaced_by_the_folder(self):
        for ref in (os.path.join(self.home, "Documents", "missing.xlsx"), r"C:\Users\nobody\Documents\budget.xlsx",
                    os.path.join("Downloads", "missing.docx")):
            with self.subTest(ref=ref):
                self.assertIsNone(self.resolver.resolve(ref))
                valid, _ = FileOpenAction(ref, file_resolver=self.resolver, executor=MagicMock(spec=Executor)).validate()
                self.assertFalse(valid)

    def test_names_that_contain_a_folder_word_do_not_resolve_to_the_folder(self):
        for ref in ("homework.docx", "musical.txt", "documents-old", "my downloads list.txt", "resume.pdf in documents",
                    "create a folder called reports in documents", "report.docx from my downloads"):
            with self.subTest(ref=ref):
                self.assertIsNone(self.resolver.resolve(ref))
        homework = self._file("homework.docx")
        self.assertEqual(self.resolver.resolve("homework.docx"), homework)

    def test_engine_does_not_open_the_folder_for_other_requests(self):
        for command in ("Create a folder called Reports in Documents",
                        "make a new Reports folder inside Documents",
                        "put report.docx from my Downloads into Documents/Reports",
                        "open missing.pdf in Documents", "open notepad in documents"):
            with self.subTest(command=command):
                self.assertEqual(self._command(command), [])

    def test_engine_opens_the_file_named_in_a_folder_never_the_folder(self):
        """M10.1. The parser lower-cases commands; the folder name is still recognised."""
        for command in ("Open my resume.pdf in Documents", "open the resume.pdf file from my Documents folder"):
            with self.subTest(command=command):
                self.assertEqual(self._command(command), [os.path.realpath(self.resume)])

    def test_open_x_in_app_does_not_launch_the_app_without_the_file(self):
        self.assertIsNotNone(AppResolver(trusted_roots=(self.home,), app_index={"word": self.word}, uwp_index={},
                                         enable_execution_alias=False).resolve("word"))
        for command in ("open report.docx in word", "open resume in word"):
            with self.subTest(command=command):
                self.assertEqual(self._command(command), [])

    def test_engine_still_opens_a_plainly_named_folder(self):
        for command in ("Open Documents", "open my documents folder"):
            with self.subTest(command=command):
                self.assertEqual(self._command(command), [os.path.realpath(os.path.join(self.home, "Documents"))])


if __name__ == "__main__":
    unittest.main()
