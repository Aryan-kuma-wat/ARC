"""
Unit tests for ARC M6.1B: Resolver Portability & Execution Safety.

All tests are offline/mocked and make zero live desktop or registry mutations.
"""

import ast
import inspect
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import FileOpenAction, WebOpenAction
from app_resolver import AppResolver
from executor import Executor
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
            mock_popen.assert_called_once_with([exe_path], shell=False)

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
            mock_popen.assert_called_once_with([exe_path], shell=False)

    @patch("executor.subprocess.Popen")
    def test_execute_app_uwp_uses_explorer_argv_shell_false(self, mock_popen):
        executor = Executor()
        ok, msg = executor.execute_app("uwp:Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")

        self.assertTrue(ok, msg)
        mock_popen.assert_called_once_with(
            ["explorer.exe", r"shell:AppsFolder\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"],
            shell=False,
        )

    @patch("executor.subprocess.Popen")
    @patch("executor.shutil.which", return_value=r"C:\Windows\System32\notepad.exe")
    def test_execute_app_bare_command_resolves_without_shell(self, mock_which, mock_popen):
        executor = Executor()
        ok, msg = executor.execute_app("notepad")

        self.assertTrue(ok, msg)
        mock_which.assert_called_once_with("notepad")
        mock_popen.assert_called_once_with([r"C:\Windows\System32\notepad.exe"], shell=False)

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
            mock_popen.assert_called_once_with([tool_path], shell=False)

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
            mock_popen.assert_called_once_with([trusted_cmd], shell=False)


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


if __name__ == "__main__":
    unittest.main()
