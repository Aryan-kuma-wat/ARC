"""
Unit tests for ARC M6.2: Truthful Outcome Verification (UWP, FileOpen, WebOpen)
and IntentParser-to-ActionRegistry consistency.

100% offline/mocked; zero live desktop mutations.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import AppLaunchAction, FileOpenAction, WebOpenAction
from app_resolver import AppResolver
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from executor import Executor, validate_trusted_executable_path
from file_resolver import FileResolver
from intent_parser import IntentParser
from models import (
    ExecutionStatus,
    FailureCategory,
    Intent,
    Plan,
    WindowDisplayState,
    WindowInfo,
)
from observer import Observer
from verifier import PAGE_NOT_SEEN, Verifier
from web_resolver import WebResolver
from window_resolver import MockWindowResolver


def _make_hermetic_uwp_resolver(uwp_index):
    res = AppResolver(
        trusted_roots=(),
        app_index={},
        start_menu_roots=[],
        install_roots=[],
        path_dirs=[],
        uwp_index=uwp_index,
        enable_execution_alias=False,
    )
    res._uwp_index = dict(uwp_index)
    return res


class TestM62DynamicUwpVerification(unittest.TestCase):
    """M6.2 Phase 2: Truthful verification for dynamically discovered UWP apps."""

    def test_dynamic_uwp_preserves_aumid_without_fabricating_process_name(self):
        app_res = _make_hermetic_uwp_resolver({"custom music tool": "Vendor.CustomMusicTool_9z1x2c3v!App"})
        action = AppLaunchAction("custom music tool", app_resolver=app_res, executor=MagicMock())
        valid, _ = action.validate()

        self.assertTrue(valid)
        self.assertEqual(action.resolved_path, "uwp:Vendor.CustomMusicTool_9z1x2c3v!App")

        exp = action.get_expected_state()
        self.assertEqual(exp.action_kind, "uwp_launch")
        self.assertEqual(exp.uwp_app_id, "Vendor.CustomMusicTool_9z1x2c3v!App")
        self.assertEqual(exp.uwp_package_family, "Vendor.CustomMusicTool_9z1x2c3v")
        self.assertEqual(exp.uwp_display_name, "custom music tool")
        # Must NOT invent e.g. 'custom music tool.exe' or 'CustomMusicTool.exe'
        self.assertIsNone(exp.process_name)
        self.assertFalse(exp.expect_process_running)

    def test_known_uwp_still_maps_authoritative_process_identity(self):
        app_res = _make_hermetic_uwp_resolver({"calculator": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"})
        action = AppLaunchAction("calculator", app_resolver=app_res, executor=MagicMock())
        action.resolved_path = "uwp:Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"
        exp = action.get_expected_state()
        self.assertEqual(exp.action_kind, "uwp_launch")
        self.assertEqual(exp.process_name, "CalculatorApp.exe")
        self.assertEqual(exp.uwp_package_family, "Microsoft.WindowsCalculator_8wekyb3d8bbwe")

    def test_dynamic_uwp_verified_via_package_process_telemetry(self):
        app_res = _make_hermetic_uwp_resolver({"spotify": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"})
        mock_exec = MagicMock(spec=Executor)
        mock_exec.execute_app.return_value = (True, "Launched UWP application")

        observer = Observer(timeout_seconds=0.05, poll_interval=0.01, launch_settle_seconds=0)
        engine = ExecutionEngine(observer=observer, verifier=Verifier())
        action = AppLaunchAction("spotify", app_resolver=app_res, executor=mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "spotify"}), actions=[action], is_valid=True)

        with patch.object(observer, "_get_running_processes", return_value=[(111, "explorer.exe")]), \
             patch.object(
                 observer,
                 "_query_uwp_package_processes",
                 return_value=[{"pid": 5020, "process_name": "Spotify.exe", "is_shared_host": False}],
             ):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.success)
        self.assertIn("Spotify.exe", result.verification_results[0].details)

    def test_dynamic_uwp_shared_host_window_title_without_package_pid_is_partial_not_success(self):
        app_res = _make_hermetic_uwp_resolver({"my store dashboard": "Contoso.StoreDash_12345abcde!App"})
        mock_exec = MagicMock(spec=Executor)

        win_res = MockWindowResolver()
        def launch_shared_uwp(_path):
            win_res.add_window(WindowInfo(
                hwnd=9001,
                pid=7070,
                title="My Store Dashboard",
                class_name="ApplicationFrameWindow",
                is_visible=True,
                is_responsive=True,
                display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "Launched UWP application")

        mock_exec.execute_app.side_effect = launch_shared_uwp
        observer = Observer(timeout_seconds=0.05, poll_interval=0.01, window_resolver=win_res)
        engine = ExecutionEngine(observer=observer, verifier=Verifier(), window_resolver=win_res)
        action = AppLaunchAction("my store dashboard", app_resolver=app_res, executor=mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "my store dashboard"}), actions=[action], is_valid=True)

        with patch.object(observer, "_get_running_processes", return_value=[(7070, "applicationframehost.exe")]), \
             patch.object(observer, "_query_uwp_package_processes", return_value=[]):
            result = engine.execute_plan(plan)

        # Shared-host window title match alone must NOT masquerade as verified package SUCCESS
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertFalse(result.success)
        self.assertIn("HWND 9001", " ".join(result.verification_results[0].matched_conditions))

    def test_dynamic_uwp_unrelated_desktop_window_display_match_returns_not_verified(self):
        app_res = _make_hermetic_uwp_resolver({"my store dashboard": "Contoso.StoreDash_12345abcde!App"})
        mock_exec = MagicMock(spec=Executor)

        win_res = MockWindowResolver()
        def launch_unrelated(_path):
            win_res.add_window(WindowInfo(
                hwnd=9002,
                pid=9999,  # Unrelated Chrome/Notepad PID, neither package nor ApplicationFrameHost.exe
                title="My Store Dashboard - Google Chrome",
                class_name="Chrome_WidgetWin_1",
                is_visible=True,
                is_responsive=True,
                display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "Launched UWP application")

        mock_exec.execute_app.side_effect = launch_unrelated
        observer = Observer(timeout_seconds=0.05, poll_interval=0.01, window_resolver=win_res)
        engine = ExecutionEngine(observer=observer, verifier=Verifier(), window_resolver=win_res)
        action = AppLaunchAction("my store dashboard", app_resolver=app_res, executor=mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "my store dashboard"}), actions=[action], is_valid=True)

        with patch.object(observer, "_get_running_processes", return_value=[(9999, "chrome.exe")]), \
             patch.object(observer, "_query_uwp_package_processes", return_value=[]):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.success)

    def test_dynamic_uwp_package_pid_and_window_corroboration_returns_success(self):
        app_res = _make_hermetic_uwp_resolver({"spotify": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"})
        mock_exec = MagicMock(spec=Executor)

        win_res = MockWindowResolver()
        def launch_spotify(_path):
            win_res.add_window(WindowInfo(
                hwnd=9003,
                pid=5020,
                title="Spotify Free",
                class_name="Chrome_WidgetWin_0",
                is_visible=True,
                is_responsive=True,
                display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "Launched UWP application")

        mock_exec.execute_app.side_effect = launch_spotify
        observer = Observer(timeout_seconds=0.05, poll_interval=0.01, window_resolver=win_res)
        engine = ExecutionEngine(observer=observer, verifier=Verifier(), window_resolver=win_res)
        action = AppLaunchAction("spotify", app_resolver=app_res, executor=mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "spotify"}), actions=[action], is_valid=True)

        with patch.object(observer, "_get_running_processes", return_value=[(5020, "spotify.exe")]), \
             patch.object(
                 observer,
                 "_query_uwp_package_processes",
                 return_value=[{"pid": 5020, "process_name": "Spotify.exe", "is_shared_host": False}],
             ):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertTrue(result.success)
        self.assertIn("HWND 9003", " ".join(result.verification_results[0].matched_conditions))

    def test_dynamic_uwp_shared_host_only_without_window_returns_not_verified(self):
        app_res = _make_hermetic_uwp_resolver({"contoso board": "Contoso.Board_777!App"})
        mock_exec = MagicMock(spec=Executor)
        mock_exec.execute_app.return_value = (True, "Launched UWP application")

        observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
        engine = ExecutionEngine(observer=observer, verifier=Verifier())
        action = AppLaunchAction("contoso board", app_resolver=app_res, executor=mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "contoso board"}), actions=[action], is_valid=True)

        with patch.object(observer, "_get_running_processes", return_value=[(888, "applicationframehost.exe")]), \
             patch.object(observer, "_query_uwp_package_processes", return_value=[
                 {"pid": 888, "process_name": "ApplicationFrameHost.exe", "is_shared_host": True}
             ]):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.success)
        self.assertIn("shared host", result.message.lower())

    def test_dynamic_uwp_launch_accepted_with_unavailable_telemetry_returns_not_verified(self):
        app_res = _make_hermetic_uwp_resolver({"obscure uwp": "Vendor.Obscure_123!App"})
        mock_exec = MagicMock(spec=Executor)
        mock_exec.execute_app.return_value = (True, "Launched UWP application")

        observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
        engine = ExecutionEngine(observer=observer, verifier=Verifier())
        action = AppLaunchAction("obscure uwp", app_resolver=app_res, executor=mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "obscure uwp"}), actions=[action], is_valid=True)

        with patch.object(observer, "_get_running_processes", return_value=[]), \
             patch.object(observer, "_query_uwp_package_processes", return_value=None):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.success)


class TestM62FileOpenVerification(unittest.TestCase):
    """M6.2 Phase 3: Truthful FileOpen verification distinguishing existence from opening."""

    def test_file_exists_but_viewer_launch_fails_returns_failed(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path = os.path.join(tmp_dir, "notes.txt")
            with open(file_path, "w", encoding="utf-8") as fh:
                fh.write("hello")

            file_res = FileResolver(user_home=tmp_dir)
            mock_exec = MagicMock(spec=Executor)
            mock_exec.execute_file.return_value = (False, "No associated application")

            observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
            engine = ExecutionEngine(observer=observer, verifier=Verifier())
            action = FileOpenAction(path_ref=file_path, file_resolver=file_res, executor=mock_exec)
            plan = Plan(intent=Intent(goal="OPEN_FILE", entities={"path_ref": file_path}), actions=[action], is_valid=True)

            with patch.object(observer, "_get_running_processes", return_value=[]):
                result = engine.execute_plan(plan)

            self.assertEqual(result.status, ExecutionStatus.FAILED)
            self.assertEqual(result.failure_category, FailureCategory.EXECUTION_FAILED)
            self.assertIn("No associated application", result.message)

    def test_file_open_already_running_generic_viewer_returns_not_verified(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path = os.path.join(tmp_dir, "annual_report.txt")
            with open(file_path, "w", encoding="utf-8") as fh:
                fh.write("report")

            file_res = FileResolver(user_home=tmp_dir)
            mock_exec = MagicMock(spec=Executor)
            mock_exec.execute_file.return_value = (True, "Opened file")

            observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
            engine = ExecutionEngine(observer=observer, verifier=Verifier())
            action = FileOpenAction(path_ref=file_path, file_resolver=file_res, executor=mock_exec)
            plan = Plan(intent=Intent(goal="OPEN_FILE", entities={"path_ref": file_path}), actions=[action], is_valid=True)

            # Generic viewer already running with identical PID before & after, no window match
            with patch.object(observer, "_get_running_processes", side_effect=[
                [(4001, "notepad.exe")],
                [(4001, "notepad.exe")],
            ]):
                result = engine.execute_plan(plan)

            self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
            self.assertFalse(result.success)
            self.assertEqual(result.failure_category, FailureCategory.OBSERVATION_FAILED)

    def test_file_open_new_viewer_process_without_target_window_returns_partial(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path = os.path.join(tmp_dir, "annual_report.txt")
            with open(file_path, "w", encoding="utf-8") as fh:
                fh.write("report")

            file_res = FileResolver(user_home=tmp_dir)
            mock_exec = MagicMock(spec=Executor)
            mock_exec.execute_file.return_value = (True, "Opened file")

            observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
            engine = ExecutionEngine(observer=observer, verifier=Verifier())
            action = FileOpenAction(path_ref=file_path, file_resolver=file_res, executor=mock_exec)
            plan = Plan(intent=Intent(goal="OPEN_FILE", entities={"path_ref": file_path}), actions=[action], is_valid=True)

            with patch.object(observer, "_get_running_processes", side_effect=[
                [(100, "explorer.exe")],
                [(100, "explorer.exe"), (4550, "notepad.exe")],
            ]):
                result = engine.execute_plan(plan)

            self.assertEqual(result.status, ExecutionStatus.PARTIAL)
            self.assertFalse(result.success)
            self.assertTrue(result.verification_results[0].verified)
            self.assertIn("could not be independently confirmed", result.verification_results[0].details)

    def test_file_open_with_matching_viewer_window_returns_success(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path = os.path.join(tmp_dir, "annual_report.txt")
            with open(file_path, "w", encoding="utf-8") as fh:
                fh.write("report")

            file_res = FileResolver(user_home=tmp_dir)
            mock_exec = MagicMock(spec=Executor)
            mock_exec.execute_file.return_value = (True, "Opened file")

            win_res = MockWindowResolver()
            observer = Observer(timeout_seconds=0.05, poll_interval=0.01, window_resolver=win_res)
            engine = ExecutionEngine(observer=observer, verifier=Verifier(), window_resolver=win_res)
            action = FileOpenAction(path_ref=file_path, file_resolver=file_res, executor=mock_exec)
            plan = Plan(intent=Intent(goal="OPEN_FILE", entities={"path_ref": file_path}), actions=[action], is_valid=True)

            def launch_side_effect(_path):
                win_res.add_window(WindowInfo(
                    hwnd=5501,
                    pid=4550,
                    title="annual_report.txt - Notepad",
                    class_name="Notepad",
                    is_visible=True,
                    is_responsive=True,
                    display_state=WindowDisplayState.NORMAL,
                    is_foreground=True,
                ))
                return (True, "Opened file")

            mock_exec.execute_file.side_effect = launch_side_effect

            with patch.object(observer, "_get_running_processes", side_effect=[
                [],
                [(4550, "notepad.exe")],
            ]):
                result = engine.execute_plan(plan)

            self.assertEqual(result.status, ExecutionStatus.SUCCESS)
            self.assertTrue(result.success)
            self.assertIn("document contents not inspected", result.verification_results[0].details.lower())

    def test_file_open_multiple_matches_still_blocked(self):
        with tempfile.TemporaryDirectory() as tmp_home:
            desk = os.path.join(tmp_home, "Desktop")
            docs = os.path.join(tmp_home, "Documents")
            os.makedirs(desk, exist_ok=True)
            os.makedirs(docs, exist_ok=True)
            for d in (desk, docs):
                with open(os.path.join(d, "budget.txt"), "w", encoding="utf-8") as fh:
                    fh.write("1")

            file_res = FileResolver(user_home=tmp_home)
            action = FileOpenAction(path_ref="budget.txt", file_resolver=file_res, executor=MagicMock())
            valid, msg = action.validate()
            self.assertFalse(valid)
            self.assertIn("Ambiguous file reference", msg)

    def test_file_open_ignores_background_os_daemon_processes(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path = os.path.join(tmp_dir, "annual_report.txt")
            with open(file_path, "w", encoding="utf-8") as fh:
                fh.write("report")

            file_res = FileResolver(user_home=tmp_dir)
            mock_exec = MagicMock(spec=Executor)
            mock_exec.execute_file.return_value = (True, "Opened file")

            observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
            engine = ExecutionEngine(observer=observer, verifier=Verifier())
            action = FileOpenAction(path_ref=file_path, file_resolver=file_res, executor=mock_exec)
            plan = Plan(intent=Intent(goal="OPEN_FILE", entities={"path_ref": file_path}), actions=[action], is_valid=True)

            # Random OS daemons (svchost.exe, conhost.exe) appearing must NOT fake a viewer launch
            with patch.object(observer, "_get_running_processes", side_effect=[
                [(100, "explorer.exe")],
                [(100, "explorer.exe"), (901, "svchost.exe"), (902, "conhost.exe")],
            ]):
                result = engine.execute_plan(plan)

            self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
            self.assertFalse(result.success)


class TestM62WebOpenVerification(unittest.TestCase):
    """M6.2 Phase 4: Truthful WebOpen verification without claiming page rendering from process presence."""

    def _build_web_action(self, target_url: str, browser_path: str, mock_exec: MagicMock) -> WebOpenAction:
        mock_web_res = MagicMock(spec=WebResolver)
        mock_web_res.resolve.return_value = (target_url, browser_path)
        return WebOpenAction(website_ref=target_url, web_resolver=mock_web_res, executor=mock_exec)

    def test_web_open_already_running_browser_without_target_window_returns_not_verified(self):
        browser_path = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
        target_url = "https://Example.COM/Docs?Tab=Api#Top"
        mock_exec = MagicMock(spec=Executor)
        mock_exec.execute_website.return_value = (True, "Opened in browser")

        observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
        engine = ExecutionEngine(observer=observer, verifier=Verifier())
        action = self._build_web_action(target_url, browser_path, mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_WEBSITE", entities={"website": target_url}), actions=[action], is_valid=True)

        with patch.object(observer, "is_process_running", return_value=True), \
             patch.object(observer, "_get_running_processes", side_effect=[
                 [(3100, "msedge.exe")],
                 [(3100, "msedge.exe")],
             ]):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.success)
        self.assertEqual(result.observations[0]["telemetry"]["url_domain"], target_url)
        self.assertIn("already running", result.message.lower())

    def test_web_open_handed_to_an_open_browser_is_partial_only_when_the_started_process_ended_well(self):
        """The process ARC started can end before the process list is read; only its exit code 0 counts."""
        def ends_with(code):
            return subprocess.Popen([sys.executable, "-c", f"raise SystemExit({code})"])

        still_running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(still_running.wait)
        self.addCleanup(still_running.kill)
        fake = MagicMock()
        fake.wait.return_value = 0
        for name, process, timeout, expected in (
            ("ended well", ends_with(0), 30.0, ExecutionStatus.PARTIAL),
            ("ended with an error", ends_with(3), 30.0, ExecutionStatus.NOT_VERIFIED),
            ("still running", still_running, 0.05, ExecutionStatus.NOT_VERIFIED),
            ("not a real process", fake, 0.05, ExecutionStatus.NOT_VERIFIED),
            ("no process", None, 0.05, ExecutionStatus.NOT_VERIFIED),
        ):
            with self.subTest(name):
                mock_exec = MagicMock(spec=Executor, last_browser_process=process)
                mock_exec.execute_website.return_value = (True, "Opened in browser")
                observer = Observer(timeout_seconds=timeout, poll_interval=0.01)
                action = self._build_web_action("http://127.0.0.1/x", "C:/Edge/msedge.exe", mock_exec)
                with patch.object(observer, "is_process_running", return_value=True), \
                     patch.object(observer, "_get_running_processes", return_value=[(3100, "msedge.exe")]):
                    result = ExecutionEngine(observer=observer, verifier=Verifier()).execute_plan(
                        Plan(intent=Intent(goal="OPEN_WEBSITE"), actions=[action], is_valid=True))
                self.assertEqual(result.status, expected, result.message)
                self.assertFalse(result.success, "the page itself is never confirmed")

    def test_web_open_fresh_browser_launch_without_target_window_returns_partial(self):
        browser_path = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
        target_url = "https://github.com/ARC"
        mock_exec = MagicMock(spec=Executor)
        mock_exec.execute_website.return_value = (True, "Opened in browser")

        observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
        engine = ExecutionEngine(observer=observer, verifier=Verifier())
        action = self._build_web_action(target_url, browser_path, mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_WEBSITE", entities={"website": target_url}), actions=[action], is_valid=True)

        with patch.object(observer, "is_process_running", return_value=True), \
             patch.object(observer, "_get_running_processes", side_effect=[
                 [],
                 [(3200, "msedge.exe")],
             ]):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertFalse(result.success)
        self.assertIn("could not be confirmed", result.verification_results[0].details.lower())
        self.assertEqual(result.verification_results[0].unmatched_conditions, [PAGE_NOT_SEEN])  # activity_report reads it
        self.assertEqual(result.observations[0]["telemetry"]["url_domain"], target_url)

    def test_web_open_hostname_title_match_returns_partial_not_exact_url_success(self):
        browser_path = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
        target_url = "https://docs.python.org/3/"
        mock_exec = MagicMock(spec=Executor)

        win_res = MockWindowResolver()
        observer = Observer(timeout_seconds=0.05, poll_interval=0.01, window_resolver=win_res)
        engine = ExecutionEngine(observer=observer, verifier=Verifier(), window_resolver=win_res)
        action = self._build_web_action(target_url, browser_path, mock_exec)
        action.validate()
        exp = action.get_expected_state()
        # Subdomain prefix 'docs' must NOT become a generic title match keyword
        self.assertEqual(exp.expected_title_keywords, ("docs.python.org",))

        plan = Plan(intent=Intent(goal="OPEN_WEBSITE", entities={"website": target_url}), actions=[action], is_valid=True)

        def launch_site(_url, _bpath):
            win_res.add_window(WindowInfo(
                hwnd=7701,
                pid=3300,
                title="3.13 Documentation - docs.python.org - Microsoft Edge",
                class_name="Chrome_WidgetWin_1",
                is_visible=True,
                is_responsive=True,
                display_state=WindowDisplayState.NORMAL,
                is_foreground=True,
            ))
            return (True, "Opened in browser")

        mock_exec.execute_website.side_effect = launch_site

        with patch.object(observer, "is_process_running", return_value=True), \
             patch.object(observer, "_get_running_processes", side_effect=[
                 [],
                 [(3300, "msedge.exe")],
             ]):
            result = engine.execute_plan(plan)

        # Hostname/title match alone cannot prove exact URL acceptance -> PARTIAL, never SUCCESS
        self.assertEqual(result.status, ExecutionStatus.PARTIAL)
        self.assertEqual(result.verification_results[0].unmatched_conditions, [PAGE_NOT_SEEN])  # activity_report reads it
        self.assertFalse(result.success)
        self.assertEqual(result.observations[0]["telemetry"]["url_domain"], target_url)
        self.assertIn("exact url acceptance", result.verification_results[0].details.lower())

    def test_web_open_ignores_unrelated_non_browser_window_title(self):
        browser_path = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
        target_url = "https://docs.python.org/3/"
        mock_exec = MagicMock(spec=Executor)
        mock_exec.execute_website.return_value = (True, "Opened in browser")

        win_res = MockWindowResolver()
        win_res.add_window(WindowInfo(
            hwnd=8801,
            pid=9999,  # Notepad, NOT msedge.exe
            title="notes on docs.python.org - Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        observer = Observer(timeout_seconds=0.05, poll_interval=0.01, window_resolver=win_res)
        engine = ExecutionEngine(observer=observer, verifier=Verifier(), window_resolver=win_res)
        action = self._build_web_action(target_url, browser_path, mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_WEBSITE", entities={"website": target_url}), actions=[action], is_valid=True)

        with patch.object(observer, "is_process_running", return_value=True), \
             patch.object(observer, "_get_running_processes", side_effect=[
                 [(3300, "msedge.exe"), (9999, "notepad.exe")],
                 [(3300, "msedge.exe"), (9999, "notepad.exe")],
             ]):
            result = engine.execute_plan(plan)

        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.success)
        self.assertFalse(result.observations[0]["telemetry"]["web_outcome"]["window_matched"])

    def test_web_open_exact_url_confirmed_telemetry_only_yields_success(self):
        verifier = Verifier()
        browser_path = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
        target_url = "https://docs.python.org/3/library/pathlib.html"
        action = self._build_web_action(target_url, browser_path, MagicMock(spec=Executor))
        action.validate()
        exp = action.get_expected_state()

        # Matching confirmed exact URL -> SUCCESS
        obs_exact = {
            "telemetry_available": True,
            "process_checked": "msedge.exe",
            "process_running": True,
            "url_domain": target_url,
            "action_kind": "web_open",
            "web_outcome": {
                "url_domain": target_url,
                "browser_process": "msedge.exe",
                "process_telemetry_available": True,
                "browser_already_running": False,
                "new_browser_pid": True,
                "window_matched": True,
                "exact_url_confirmed": True,
                "confirmed_url": target_url,
            },
        }
        res_ok = verifier.verify(exp, obs_exact, "WebOpen")
        self.assertEqual(res_ok.status, ExecutionStatus.SUCCESS)
        self.assertTrue(res_ok.verified)

        # Confirmed URL differs from requested exact URL -> PARTIAL (never false SUCCESS)
        obs_mismatch = dict(obs_exact)
        obs_mismatch["web_outcome"] = dict(obs_exact["web_outcome"], confirmed_url="https://docs.python.org/404")
        res_mismatch = verifier.verify(exp, obs_mismatch, "WebOpen")
        self.assertEqual(res_mismatch.status, ExecutionStatus.PARTIAL)


class TestM641NativeAppLaunchDelta(unittest.TestCase):
    """M6.4.1: native app launch SUCCESS requires a NEW PID absent from the pre-execution baseline."""

    def _run(self, proc_side_effect, running=True):
        tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="arc_m641_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp_dir, ignore_errors=True))
        np_path = os.path.join(tmp_dir, "notepad.exe")
        with open(np_path, "wb") as fh:
            fh.write(b"MZ")
        resolver = AppResolver(
            trusted_roots=(tmp_dir,), app_index={"notepad": np_path}, start_menu_roots=[],
            install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False,
        )
        mock_exec = MagicMock(spec=Executor)
        mock_exec.execute_app.return_value = (True, "Launched application")
        # M6.9: Phase 1 asks the executor to check the path against its own roots (same temp root here).
        mock_exec.prevalidate_launch_path.side_effect = (
            lambda p: validate_trusted_executable_path(p, trusted_roots=(tmp_dir,))
        )
        observer = Observer(timeout_seconds=0.05, poll_interval=0.01)
        engine = ExecutionEngine(observer=observer, verifier=Verifier())
        action = AppLaunchAction(app_name="notepad", app_resolver=resolver, executor=mock_exec)
        plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "notepad"}), actions=[action], is_valid=True)
        with patch.object(observer, "_get_running_processes", side_effect=proc_side_effect), \
             patch.object(observer, "_check_process_running_once", return_value=running):
            result = engine.execute_plan(plan)
        return result, mock_exec

    def test_expected_state_requires_launch_delta(self):
        tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="arc_m641_es_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp_dir, ignore_errors=True))
        np_path = os.path.join(tmp_dir, "notepad.exe")
        with open(np_path, "wb") as fh:
            fh.write(b"MZ")
        resolver = AppResolver(
            trusted_roots=(tmp_dir,), app_index={"notepad": np_path}, start_menu_roots=[],
            install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False,
        )
        es = AppLaunchAction(app_name="notepad", app_resolver=resolver, executor=MagicMock(spec=Executor)).get_expected_state()
        self.assertEqual(es.action_kind, "app_launch")
        self.assertTrue(es.requires_launch_delta_for_success)
        self.assertEqual(es.process_name.lower(), "notepad.exe")

    def test_preexisting_notepad_only_is_not_success(self):
        result, mock_exec = self._run([[(4, "system"), (4242, "notepad.exe")], [(4, "system"), (4242, "notepad.exe")], [(4, "system"), (4242, "notepad.exe")]])
        mock_exec.execute_app.assert_called_once()
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertFalse(result.success)

    def test_store_notepad_handoff_new_pid_is_success(self):
        # System32 notepad.exe hands off: a NEW pid with image 'Notepad.exe' (lower-cased by tasklist parsing)
        result, _ = self._run([[(100, "explorer.exe")], [(100, "explorer.exe"), (7777, "notepad.exe")], [(100, "explorer.exe"), (7777, "notepad.exe")]])
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)

    def test_new_pid_alongside_preexisting_is_success(self):
        result, _ = self._run([[(4, "system"), (4242, "notepad.exe")], [(4, "system"), (4242, "notepad.exe"), (4243, "notepad.exe")], [(4, "system"), (4242, "notepad.exe"), (4243, "notepad.exe")]])
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)

    def test_baseline_unavailable_is_not_verified_never_success(self):
        result, _ = self._run([None, [(4, "system"), (7777, "notepad.exe")]])
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(result.failure_category, FailureCategory.OBSERVATION_FAILED)

    def test_post_snapshot_unavailable_is_not_verified(self):
        result, _ = self._run([[(4, "system")], None])
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(result.failure_category, FailureCategory.OBSERVATION_FAILED)

    def test_no_process_after_launch_still_failed(self):
        result, _ = self._run([[(4, "system")], [(4, "system")]], running=False)
        self.assertEqual(result.status, ExecutionStatus.FAILED)

    def test_empty_baseline_fails_closed_not_success(self):
        # M6.4.3 A1: [] means unparseable tasklist output, not "nothing running"
        result, _ = self._run([[], [(4, "system"), (4242, "notepad.exe")]])
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(result.failure_category, FailureCategory.OBSERVATION_FAILED)

    def test_empty_post_snapshot_fails_closed(self):
        result, _ = self._run([[(4, "system")], []])
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(result.failure_category, FailureCategory.OBSERVATION_FAILED)

    def test_transient_stub_pid_that_exits_is_not_success(self):
        # M6.4.3 A2: System32 stub appears then exits (handoff to an already-running Store Notepad)
        result, _ = self._run([
            [(4, "system"), (4242, "notepad.exe")],
            [(4, "system"), (4242, "notepad.exe"), (5555, "notepad.exe")],
            [(4, "system"), (4242, "notepad.exe")],
        ])
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
        self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)

    def test_liveness_recheck_unavailable_is_not_verified(self):
        for confirm in (None, []):
            with self.subTest(confirm=confirm):
                result, _ = self._run([[(4, "system")], [(4, "system"), (7777, "notepad.exe")], confirm])
                self.assertEqual(result.status, ExecutionStatus.NOT_VERIFIED)
                self.assertEqual(result.failure_category, FailureCategory.OBSERVATION_FAILED)

    def test_observer_rejects_invalid_settle(self):
        for bad in (-1, float("nan"), float("inf"), True, "0.5", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Observer(launch_settle_seconds=bad)

    def test_store_pid_first_seen_in_liveness_recheck_is_success(self):
        # M6.5 audit C1: stub 5555 visible right after launch, gone at re-check, real Store PID 6666 appears
        result, _ = self._run([
            [(4, "system")],
            [(4, "system"), (5555, "notepad.exe")],
            [(4, "system"), (6666, "notepad.exe")],
        ])
        self.assertEqual(result.status, ExecutionStatus.SUCCESS)

    def test_preexisting_pid_alone_in_recheck_is_not_success(self):
        result, _ = self._run([
            [(4, "system"), (4242, "notepad.exe")],
            [(4, "system"), (4242, "notepad.exe"), (5555, "notepad.exe")],
            [(4, "system"), (4242, "notepad.exe")],
        ])
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)

    def test_verifier_rejects_missing_delta_even_if_flag_cleared_but_kind_set(self):
        from models import ExpectedState
        es = ExpectedState(process_name="notepad.exe", action_kind="app_launch", requires_launch_delta_for_success=False)
        obs = {"telemetry_available": True, "process_running": True, "app_launch_outcome": None}
        self.assertEqual(Verifier().verify(es, obs, "AppLaunch").status, ExecutionStatus.NOT_VERIFIED)

    def test_verifier_rejects_missing_delta_even_if_kind_cleared_but_flag_set(self):
        from models import ExpectedState
        es = ExpectedState(process_name="notepad.exe", action_kind=None, requires_launch_delta_for_success=True)
        obs = {"telemetry_available": True, "process_running": True,
               "app_launch_outcome": {"process_telemetry_available": True, "new_pid": False, "new_pids": []}}
        self.assertEqual(Verifier().verify(es, obs, "AppLaunch").status, ExecutionStatus.NOT_VERIFIED)


class TestAppThatWasAlreadyOpen(unittest.TestCase):
    """M46: opening an app that is open already usually starts no new process. That is partly confirmed at best."""

    def launch(self, before, after, *windows):
        from types import SimpleNamespace
        from models import ExpectedState
        desktop = MagicMock()
        desktop.enumerate_windows.return_value = [
            SimpleNamespace(hwnd=1, pid=pid, title=title, class_name="x", is_visible=visible, is_responsive=True)
            for pid, title, visible in windows]
        observer = Observer(window_resolver=desktop, launch_settle_seconds=0)
        state = ExpectedState(process_name="Chrome.exe", action_kind="app_launch", requires_launch_delta_for_success=True)
        with patch.object(observer, "_get_running_processes", return_value=after):
            outcome = observer._observe_app_launch_outcome(state, {"processes": before})
        return Verifier().verify(state, {"telemetry_available": True, "process_running": True, "app_launch_outcome": outcome},
                                 "AppLaunch").status

    def test_only_a_visible_window_of_the_running_app_counts(self):
        old = [(4, "system"), (42, "chrome.exe"), (50, "other.exe")]
        for windows, status in (([(42, "New Tab", True)], ExecutionStatus.PARTIAL), ([], ExecutionStatus.NOT_VERIFIED),
                                ([(42, "New Tab", False)], ExecutionStatus.NOT_VERIFIED),
                                ([(42, " ", True)], ExecutionStatus.NOT_VERIFIED),
                                ([(50, "Chrome", True)], ExecutionStatus.NOT_VERIFIED)):
            self.assertEqual(self.launch(old, old, *windows), status, windows)

    def test_a_new_process_is_still_what_success_means(self):
        old, new = [(4, "system"), (42, "chrome.exe")], [(4, "system"), (42, "chrome.exe"), (43, "chrome.exe")]
        self.assertEqual(self.launch(old, new, (42, "New Tab", True)), ExecutionStatus.SUCCESS)
        self.assertEqual(self.launch([], old, (42, "New Tab", True)), ExecutionStatus.NOT_VERIFIED)
        self.assertEqual(self.launch([(4, "system")], [(4, "system")], (42, "New Tab", True)), ExecutionStatus.NOT_VERIFIED)


class TestM62IntentToActionConsistency(unittest.TestCase):
    """M6.2 Phase 5: Explicit classification of every IntentParser goal vs ActionRegistry."""

    def test_every_parser_recognized_intent_is_classified_in_registry_table(self):
        registry = ActionRegistry()
        table = registry.get_intent_capability_table()

        all_parser_intents = set(IntentParser.get_all_intent_goals())
        self.assertEqual(set(table.keys()), all_parser_intents)

        for goal in all_parser_intents:
            info = registry.classify_intent_goal(goal)
            self.assertIn(
                info["classification"],
                {"supported", "system", "unsupported_recognized", "rejected_control", "unknown"},
                f"Unexpected classification for {goal}: {info}",
            )
            if info["classification"] == "supported":
                self.assertTrue(info["registered"], f"Supported goal {goal} must map to a registered action")

    def test_supported_intents_map_to_registered_actions(self):
        registry = ActionRegistry()
        expected_actions = {
            "OPEN_APP": "AppLaunch",
            "OPEN_FILE": "FileOpen",
            "OPEN_WEBSITE": "WebOpen",
            "OPEN_IN_BROWSER": "WebOpen",
            "CREATE_NEW_FILE": "CreateFilePrepare",
            "CLOSE": "AppClose",
            "CLOSE_APP": "AppClose",
        }
        for goal, expected_action_name in expected_actions.items():
            info = registry.classify_intent_goal(goal)
            self.assertEqual(info["classification"], "supported")
            self.assertEqual(info["action"], expected_action_name)
            self.assertTrue(registry.is_registered(expected_action_name))

    def test_unsupported_recognized_intents_fail_explicitly_without_silent_routing(self):
        clean_env = {k: v for k, v in os.environ.items() if k != "ANTIGRAVITY_AGENT"}
        with patch.dict(os.environ, clean_env, clear=True):
            registry = ActionRegistry()
            engine = ArcEngine()
            engine.state = ArcEngine.STATE_ACTIVE

            unsupported_commands = [
                ("save file", IntentParser.INTENT_SAVE_FILE),
                ("new tab", IntentParser.INTENT_NEW_TAB),
                ("close tab", IntentParser.INTENT_CLOSE_TAB),
                ("minimize", IntentParser.INTENT_MINIMIZE),
                ("maximize", IntentParser.INTENT_MAXIMIZE),
                ("copy", IntentParser.INTENT_COPY),
                ("paste", IntentParser.INTENT_PASTE),
                ("undo", IntentParser.INTENT_UNDO),
                ("redo", IntentParser.INTENT_REDO),
            ]

            parser = IntentParser()
            for cmd, expected_goal in unsupported_commands:
                with self.subTest(command=cmd):
                    parsed = parser.parse(cmd)
                    self.assertEqual(parsed.goal, expected_goal)
                    self.assertEqual(registry.create_action(parsed), [])

                    info = registry.classify_intent_goal(expected_goal)
                    self.assertEqual(info["classification"], "unsupported_recognized")

                    result = engine.process_command_to_result(cmd)
                    self.assertEqual(result.status, ExecutionStatus.FAILED)
                    self.assertEqual(result.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
                    self.assertIn("Unsupported action goal", result.message)

    def test_negated_and_unknown_semantics_remain_unchanged(self):
        parser = IntentParser()
        engine = ArcEngine()
        engine.state = ArcEngine.STATE_ACTIVE

        neg_intent = parser.parse("don't open notepad")
        self.assertEqual(neg_intent.goal, IntentParser.INTENT_NEGATED)
        neg_res = engine.process_command_to_result("don't open notepad")
        self.assertEqual(neg_res.status, ExecutionStatus.FAILED)
        self.assertIn("Negated commands are not supported", neg_res.message)

        unk_intent = parser.parse("!!!")
        self.assertEqual(unk_intent.goal, IntentParser.INTENT_UNKNOWN)
        unk_res = engine.process_command_to_result("!!!")
        self.assertEqual(unk_res.status, ExecutionStatus.FAILED)


if __name__ == "__main__":
    unittest.main()
