"""
Unit and Integration Tests for ARC Sub-Milestone 2B.4A: Execution Boundary Protection.
Tests:
- FileOpenAction extension allowlist enforcement (.txt, .pdf, .docx vs .exe, .bat, .cmd, .ps1, .xyz)
- Directory opening preservation
- Executor.execute_file second-stage safety check (with/without action validation)
- WebOpenAction destination validation (http, https, domain normalization, query params, fragments)
- WebOpenAction protocol scheme rejection (javascript:, file:, data:, vbscript:, internal schemes)
- WebOpenAction CLI flag and argument injection rejection (--, -, /, whitespace)
- WebOpenAction hostname, malformed URL, and port validation
- Executor.execute_website second-stage safety check
- Independent OPEN_IN_BROWSER verification
- Integration tests ensuring invalid files/URLs fail before execution and compound preflight blocks early
"""

import ast
import glob
import ntpath
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch, MagicMock

from actions import FileOpenAction, WebOpenAction, SUPPORTED_FILE_EXTENSIONS
from app_resolver import AppResolver
from executor import _WINDOWS_PROGRAMS, Executor, outside_terminal, validate_trusted_executable_path, windows_program
from arc_engine import ArcEngine
from models import ExecutionStatus, FailureCategory, VerificationResult
from observer import Observer


class TestFileExecutionBoundary(unittest.TestCase):
    """Tests for FileOpenAction and Executor file execution boundary hardening"""

    def setUp(self):
        self.mock_file_resolver = MagicMock()
        self.mock_executor = MagicMock()

    # -------------------------------------------------------------------------
    # 1. Action Validation Boundary Tests
    # -------------------------------------------------------------------------

    def test_supported_txt_file_accepted(self):
        """Supported .txt document is authorized during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\docs\\notes.txt"
        action = FileOpenAction(path_ref="notes.txt", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(msg, "Validation successful.")

    def test_supported_pdf_file_accepted(self):
        """Supported .pdf document is authorized during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\docs\\manual.pdf"
        action = FileOpenAction(path_ref="manual.pdf", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(msg, "Validation successful.")

    def test_supported_docx_file_accepted(self):
        """Supported .docx document is authorized during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\docs\\report.docx"
        action = FileOpenAction(path_ref="report.docx", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(msg, "Validation successful.")

    def test_unsupported_extension_rejected(self):
        """Unsupported arbitrary extension is rejected during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\docs\\payload.xyz"
        action = FileOpenAction(path_ref="payload.xyz", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("not supported for security reasons", msg)

    def test_executable_exe_rejected(self):
        """Executable .exe file is rejected during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\bin\\exploit.exe"
        action = FileOpenAction(path_ref="exploit.exe", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("'.exe' is not supported for security reasons", msg)

    def test_batch_bat_rejected(self):
        """Batch script .bat file is rejected during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\scripts\\run.bat"
        action = FileOpenAction(path_ref="run.bat", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("'.bat' is not supported for security reasons", msg)

    def test_cmd_script_rejected(self):
        """Command script .cmd file is rejected during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\scripts\\setup.cmd"
        action = FileOpenAction(path_ref="setup.cmd", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("'.cmd' is not supported for security reasons", msg)

    def test_powershell_ps1_rejected(self):
        """PowerShell script .ps1 file is rejected during validation"""
        self.mock_file_resolver.resolve.return_value = "C:\\scripts\\deploy.ps1"
        action = FileOpenAction(path_ref="deploy.ps1", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("'.ps1' is not supported for security reasons", msg)

    @patch("os.path.isdir", return_value=True)
    def test_existing_directory_opening_preserved(self, mock_isdir):
        """Existing directory targets are authorized for folder navigation"""
        self.mock_file_resolver.resolve.return_value = "C:\\Users\\test\\Desktop"
        action = FileOpenAction(path_ref="desktop", file_resolver=self.mock_file_resolver, executor=self.mock_executor)
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(msg, "Validation successful.")

    # -------------------------------------------------------------------------
    # 2. Execution Defense (Executor.execute_file) Tests
    # -------------------------------------------------------------------------

    @patch("os.startfile")
    def test_executor_rejects_direct_call_with_unsupported_extension(self, mock_startfile):
        """Direct call to Executor.execute_file with .exe is blocked without calling os.startfile"""
        executor = Executor()
        success, msg = executor.execute_file("C:\\malicious\\payload.exe")
        self.assertFalse(success)
        self.assertIn("Execution blocked", msg)
        self.assertIn("'.exe'", msg)
        mock_startfile.assert_not_called()

    @patch("os.startfile")
    def test_executor_defense_blocks_when_action_validation_bypassed(self, mock_startfile):
        """FileOpenAction blocks spoofed resolved_path and Executor blocks unsafe extensions directly."""
        real_executor = Executor()
        action = FileOpenAction(path_ref="bypassed", file_resolver=self.mock_file_resolver, executor=real_executor)
        # Manually force invalid path without calling validate()
        action.resolved_path = "C:\\dangerous\\attack.ps1"

        success, msg, data = action.execute()
        self.assertFalse(success)
        mock_startfile.assert_not_called()

        # Direct Executor boundary independently rejects unsafe extension
        exec_ok, exec_msg = real_executor.execute_file("C:\\dangerous\\attack.ps1")
        self.assertFalse(exec_ok)
        self.assertIn("Execution blocked", exec_msg)
        mock_startfile.assert_not_called()

    @patch("os.startfile")
    def test_executor_allows_valid_document_extension(self, mock_startfile):
        """Executor calls os.startfile for allowed extensions (.pdf, .docx, .txt)"""
        executor = Executor()
        success, msg = executor.execute_file("C:\\docs\\report.docx")
        self.assertTrue(success)
        self.assertIn("Opened file", msg)
        mock_startfile.assert_called_once_with("C:\\docs\\report.docx")

    @patch("subprocess.Popen")
    @patch("os.path.isdir", return_value=True)
    def test_executor_preserves_folder_opening(self, mock_isdir, mock_popen):
        """Executor launches explorer.exe for directories"""
        executor = Executor()
        success, msg = executor.execute_file("C:\\Users\\test\\Documents")
        self.assertTrue(success)
        self.assertIn("Opened folder", msg)
        mock_popen.assert_called_once_with([windows_program("explorer.exe"), "C:\\Users\\test\\Documents"], shell=False, **outside_terminal(""))


class TestWebExecutionBoundary(unittest.TestCase):
    """Tests for WebOpenAction and Executor website execution boundary hardening"""

    def setUp(self):
        self.mock_web_resolver = MagicMock()
        self.mock_app_resolver = MagicMock()
        self.mock_executor = MagicMock()
        self.mock_web_resolver.brave_path = "C:\\Program Files\\BraveSoftware\\Brave-Browser\\Application\\brave.exe"
        self.mock_app_resolver.resolve.return_value = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"

    # -------------------------------------------------------------------------
    # 1. Action Validation Boundary Tests
    # -------------------------------------------------------------------------

    def test_https_url_accepted(self):
        """Valid HTTPS URL destination is authorized"""
        self.mock_web_resolver.resolve.return_value = ("https://example.com", self.mock_web_resolver.brave_path)
        action = WebOpenAction(
            website_ref="https://example.com",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.url, "https://example.com")

    def test_http_url_accepted(self):
        """Valid HTTP URL destination is authorized"""
        self.mock_web_resolver.resolve.return_value = ("http://example.com", self.mock_web_resolver.brave_path)
        action = WebOpenAction(
            website_ref="http://example.com",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertTrue(valid)

    def test_normalized_domain_accepted(self):
        """Domain inputs (github.com) normalized to https://github.com are authorized"""
        self.mock_web_resolver.resolve.return_value = ("https://github.com", self.mock_web_resolver.brave_path)
        action = WebOpenAction(
            website_ref="github.com",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.url, "https://github.com")

    def test_url_with_query_parameters_accepted(self):
        """Valid URL containing query parameters with '&' and '=' is preserved and authorized"""
        target_url = "https://example.com/search?q=open+source&lang=en&page=1"
        self.mock_web_resolver.resolve.return_value = (target_url, self.mock_web_resolver.brave_path)
        action = WebOpenAction(
            website_ref=target_url,
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.url, target_url)

    def test_url_with_fragment_accepted(self):
        """Valid URL containing fragment '#' is authorized"""
        target_url = "https://example.com/docs#installation-guide"
        self.mock_web_resolver.resolve.return_value = (target_url, self.mock_web_resolver.brave_path)
        action = WebOpenAction(
            website_ref=target_url,
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.url, target_url)

    def test_javascript_scheme_rejected(self):
        """javascript: URL scheme is strictly rejected"""
        action = WebOpenAction(
            website_ref="javascript:alert(1)",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Invalid URL scheme", msg)

    def test_file_scheme_rejected(self):
        """file: URL scheme is strictly rejected"""
        action = WebOpenAction(
            website_ref="file:///C:/Windows/System32/cmd.exe",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Invalid URL scheme", msg)

    def test_data_scheme_rejected(self):
        """data: URL scheme is strictly rejected"""
        action = WebOpenAction(
            website_ref="data:text/html,<script>alert(1)</script>",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Invalid URL scheme", msg)

    def test_vbscript_scheme_rejected(self):
        """vbscript: URL scheme is strictly rejected"""
        action = WebOpenAction(
            website_ref="vbscript:msgbox(1)",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("Invalid URL scheme", msg)

    def test_cli_flag_rejected(self):
        """Browser CLI flag starting with '--' is rejected"""
        action = WebOpenAction(
            website_ref="--remote-debugging-port=9222",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("cannot start with '-' or '/'", msg)

    def test_destination_starting_with_dash_rejected(self):
        """Destination starting with '-' is rejected"""
        action = WebOpenAction(
            website_ref="-incognito",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("cannot start with '-' or '/'", msg)

    def test_missing_hostname_rejected(self):
        """URL missing hostname (e.g. 'http://' or 'http://:8080') is rejected"""
        self.mock_web_resolver.resolve.return_value = ("http://", self.mock_web_resolver.brave_path)
        action = WebOpenAction(
            website_ref="http://",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("missing or malformed hostname", msg)

    def test_invalid_port_rejected(self):
        """URL with invalid port number is rejected"""
        self.mock_web_resolver.resolve.return_value = ("https://example.com:99999", self.mock_web_resolver.brave_path)
        action = WebOpenAction(
            website_ref="https://example.com:99999",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("port", msg.lower())

    # -------------------------------------------------------------------------
    # 2. Independent OPEN_IN_BROWSER Verification
    # -------------------------------------------------------------------------

    def test_open_in_browser_with_valid_browser_and_url(self):
        """OPEN_IN_BROWSER with explicit browser name is authorized"""
        self.mock_app_resolver.resolve.return_value = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
        self.mock_web_resolver.resolve_with_browser.return_value = ("https://example.com", "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe")
        action = WebOpenAction(
            website_ref="https://example.com",
            browser_name="chrome",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertTrue(valid)
        self.assertEqual(action.browser_path, "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe")

    def test_open_in_browser_rejects_cli_flag_in_browser_name(self):
        """OPEN_IN_BROWSER rejects browser name starting with '-'"""
        action = WebOpenAction(
            website_ref="https://example.com",
            browser_name="--user-data-dir=C:\\temp",
            web_resolver=self.mock_web_resolver,
            app_resolver=self.mock_app_resolver,
            executor=self.mock_executor
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("cannot start with '-' or '/'", msg)

    # -------------------------------------------------------------------------
    # 3. Execution Defense (Executor.execute_website) Tests
    # -------------------------------------------------------------------------

    @patch("subprocess.Popen")
    def test_executor_execute_website_blocks_cli_flag_argument(self, mock_popen):
        """Executor.execute_website rejects destination starting with '--'"""
        executor = Executor()
        success, msg = executor.execute_website("--app=https://malicious.com", "C:\\browser.exe")
        self.assertFalse(success)
        self.assertIn("Execution blocked", msg)
        mock_popen.assert_not_called()

    @patch("subprocess.Popen")
    def test_executor_execute_website_blocks_unauthorized_scheme(self, mock_popen):
        """Executor.execute_website rejects non-HTTP schemes (e.g. javascript:)"""
        executor = Executor()
        success, msg = executor.execute_website("javascript:alert(1)", "C:\\browser.exe")
        self.assertFalse(success)
        self.assertIn("Execution blocked: unauthorized URL scheme", msg)
        mock_popen.assert_not_called()

    @patch("subprocess.Popen")
    def test_executor_execute_website_passes_argument_list_with_shell_false(self, mock_popen):
        """Executor.execute_website executes browser with argument list and shell=False"""
        with tempfile.TemporaryDirectory() as tmpdir:
            browser_path = os.path.realpath(os.path.join(tmpdir, "browser.exe"))
            with open(browser_path, "wb") as f:
                f.write(b"MZ")
            executor = Executor(trusted_roots=(tmpdir,))
            success, msg = executor.execute_website("https://example.com/search?q=test", browser_path)
            self.assertTrue(success, msg)
            mock_popen.assert_called_once_with([browser_path, "--new-window", "https://example.com/search?q=test"],
                                               **outside_terminal(""))


class TestExecutionBoundaryIntegration(unittest.TestCase):
    """End-to-end integration tests through ArcEngine for execution boundary protections"""

    def setUp(self):
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_eb_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        with open(os.path.join(tmp_dir, "notepad.exe"), "wb") as f:
            f.write(b"MZ")
        resolver = AppResolver(
            trusted_roots=(tmp_dir,),
            app_index={"notepad": os.path.join(tmp_dir, "notepad.exe")},
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )
        # The executor must trust the same roots as the resolver (M6.9 checks both in Phase 1).
        self.engine = ArcEngine(executor=Executor(trusted_roots=(tmp_dir,)))
        self.engine.app_resolver = resolver
        self.engine.planner.app_resolver = resolver
        self.engine.process_command("start")

    @patch("executor.Executor.execute_file")
    @patch("os.startfile")
    def test_engine_rejects_invalid_file_extension_before_execution(self, mock_startfile, mock_exec_file):
        """Invalid file extension (exploit.exe) is rejected during preflight before execution"""
        with patch("file_resolver.FileResolver.resolve", return_value="C:\\temp\\exploit.exe"):
            res = self.engine.process_command("open exploit.exe")
            self.assertIn("is not supported for security reasons", res)
            mock_exec_file.assert_not_called()
            mock_startfile.assert_not_called()

    @patch("executor.Executor.execute_website")
    @patch("subprocess.Popen")
    def test_engine_rejects_invalid_url_scheme_before_execution(self, mock_popen, mock_exec_web):
        """Invalid URL scheme (javascript:alert(1)) is rejected during preflight before execution"""
        res = self.engine.process_command("open javascript:alert(1) in chrome")
        self.assertIn("Invalid URL scheme", res)
        mock_exec_web.assert_not_called()
        mock_popen.assert_not_called()

    @patch("executor.Executor.execute_website")
    @patch("subprocess.Popen")
    def test_engine_rejects_browser_cli_flag_before_execution(self, mock_popen, mock_exec_web):
        """Browser CLI flag starting with '--' is rejected during preflight before execution"""
        res = self.engine.process_command("open --remote-debugging-port=9222 in chrome")
        self.assertIn("cannot start with '-' or '/'", res)
        mock_exec_web.assert_not_called()
        mock_popen.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("executor.Executor.execute_file")
    def test_compound_chain_preflight_blocks_early_step_when_later_step_has_invalid_file(
        self, mock_exec_file, mock_exec_app
    ):
        """In a compound chain, if step 2 has an invalid file extension, step 1 is never executed"""
        with patch("file_resolver.FileResolver.resolve", return_value="C:\\temp\\exploit.exe"):
            # Step 1 is valid app launch, Step 2 is invalid file
            res = self.engine.process_command("open notepad then open exploit.exe")
            # Step 1 must NOT have executed
            mock_exec_app.assert_not_called()
            mock_exec_file.assert_not_called()
            self.assertIn("Chain stopped at step 2 of 2", res)
            self.assertIn("Completed: 0 actions", res)
            self.assertIn("is not supported for security reasons", res)

    @patch("executor.Executor.execute_app")
    @patch("executor.Executor.execute_website")
    def test_compound_chain_preflight_blocks_early_step_when_later_step_has_invalid_url(
        self, mock_exec_web, mock_exec_app
    ):
        """In a compound chain, if step 2 has an invalid URL scheme, step 1 is never executed"""
        # Step 1 is valid app launch, Step 2 is invalid URL scheme
        res = self.engine.process_command("open notepad then open javascript:alert(1) in chrome")
        mock_exec_app.assert_not_called()
        mock_exec_web.assert_not_called()
        self.assertIn("Chain stopped at step 2 of 2", res)
        self.assertIn("Completed: 0 actions", res)
        self.assertIn("Invalid URL scheme", res)


class TestWindowsToolsFullPath(unittest.TestCase):
    """
    ARC starts tasklist, where, PowerShell and Explorer itself. By bare name, Windows would first look in the current
    folder, so a file planted in Downloads could run as soon as ARC was started there.
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_every_tool_has_a_full_path_in_the_windows_folder(self):
        for name in _WINDOWS_PROGRAMS:
            with self.subTest(name=name):
                path = windows_program(name)
                self.assertTrue(ntpath.isabs(path))
                self.assertEqual(ntpath.basename(path), name)
                if os.name == "nt":
                    self.assertTrue(os.path.isfile(path), path)

    def test_the_folder_does_not_come_from_the_environment(self):
        real = windows_program("tasklist.exe")
        with patch.dict(os.environ, {"WINDIR": "D:\\planted", "SystemRoot": "D:\\planted"}):
            self.assertEqual(windows_program("tasklist.exe"), real)

    def test_any_other_name_is_refused(self):
        for name in ("evil.exe", "tasklist", r"..\evil.exe", ""):
            with self.subTest(name=name), self.assertRaises(KeyError):
                windows_program(name)

    def test_arc_imports_only_the_standard_library(self):
        """Every other package would be more code that runs with ARC's access."""
        own = {os.path.basename(p)[:-3] for p in glob.glob(os.path.join(self.ROOT, "*.py"))}
        for name, tree in self.sources():
            for node in ast.walk(tree):
                modules = ([a.name for a in node.names] if isinstance(node, ast.Import)
                           else [node.module] if isinstance(node, ast.ImportFrom) else [])
                for module in modules:
                    with self.subTest(file=name, module=module):
                        self.assertIn(module.split(".")[0], own | sys.stdlib_module_names)

    def sources(self):
        for path in glob.glob(os.path.join(self.ROOT, "*.py")):
            name = os.path.basename(path)
            if not name.startswith(("test_", "gate5", "verify_")):  # manual scripts, not part of ARC
                with open(path, encoding="utf-8") as fh:
                    yield name, ast.parse(fh.read())

    def test_no_code_starts_a_program_by_bare_name(self):
        """Reads the source, so that a new call cannot bring the problem back."""
        checked = 0
        for name, tree in self.sources():
            for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
                if ast.unparse(call.func) not in ("subprocess.run", "subprocess.Popen", "subprocess.call",
                                                  "subprocess.check_output", "subprocess.check_call", "os.system"):
                    continue
                checked += 1
                command = call.args[0]
                self.assertIsInstance(command, ast.List, f"{name}:{call.lineno}")
                self.assertNotIsInstance(command.elts[0], (ast.Constant, ast.JoinedStr), f"{name}:{call.lineno}")
        self.assertGreaterEqual(checked, 9)

    def test_no_library_is_loaded_by_name_unless_windows_protects_the_name(self):
        """Windows takes these four only from its own folder (KnownDLLs)."""
        seen = set()
        for name, tree in self.sources():
            for node in ast.walk(tree):
                library = ast.unparse(node.value) if isinstance(node, ast.Attribute) else ""
                if library in ("ctypes.windll", "ctypes.cdll", "ctypes.oledll"):
                    seen.add(node.attr)
                if isinstance(node, ast.Call) and ast.unparse(node.func) in ("ctypes.WinDLL", "ctypes.CDLL"):
                    if isinstance(node.args[0], ast.Constant) and node.args[0].value:  # None is ARC itself, on Linux
                        seen.add(node.args[0].value)
        self.assertEqual(seen, {"kernel32", "user32", "shell32", "ole32"})

    @patch("executor.subprocess.Popen")
    def test_a_program_found_without_a_folder_is_refused(self, popen):
        """shutil.which can answer with a bare name if PATH has an empty entry. That means the current folder."""
        with patch("executor.shutil.which", return_value="notepad.exe"):
            ok, message = Executor().execute_app("notepad")
        self.assertFalse(ok)
        self.assertIn("Relative application path rejected", message)
        popen.assert_not_called()

    def test_a_name_that_where_would_take_as_a_pattern_is_not_looked_up(self):
        with patch("app_resolver.subprocess.run") as run:
            for name in ("note*", "n?tepad", "$path:notepad"):
                with self.subTest(name=name):
                    self.assertIsNone(AppResolver()._check_execution_alias(name))
        run.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_a_program_planted_in_the_current_folder_does_not_run(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        shutil.copy(ntpath.join(ntpath.dirname(windows_program("tasklist.exe")), "whoami.exe"),
                    os.path.join(folder, "tasklist.exe"))
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(folder)
        planted = subprocess.run(["tasklist"], capture_output=True, text=True, timeout=30).stdout
        self.assertEqual(len(planted.split()), 1, "a bare name must start the planted program, or this proves nothing")
        self.assertIn(os.getpid(), [pid for pid, _name in Observer()._get_running_processes()])


class TestReparsePointExecutionBoundary(unittest.TestCase):
    """M6.4 G2: Fail-closed reparse-point / AppExecLink checks in trusted path validation."""

    @patch("executor.subprocess.Popen")
    def test_reparse_point_under_trusted_root_rejected_with_zero_popen(self, mock_popen):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            alias_path = os.path.join(real_tmp, "notepad_alias.exe")
            with open(alias_path, "wb") as f:
                f.write(b"MZ")

            fake_reparse_stat = types.SimpleNamespace(
                st_file_attributes=getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400),
                st_mode=stat.S_IFREG | 0o644,
            )
            orig_lstat = os.lstat

            def _fake_lstat(path, *args, **kwargs):
                if os.path.normcase(os.fspath(path)) == os.path.normcase(alias_path):
                    return fake_reparse_stat
                return orig_lstat(path, *args, **kwargs)

            with patch("executor.os.lstat", side_effect=_fake_lstat):
                ok, _, reason = validate_trusted_executable_path(alias_path, trusted_roots=(real_tmp,))
                self.assertFalse(ok)
                self.assertIn("reparse point", reason.lower())

                executor = Executor(trusted_roots=(real_tmp,))
                launch_ok, launch_msg = executor.execute_app(alias_path)
                self.assertFalse(launch_ok)
                self.assertIn("reparse point", launch_msg.lower())

            mock_popen.assert_not_called()

    @patch("executor.subprocess.Popen")
    def test_normal_file_under_trusted_root_accepted(self, mock_popen):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            exe_path = os.path.join(real_tmp, "normal_app.exe")
            with open(exe_path, "wb") as f:
                f.write(b"MZ")

            ok, canonical_path, reason = validate_trusted_executable_path(exe_path, trusted_roots=(real_tmp,))
            self.assertTrue(ok, reason)
            self.assertEqual(canonical_path, os.path.realpath(exe_path))

            executor = Executor(trusted_roots=(real_tmp,))
            launch_ok, launch_msg = executor.execute_app(exe_path)
            self.assertTrue(launch_ok, launch_msg)
            mock_popen.assert_called_once_with([os.path.realpath(exe_path)], shell=False, **outside_terminal(""))

    @patch("executor.subprocess.Popen")
    def test_lstat_oserror_rejected_fail_closed(self, mock_popen):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            exe_path = os.path.join(real_tmp, "unreadable_app.exe")
            with open(exe_path, "wb") as f:
                f.write(b"MZ")

            with patch("executor.os.lstat", side_effect=OSError("Simulated lstat I/O failure")):
                ok, _, reason = validate_trusted_executable_path(exe_path, trusted_roots=(real_tmp,))
                self.assertFalse(ok)
                self.assertIn("failed to stat", reason.lower())

                executor = Executor(trusted_roots=(real_tmp,))
                launch_ok, launch_msg = executor.execute_app(exe_path)
                self.assertFalse(launch_ok)
                self.assertIn("failed to stat", launch_msg.lower())

            mock_popen.assert_not_called()

    @patch("executor.os.startfile", create=True)
    @patch("executor.subprocess.Popen")
    def test_open_notepad_chain_resolver_returning_reparse_point_rejected(self, mock_popen, mock_startfile):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            reparse_notepad = os.path.join(real_tmp, "notepad.exe")
            with open(reparse_notepad, "wb") as f:
                f.write(b"MZ")

            resolver = AppResolver(
                trusted_roots=(real_tmp,),
                app_index={},
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            engine = ArcEngine(executor=Executor(trusted_roots=(real_tmp,)))
            engine.app_resolver = resolver
            engine.planner.app_resolver = resolver
            engine.process_command("start")

            fake_reparse_stat = types.SimpleNamespace(
                st_file_attributes=getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400),
                st_mode=stat.S_IFREG | 0o644,
            )
            orig_lstat = os.lstat

            def _fake_lstat(path, *args, **kwargs):
                if os.path.normcase(os.fspath(path)) == os.path.normcase(reparse_notepad):
                    return fake_reparse_stat
                return orig_lstat(path, *args, **kwargs)

            with patch("executor.os.lstat", side_effect=_fake_lstat):
                self.assertIsNone(resolver._finalize_resolved_path(reparse_notepad))
                with patch.object(resolver, "resolve", return_value=reparse_notepad):
                    result = engine.process_command_to_result("open notepad")

            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("reparse point", result.message.lower())
            mock_popen.assert_not_called()
            mock_startfile.assert_not_called()


class TestForgedResolverTrustRootsBackstop(unittest.TestCase):
    """M6.5: a resolver that advertises widened _trusted_roots cannot get a launch through a real
    Executor; dispatch re-validates against the executor's own roots. M6.9: the executor's roots are
    also applied in Phase 1, so the rejection happens before ANY chain step runs (audit D1 fail-late)."""

    def test_forged_roots_on_later_step_reject_whole_chain_before_first_launch(self):
        from actions import AppLaunchAction
        from execution_engine import ExecutionEngine
        from models import Intent, Plan

        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            root_a, root_b = os.path.realpath(dir_a), os.path.realpath(dir_b)
            notepad = os.path.join(root_a, "notepad.exe")      # inside the executor's roots
            calc = os.path.join(root_b, "calc.exe")            # only inside the resolver's widened roots
            for p in (notepad, calc):
                with open(p, "wb") as f:
                    f.write(b"MZ")
            forged = MagicMock()
            forged._trusted_roots = (root_a, root_b)
            forged.resolve.side_effect = lambda name: {"notepad": notepad, "calculator": calc}.get(name)
            ex = Executor(trusted_roots=(root_a,))
            acts = [AppLaunchAction(app_name=n, app_resolver=forged, executor=ex) for n in ("notepad", "calculator")]
            plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "notepad"}), actions=acts, is_valid=True)
            with patch("executor.subprocess.Popen") as mock_popen, \
                 patch("executor.os.startfile", create=True) as mock_startfile, \
                 patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
                result = ExecutionEngine().execute_plan(plan)

            launches = [c for c in mock_popen.call_args_list
                        if c.args and c.args[0] and c.args[0][0] != windows_program("tasklist.exe")]
            self.assertEqual(launches, [], "step 1 must not launch when step 2 escapes the executor's roots")
            mock_startfile.assert_not_called()
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertIn("rejected by executor", result.message)
            self.assertIn("escapes trusted roots", result.message)

    def test_prevalidate_launch_path_uses_executor_roots_only(self):
        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            root_a, root_b = os.path.realpath(dir_a), os.path.realpath(dir_b)
            inside = os.path.join(root_a, "tool.exe")
            outside = os.path.join(root_b, "tool.exe")
            for p in (inside, outside):
                with open(p, "wb") as f:
                    f.write(b"MZ")
            ex = Executor(trusted_roots=(root_a,))
            self.assertEqual(ex.prevalidate_launch_path(inside)[:2], (True, inside))
            ok, _, reason = ex.prevalidate_launch_path(outside)
            self.assertFalse(ok)
            self.assertIn("escapes trusted roots", reason)

    def test_forged_resolver_roots_never_reach_popen_with_real_executor(self):
        from actions import AppLaunchAction
        from execution_engine import ExecutionEngine
        from models import Intent, Plan

        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            evil = os.path.join(real_tmp, "notepad.exe")  # matching image, so only the roots backstop applies
            with open(evil, "wb") as f:
                f.write(b"MZ")
            forged = MagicMock()
            forged._trusted_roots = (real_tmp,)
            forged.resolve.return_value = evil
            ex = Executor()  # default trusted roots only
            action = AppLaunchAction(app_name="notepad", app_resolver=forged, executor=ex)
            plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "notepad"}), actions=[action], is_valid=True)
            engine = ExecutionEngine()
            with patch("executor.subprocess.Popen") as mock_popen, \
                 patch("executor.os.startfile", create=True) as mock_startfile, \
                 patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
                result = engine.execute_plan(plan)

            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertIn("escapes trusted roots", result.message)
            mock_popen.assert_not_called()
            mock_startfile.assert_not_called()


class TestM69ExecutorRootsPhase1(unittest.TestCase):
    """M6.9 adversarial probes: the executor's own trusted roots are applied in Phase 1 and again just
    before dispatch, and any malformed or failing answer from the executor fails closed."""

    def _two_roots(self):
        dir_a = tempfile.mkdtemp(prefix="arc_m69_a_")
        dir_b = tempfile.mkdtemp(prefix="arc_m69_b_")
        self.addCleanup(lambda: shutil.rmtree(dir_a, ignore_errors=True))
        self.addCleanup(lambda: shutil.rmtree(dir_b, ignore_errors=True))
        return os.path.realpath(dir_a), os.path.realpath(dir_b)

    @staticmethod
    def _exe(root, name):
        path = os.path.join(root, name)
        with open(path, "wb") as f:
            f.write(b"MZ")
        return path

    def _launches(self, mock_popen):
        return [c for c in mock_popen.call_args_list if c.args and c.args[0] and c.args[0][0] != windows_program("tasklist.exe")]

    def test_engine_chain_with_widened_resolver_roots_runs_nothing(self):
        """Real AppResolver trusting two roots, real Executor trusting one: the natural-language chain
        is rejected before step 1 launches, because step 2's app lives only in the widened root."""
        root_a, root_b = self._two_roots()
        notepad = self._exe(root_a, "notepad.exe")
        paint = self._exe(root_b, "mspaint.exe")
        resolver = AppResolver(
            trusted_roots=(root_a, root_b), app_index={"notepad": notepad, "paint": paint},
            start_menu_roots=[], install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False,
        )
        engine = ArcEngine(executor=Executor(trusted_roots=(root_a,)))
        engine.app_resolver = resolver
        engine.planner.app_resolver = resolver
        engine.state = ArcEngine.STATE_ACTIVE
        with patch("executor.subprocess.Popen") as mock_popen, \
             patch("executor.os.startfile", create=True) as mock_startfile, \
             patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
            result = engine.process_command_to_result("open notepad then open paint")
        self.assertEqual(self._launches(mock_popen), [], "step 1 must not launch when step 2 is rejected")
        mock_startfile.assert_not_called()
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIn("rejected by executor", result.message)

    def _spec_executor_action(self, answer=None, side_effect=None):
        root_a, _ = self._two_roots()
        notepad = self._exe(root_a, "notepad.exe")
        resolver = AppResolver(
            trusted_roots=(root_a,), app_index={"notepad": notepad},
            start_menu_roots=[], install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False,
        )
        ex = MagicMock(spec=Executor)
        ex.execute_app.return_value = (True, "Launched application")
        if side_effect is not None:
            ex.prevalidate_launch_path.side_effect = side_effect
        else:
            ex.prevalidate_launch_path.return_value = answer
        from actions import AppLaunchAction
        return AppLaunchAction(app_name="notepad", app_resolver=resolver, executor=ex), ex, notepad

    def test_malformed_executor_answers_fail_closed(self):
        root_probe = "C:\\elsewhere\\notepad.exe"
        cases = {
            "unconfigured mock": MagicMock(),
            "string": "abc",
            "two-tuple": (True, "x"),
            "list not tuple": [True, "PATH", ""],
            "truthy non-bool ok": ("yes", "PATH", ""),
            "int ok": (1, "PATH", ""),
            "non-string path": (True, None, ""),
            "explicit rejection": (False, "PATH", "escapes trusted roots"),
            "different canonical path": (True, root_probe, ""),
        }
        for label, answer in cases.items():
            with self.subTest(label):
                action, ex, notepad = self._spec_executor_action()
                if isinstance(answer, (tuple, list)):
                    answer = type(answer)(notepad if x == "PATH" else x for x in answer)
                ex.prevalidate_launch_path.return_value = answer
                valid, msg = action.validate()
                self.assertFalse(valid, f"{label}: {msg}")
                ok, _, _ = action.execute()
                self.assertFalse(ok)
                ex.execute_app.assert_not_called()

    def test_non_executor_without_check_is_refused(self):
        """Audit LOW: an injected executor that is not an Executor and cannot answer the roots check is
        refused in Phase 1 instead of skipping the check."""
        action, _, _ = self._spec_executor_action(answer=None)
        dispatched = []
        action.executor = types.SimpleNamespace(execute_app=lambda *a, **k: dispatched.append(a) or (True, "x"))
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("cannot check launch paths", msg)
        ok, _, _ = action.execute()
        self.assertFalse(ok)
        self.assertEqual(dispatched, [])

    def test_non_executor_that_refuses_is_honoured(self):
        action, _, notepad = self._spec_executor_action(answer=None)
        dispatched = []
        action.executor = types.SimpleNamespace(
            execute_app=lambda *a, **k: dispatched.append(a) or (True, "x"),
            prevalidate_launch_path=lambda p: (False, p, "escapes trusted roots"),
        )
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("rejected by executor", msg)
        self.assertEqual(dispatched, [])

    def test_executor_check_raising_fails_closed(self):
        action, ex, _ = self._spec_executor_action(side_effect=RuntimeError("boom"))
        valid, msg = action.validate()
        self.assertFalse(valid)
        self.assertIn("could not be checked by the executor", msg)
        ok, _, _ = action.execute()
        self.assertFalse(ok)
        ex.execute_app.assert_not_called()

    def test_direct_execute_without_validate_still_applies_executor_roots(self):
        """Calling .execute() directly (no Phase 1) still runs the executor-roots check."""
        root_a, root_b = self._two_roots()
        calc = self._exe(root_b, "notepad.exe")
        resolver = AppResolver(
            trusted_roots=(root_a, root_b), app_index={"notepad": calc},
            start_menu_roots=[], install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False,
        )
        from actions import AppLaunchAction
        action = AppLaunchAction(app_name="notepad", app_resolver=resolver, executor=Executor(trusted_roots=(root_a,)))
        with patch("executor.subprocess.Popen") as mock_popen, patch("executor.os.startfile", create=True) as sf:
            ok, msg, _ = action.execute()
        self.assertFalse(ok)
        self.assertIn("rejected by executor", msg)
        self.assertEqual(self._launches(mock_popen), [])
        sf.assert_not_called()

    def test_executor_answer_changing_after_phase1_is_caught_before_dispatch(self):
        """Phase 1 passes, then the executor's check starts rejecting (e.g. the file moved out of its
        roots): the pre-dispatch re-bind runs the check again and nothing is dispatched."""
        action, ex, notepad = self._spec_executor_action()
        ex.prevalidate_launch_path.return_value = (True, notepad, "")
        valid, msg = action.validate()
        self.assertTrue(valid, msg)
        ex.prevalidate_launch_path.return_value = (False, notepad, "escapes trusted roots")
        ok, msg, _ = action.execute()
        self.assertFalse(ok)
        self.assertIn("rejected by executor", msg)
        ex.execute_app.assert_not_called()
        self.assertGreaterEqual(ex.prevalidate_launch_path.call_count, 2)


class TestResolverAuthenticityImageBinding(unittest.TestCase):
    """M6.6 (audit D1/D2): a known app may only resolve to its allowlisted executable image, checked in
    Phase 1, so a substituting resolver is rejected before ANY step of a chain runs."""

    def _forged_engine(self, mapping, real_tmp):
        resolver = MagicMock()
        resolver._trusted_roots = (real_tmp,)
        resolver.resolve.side_effect = lambda name: mapping.get(name.strip().lower())
        resolver.is_known_app_or_browser.return_value = True
        engine = ArcEngine(executor=Executor(trusted_roots=(real_tmp,)))
        engine.app_resolver = resolver
        engine.planner.app_resolver = resolver
        engine.state = ArcEngine.STATE_ACTIVE
        return engine

    def test_known_app_substituted_with_other_trusted_binary_rejected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            cmd = os.path.join(real_tmp, "cmd.exe")
            with open(cmd, "wb") as f:
                f.write(b"MZ")
            engine = self._forged_engine({"notepad": cmd}, real_tmp)
            with patch("executor.subprocess.Popen") as mock_popen, \
                 patch("executor.os.startfile", create=True) as mock_startfile:
                result = engine.process_command_to_result("open notepad")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
            self.assertIn("not an allowed image", result.message)
            mock_popen.assert_not_called()
            mock_startfile.assert_not_called()

    def test_chain_with_substituted_later_step_has_zero_side_effects(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            paths = {}
            for name in ("notepad.exe", "powershell.exe"):
                paths[name] = os.path.join(real_tmp, name)
                with open(paths[name], "wb") as f:
                    f.write(b"MZ")
            engine = self._forged_engine(
                {"notepad": paths["notepad.exe"], "calc": paths["powershell.exe"], "calculator": paths["powershell.exe"]},
                real_tmp,
            )
            with patch("executor.subprocess.Popen") as mock_popen, \
                 patch("executor.os.startfile", create=True) as mock_startfile:
                result = engine.process_command_to_result("open notepad then open calc")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertIn("not an allowed image", result.message)
            mock_popen.assert_not_called()
            mock_startfile.assert_not_called()

    def test_non_exe_and_disguised_targets_rejected_for_known_app(self):
        # audit F1 (#10): binding must not be bypassable by leaving the .exe form
        import actions as actions_mod
        for target in ("more.com", "evil.scr", "notepad.exe.com", "run.bat", "cmd", "uwp:Evil.Pkg_1abc!App"):
            with self.subTest(target=target):
                err = actions_mod._known_app_target_binding_error("notepad", target if target.startswith("uwp:") or "/" in target else os.path.join("C:/trusted", target))
                self.assertIsNotNone(err)
        self.assertIsNone(actions_mod._known_app_target_binding_error("notepad", "uwp:Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"))
        self.assertIsNone(actions_mod._known_app_target_binding_error("calculator", "uwp:Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"))
        self.assertIsNotNone(actions_mod._known_app_target_binding_error("calculator", "uwp:Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"))
        self.assertIsNone(actions_mod._known_app_target_binding_error("unlisted tool", "C:/trusted/more.com"))

    def test_store_id_publisher_pinned_and_syntax_checked_in_phase1(self):
        # audit G1/G2 (#10): look-alike publisher and malformed ids rejected before dispatch
        import actions as actions_mod
        for bad in (
            "uwp:Microsoft.WindowsNotepad_evilpublisher!App",
            "uwp:Microsoft.WindowsNotepad_8wekyb3d8bbwe",
            "uwp:Microsoft.WindowsNotepad_8wekyb3d8bbwe!App & calc",
            "uwp:Microsoft.WindowsNotepad_8wekyb3d8bbwe!..\\App",
        ):
            with self.subTest(bad=bad):
                self.assertIsNotNone(actions_mod._known_app_target_binding_error("notepad", bad))

    def test_store_apps_with_a_known_program_are_pinned_to_their_publisher(self):
        # Program names and package ids were read from the real apps on windows-latest (M43).
        import actions as actions_mod
        for name, package in (
            ("whatsapp", "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"),
            ("teams", "MSTeams_8wekyb3d8bbwe!MSTeams"),
            ("microsoft teams", "MSTeams_8wekyb3d8bbwe!MSTeams"),
            ("camera", "Microsoft.WindowsCamera_8wekyb3d8bbwe!App"),
            ("outlook", "Microsoft.OutlookForWindows_8wekyb3d8bbwe!Microsoft.OutlookforWindows"),
        ):
            with self.subTest(name=name):
                family, _, app = package.partition("!")
                evil = f"{family.rpartition('_')[0]}_evilpublisher!{app}"
                self.assertIsNone(actions_mod._known_app_target_binding_error(name, "uwp:" + package))
                self.assertIsNotNone(actions_mod._known_app_target_binding_error(name, "uwp:" + evil))
                self.assertIsNotNone(actions_mod._known_app_target_binding_error(name, "C:/trusted/more.com"))

    def test_chain_with_com_substitution_has_zero_side_effects(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            real_tmp = os.path.realpath(tmpdir)
            paths = {}
            for name in ("notepad.exe", "more.com"):
                paths[name] = os.path.join(real_tmp, name)
                with open(paths[name], "wb") as f:
                    f.write(b"MZ")
            engine = self._forged_engine(
                {"notepad": paths["notepad.exe"], "calc": paths["more.com"], "calculator": paths["more.com"]},
                real_tmp,
            )
            with patch("executor.subprocess.Popen") as mock_popen, \
                 patch("executor.os.startfile", create=True) as mock_startfile:
                result = engine.process_command_to_result("open notepad then open calc")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertIn("not an allowed image", result.message)
            mock_popen.assert_not_called()
            mock_startfile.assert_not_called()

    def test_launcher_alias_and_unknown_apps_unaffected(self):
        import actions as actions_mod
        self.assertIn("calc.exe", actions_mod._expected_launch_images("calculator"))
        self.assertIn("calculatorapp.exe", actions_mod._expected_launch_images("calc"))
        self.assertEqual(actions_mod._expected_launch_images("VS Code"), frozenset({"code.exe"}))
        self.assertIsNone(actions_mod._expected_launch_images("some unlisted tool"))
        self.assertIsNone(actions_mod._expected_launch_images(None))

    def test_allowlist_not_taken_from_injected_closer(self):
        import actions as actions_mod
        forged_closer = MagicMock()
        forged_closer.process_name_map = {"notepad": "cmd.exe"}
        # _expected_launch_images takes no closer: the allowlist is static module data
        self.assertEqual(actions_mod._expected_launch_images("notepad"), frozenset({"notepad.exe"}))


def _build_lnk(target=None, unicode=True, darwin=False, network=False, env_target=None, clsid_ok=True):
    """Build a minimal MS-SHLLINK file for M6.7 tests."""
    import struct
    clsid = bytes.fromhex("0114020000000000c000000000000046") if clsid_ok else b"\x00" * 16
    flags = 0
    body = b""
    if target is not None or network:
        flags |= 0x2
        hdr = 0x24 if unicode else 0x1C
        volume = struct.pack("<IIII", 0x11, 3, 0, 0x10) + b"\x00"
        base_ansi = (target or "").encode("latin-1", errors="replace") + b"\x00"
        suffix_ansi = b"\x00"
        vol_off = hdr
        base_off = vol_off + len(volume)
        suffix_off = base_off + len(base_ansi)
        tail = volume + base_ansi + suffix_ansi
        base_u_off = suffix_u_off = 0
        if unicode:
            base_u = (target or "").encode("utf-16-le") + b"\x00\x00"
            base_u_off = hdr + len(tail)
            tail += base_u
            suffix_u_off = hdr + len(tail)
            tail += b"\x00\x00"
        li_flags = 0x2 if network else 0x1
        fields = struct.pack("<IIIIIII", 0, hdr, li_flags, vol_off, base_off, 0, suffix_off)
        if unicode:
            fields += struct.pack("<II", base_u_off, suffix_u_off)
        li = fields + tail
        li = struct.pack("<I", len(li)) + li[4:]
        body += li
    if darwin:
        flags |= 0x1000
    if env_target is not None:
        flags |= 0x200
        ansi = env_target.encode("latin-1").ljust(260, b"\x00")
        uni = env_target.encode("utf-16-le").ljust(520, b"\x00")
        body += struct.pack("<II", 0x314, 0xA0000001) + ansi + uni
    body += b"\x00\x00\x00\x00"  # TerminalBlock
    header = struct.pack("<I", 0x4C) + clsid + struct.pack("<II", flags, 0) + b"\x00" * 24 + struct.pack("<IiIHHII", 0, 0, 1, 0, 0, 0, 0)
    assert len(header) == 0x4C
    return header + body


class TestShortcutTargetBinding(unittest.TestCase):
    """M6.7: known apps resolved to a .lnk are accepted only if the shortcut's own target is a readable,
    allowlisted, trusted executable."""

    def _write(self, d, name, data):
        path = os.path.join(d, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_parser_reads_local_base_path_ansi_unicode_and_env_block(self):
        from executor import read_shortcut_target_path
        with tempfile.TemporaryDirectory() as d:
            tgt = os.path.join(d, "notepad.exe")
            self.assertEqual(read_shortcut_target_path(self._write(d, "a.lnk", _build_lnk(tgt, unicode=True))), tgt)
            self.assertEqual(read_shortcut_target_path(self._write(d, "b.lnk", _build_lnk(tgt, unicode=False))), tgt)
            with patch.dict(os.environ, {"ARC_M67_ROOT": d}):
                env_lnk = self._write(d, "c.lnk", _build_lnk(env_target="%ARC_M67_ROOT%" + os.sep + "notepad.exe"))
                self.assertEqual(read_shortcut_target_path(env_lnk), os.path.join(d, "notepad.exe"))
                # live-lane finding (#11): real shortcuts quote the env-block target
                quoted = self._write(d, "q.lnk", _build_lnk(env_target='"%ARC_M67_ROOT%' + os.sep + 'notepad.exe"'))
                self.assertEqual(read_shortcut_target_path(quoted), os.path.join(d, "notepad.exe"))
                inner_quote = self._write(d, "iq.lnk", _build_lnk(env_target='%ARC_M67_ROOT%' + os.sep + 'a" b.exe'))
                self.assertIsNone(read_shortcut_target_path(inner_quote))

    def test_parser_fails_closed_on_unverifiable_shortcuts(self):
        from executor import read_shortcut_target_path
        with tempfile.TemporaryDirectory() as d:
            tgt = os.path.join(d, "notepad.exe")
            cases = {
                "darwin.lnk": _build_lnk(tgt, darwin=True),
                "network.lnk": _build_lnk(network=True),
                "clsid.lnk": _build_lnk(tgt, clsid_ok=False),
                "truncated.lnk": _build_lnk(tgt)[:90],
                "garbage.lnk": b"not a shortcut at all" * 10,
                "empty.lnk": b"",
                "idlist_only.lnk": _build_lnk(),
                "unexpanded_env.lnk": _build_lnk(env_target="%ARC_M67_UNSET_VAR%\\notepad.exe"),
            }
            for name, data in cases.items():
                with self.subTest(name=name):
                    self.assertIsNone(read_shortcut_target_path(self._write(d, name, data)))
            self.assertIsNone(read_shortcut_target_path(os.path.join(d, "missing.lnk")))

    def test_known_app_shortcut_binding(self):
        import actions as actions_mod
        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            outside = os.path.realpath(tempfile.mkdtemp())
            self.addCleanup(lambda: shutil.rmtree(outside, ignore_errors=True))
            for d, name in ((root, "notepad.exe"), (root, "cmd.exe"), (outside, "notepad.exe")):
                with open(os.path.join(d, name), "wb") as f:
                    f.write(b"MZ")
            good = self._write(root, "Notepad.lnk", _build_lnk(os.path.join(root, "notepad.exe")))
            to_cmd = self._write(root, "Notepad2.lnk", _build_lnk(os.path.join(root, "cmd.exe")))
            escape = self._write(root, "Notepad3.lnk", _build_lnk(os.path.join(outside, "notepad.exe")))
            advertised = self._write(root, "Notepad4.lnk", _build_lnk(os.path.join(root, "notepad.exe"), darwin=True))
            f = actions_mod._known_app_target_binding_error
            self.assertIsNone(f("notepad", good, trusted_roots=(root,)))
            self.assertIn("not an allowed image", f("notepad", to_cmd, trusted_roots=(root,)))
            self.assertIn("escapes trusted roots", f("notepad", escape, trusted_roots=(root,)))
            self.assertIn("could not be verified", f("notepad", advertised, trusted_roots=(root,)))
            # unknown apps are not bound (documented residual)
            self.assertIsNone(f("some unlisted tool", to_cmd, trusted_roots=(root,)))

    def test_chain_with_shortcut_substitution_has_zero_side_effects(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            for name in ("notepad.exe", "powershell.exe"):
                with open(os.path.join(root, name), "wb") as f:
                    f.write(b"MZ")
            evil_lnk = self._write(root, "Calculator.lnk", _build_lnk(os.path.join(root, "powershell.exe")))
            resolver = MagicMock()
            resolver._trusted_roots = (root,)
            mapping = {"notepad": os.path.join(root, "notepad.exe"), "calc": evil_lnk, "calculator": evil_lnk}
            resolver.resolve.side_effect = lambda name: mapping.get(name.strip().lower())
            resolver.is_known_app_or_browser.return_value = True
            engine = ArcEngine(executor=Executor(trusted_roots=(root,)))
            engine.app_resolver = resolver
            engine.planner.app_resolver = resolver
            engine.state = ArcEngine.STATE_ACTIVE
            with patch("executor.subprocess.Popen") as mock_popen, \
                 patch("executor.os.startfile", create=True) as mock_startfile:
                result = engine.process_command_to_result("open notepad then open calc")
            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertIn("powershell.exe", result.message)
            mock_popen.assert_not_called()
            mock_startfile.assert_not_called()


class TestShortcutLaunchesVerifiedTarget(unittest.TestCase):
    """M6.7 audit H1: for a known app the verified .exe behind the shortcut is launched via Popen;
    the .lnk is never handed to the shell, so parser/shell divergence cannot change what runs."""

    def test_known_app_shortcut_launches_verified_exe_not_lnk(self):
        import struct
        from actions import AppLaunchAction
        from execution_engine import ExecutionEngine
        from models import Intent, Plan

        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            np_exe = os.path.join(root, "notepad.exe")
            with open(np_exe, "wb") as f:
                f.write(b"MZ")
            # Divergent shortcut: an IDList (which the shell would prefer) plus LinkInfo -> notepad.exe
            lnk_bytes = bytearray(_build_lnk(np_exe, unicode=False))
            flags = struct.unpack_from("<I", lnk_bytes, 0x14)[0] | 0x1
            struct.pack_into("<I", lnk_bytes, 0x14, flags)
            idl = b"\x14\x00\x1f\x50" + b"\x11" * 16 + b"\x00\x00"
            lnk_bytes[0x4C:0x4C] = struct.pack("<H", len(idl)) + idl
            lnk = os.path.join(root, "Notepad.lnk")
            with open(lnk, "wb") as f:
                f.write(bytes(lnk_bytes))

            resolver = MagicMock()
            resolver._trusted_roots = (root,)
            resolver.resolve.return_value = lnk
            ex = Executor(trusted_roots=(root,))
            action = AppLaunchAction(app_name="notepad", app_resolver=resolver, executor=ex)
            plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "notepad"}), actions=[action], is_valid=True)
            with patch("executor.subprocess.Popen") as mock_popen, \
                 patch("executor.os.startfile", create=True) as mock_startfile, \
                 patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
                ExecutionEngine().execute_plan(plan)

            mock_startfile.assert_not_called()
            # subprocess is one shared module, so the observer's tasklist probe
            # also lands on this mock; count only launch calls.
            launches = [c for c in mock_popen.call_args_list
                        if c.args and c.args[0] and c.args[0][0] != windows_program("tasklist.exe")]
            self.assertEqual(len(launches), 1, launches)
            self.assertEqual(launches[0].args, ([np_exe],))
            self.assertIs(launches[0].kwargs.get("shell"), False)
            for c in mock_popen.call_args_list:
                self.assertNotIn(lnk, list(c.args[0]) if c.args else [])
            self.assertEqual(action.resolved_path, np_exe)



class TestUnknownAppShortcutLaunchesVerifiedTarget(unittest.TestCase):
    """M6.8: shortcuts for apps outside the allowlist are no longer handed to os.startfile. The parsed
    target must be a trusted .exe and that exe is launched via Popen; unreadable shortcuts fail closed
    in Phase 1, so a chain with a bad later shortcut has zero side effects."""

    def _run(self, root, entries):
        """entries: list of (app_name, resolved_path). Returns (result, actions, popen_launches, startfile)."""
        from actions import AppLaunchAction
        from execution_engine import ExecutionEngine
        from models import Intent, Plan

        table = dict(entries)
        resolver = MagicMock()
        resolver._trusted_roots = (root,)
        resolver.resolve.side_effect = lambda name: table.get(name)
        ex = Executor(trusted_roots=(root,))
        acts = [AppLaunchAction(app_name=n, app_resolver=resolver, executor=ex) for n, _ in entries]
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": entries[0][0]}), actions=acts, is_valid=True)
        with patch("executor.subprocess.Popen") as mock_popen, \
             patch("executor.os.startfile", create=True) as mock_startfile, \
             patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
            result = ExecutionEngine().execute_plan(plan)
        launches = [c for c in mock_popen.call_args_list
                    if c.args and c.args[0] and c.args[0][0] != windows_program("tasklist.exe")]
        return result, acts, launches, mock_startfile

    def _touch(self, path):
        with open(path, "wb") as f:
            f.write(b"MZ")
        return path

    def _lnk(self, path, data):
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_unknown_app_shortcut_launches_verified_exe(self):
        import actions as actions_mod
        self.assertIsNone(actions_mod._expected_launch_images("mytool"))
        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            exe = self._touch(os.path.join(root, "mytool.exe"))
            lnk = self._lnk(os.path.join(root, "MyTool.lnk"), _build_lnk(exe))
            _, acts, launches, startfile = self._run(root, [("mytool", lnk)])
            startfile.assert_not_called()
            self.assertEqual(len(launches), 1, launches)
            self.assertEqual(launches[0].args, ([exe],))
            self.assertIs(launches[0].kwargs.get("shell"), False)
            self.assertEqual(acts[0].resolved_path, exe)

    def test_unknown_app_unverifiable_shortcuts_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as outdir:
            root = os.path.realpath(tmpdir)
            outside = os.path.realpath(outdir)
            exe = self._touch(os.path.join(root, "mytool.exe"))
            bat = self._touch(os.path.join(root, "mytool.bat"))
            out_exe = self._touch(os.path.join(outside, "mytool.exe"))
            cases = {
                "advertised": _build_lnk(exe, darwin=True),
                "idlist_only": _build_lnk(),
                "network": _build_lnk(network=True),
                "garbage": b"not a shortcut" * 10,
                "escape_roots": _build_lnk(out_exe),
                "non_exe_target": _build_lnk(bat),
                "missing_target": _build_lnk(os.path.join(root, "gone.exe")),
            }
            for name, data in cases.items():
                with self.subTest(case=name):
                    lnk = self._lnk(os.path.join(root, f"{name}.lnk"), data)
                    result, _, launches, startfile = self._run(root, [("mytool", lnk)])
                    startfile.assert_not_called()
                    self.assertEqual(launches, [])
                    self.assertFalse(result.success)

    def test_chain_with_bad_later_unknown_shortcut_has_zero_side_effects(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            np_exe = self._touch(os.path.join(root, "notepad.exe"))
            tool = self._touch(os.path.join(root, "mytool.exe"))
            bad = self._lnk(os.path.join(root, "MyTool.lnk"), _build_lnk(tool, darwin=True))
            result, _, launches, startfile = self._run(root, [("notepad", np_exe), ("mytool", bad)])
            startfile.assert_not_called()
            self.assertEqual(launches, [])
            self.assertFalse(result.success)


class TestFileOpenLinkTarget(unittest.TestCase):
    """M7.2: a file/folder open target is resolved through links and the REAL target is checked and opened.

    Each test uses a real symlink when the OS allows creating one, otherwise it simulates the link by
    patching os.path.realpath (same code path, no skip)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self._fake_links = {}
        real_realpath = os.path.realpath

        def fake_realpath(p, *a, **k):
            return self._fake_links.get(os.path.abspath(p), None) or real_realpath(p, *a, **k)

        patcher = patch("executor.os.path.realpath", side_effect=fake_realpath)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _file(self, name, data=b"x"):
        path = os.path.join(self.root, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _link(self, name, target):
        link = os.path.join(self.root, name)
        try:
            os.symlink(target, link, target_is_directory=os.path.isdir(target))
        except (OSError, NotImplementedError, AttributeError):
            with open(link, "wb") as f:  # placeholder file, resolved via the patched realpath
                f.write(b"x")
            self._fake_links[os.path.abspath(link)] = target
        return link

    def _action(self, resolved):
        resolver = MagicMock()
        resolver.resolve.return_value = resolved
        executor = MagicMock()
        executor.execute_file.return_value = (True, "Opened file")
        return FileOpenAction(path_ref=os.path.basename(resolved), file_resolver=resolver, executor=executor), executor

    def test_pdf_link_to_executable_rejected_in_validation(self):
        exe = self._file("evil.exe", b"MZ")
        link = self._link("report.pdf", exe)
        action, executor = self._action(link)
        ok, msg = action.validate()
        self.assertFalse(ok)
        self.assertIn("'.exe'", msg)
        self.assertIn("link target", msg)
        ok_exec, _, _ = action.execute()
        self.assertFalse(ok_exec)
        executor.execute_file.assert_not_called()

    def test_exe_named_link_to_pdf_rejected_by_name(self):
        pdf = self._file("real.pdf")
        link = self._link("run.exe", pdf)
        action, executor = self._action(link)
        ok, msg = action.validate()
        self.assertFalse(ok)
        self.assertIn("'.exe'", msg)
        executor.execute_file.assert_not_called()

    def test_link_to_allowed_file_opens_real_target(self):
        txt = self._file("notes.txt")
        link = self._link("alias.pdf", txt)
        action, executor = self._action(link)
        ok, msg = action.validate()
        self.assertTrue(ok, msg)
        self.assertEqual(action.resolved_path, txt)
        ok_exec, _, data = action.execute()
        self.assertTrue(ok_exec)
        executor.execute_file.assert_called_once_with(txt)
        self.assertEqual(data["path"], txt)

    def test_folder_link_resolves_to_real_folder(self):
        folder = os.path.join(self.root, "realdir")
        os.mkdir(folder)
        link = self._link("dirlink", folder)
        action, _ = self._action(link)
        ok, msg = action.validate()
        self.assertTrue(ok, msg)
        self.assertEqual(action.resolved_path, folder)

    def test_executor_blocks_direct_call_through_link(self):
        exe = self._file("evil.exe", b"MZ")
        link = self._link("invoice.pdf", exe)
        with patch("executor.os.startfile", create=True) as mock_start, \
             patch("executor.subprocess.Popen") as mock_popen:
            ok, msg = Executor().execute_file(link)
        self.assertFalse(ok)
        self.assertIn("Execution blocked", msg)
        mock_start.assert_not_called()
        mock_popen.assert_not_called()

    def test_executor_blocks_link_to_allowed_file_not_canonicalized(self):
        # Even an allowed target must be passed canonically: a link name at dispatch means the target
        # changed after validation, so the executor refuses rather than opening something unchecked.
        txt = self._file("notes.txt")
        link = self._link("alias.txt", txt)
        with patch("executor.os.startfile", create=True) as mock_start:
            ok, msg = Executor().execute_file(link)
        self.assertFalse(ok)
        self.assertIn("changed since validation", msg)
        mock_start.assert_not_called()

    def test_swap_to_link_between_validation_and_dispatch_never_opens(self):
        pdf = self._file("report.pdf")
        resolver = MagicMock()
        resolver.resolve.return_value = pdf
        action = FileOpenAction(path_ref="report.pdf", file_resolver=resolver, executor=Executor())
        ok, msg = action.validate()
        self.assertTrue(ok, msg)
        exe = self._file("evil.exe", b"MZ")
        os.remove(pdf)
        self._link("report.pdf", exe)  # same name now points at an executable
        with patch("executor.os.startfile", create=True) as mock_start, \
             patch("executor.subprocess.Popen") as mock_popen:
            ok_exec, msg_exec, _ = action.execute()
        self.assertFalse(ok_exec)
        mock_start.assert_not_called()
        mock_popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
