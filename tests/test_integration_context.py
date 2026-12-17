"""
Integration tests for ARC Context & State Continuity - Milestone 1C
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from app_resolver import AppResolver
from arc_engine import ArcEngine
from models import ExecutionResult, ExecutionStatus, VerificationResult
from tests.hermetic_support import use_executor_trusting


def _build_hermetic_app_resolver(testcase: unittest.TestCase) -> AppResolver:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_apps_")
    testcase.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
    exe_names = ("notepad.exe", "calc.exe", "cmd.exe", "chrome.exe", "msedge.exe", "Code.exe", "WINWORD.EXE")
    for name in exe_names:
        with open(os.path.join(tmp_dir, name), "wb") as f:
            f.write(b"MZ")
    return AppResolver(
        trusted_roots=(tmp_dir,),
        app_index={
            "notepad": os.path.join(tmp_dir, "notepad.exe"),
            "calc": os.path.join(tmp_dir, "calc.exe"),
            "calculator": os.path.join(tmp_dir, "calc.exe"),
            "cmd": os.path.join(tmp_dir, "cmd.exe"),
            "command prompt": os.path.join(tmp_dir, "cmd.exe"),
            "chrome": os.path.join(tmp_dir, "chrome.exe"),
            "google chrome": os.path.join(tmp_dir, "chrome.exe"),
            "edge": os.path.join(tmp_dir, "msedge.exe"),
            "microsoft edge": os.path.join(tmp_dir, "msedge.exe"),
            "visual studio code": os.path.join(tmp_dir, "Code.exe"),
            "word": os.path.join(tmp_dir, "WINWORD.EXE"),
            "microsoft word": os.path.join(tmp_dir, "WINWORD.EXE"),
        },
        start_menu_roots=[],
        install_roots=[],
        path_dirs=[],
        uwp_index={},
        enable_execution_alias=False,
    )


class TestIntegrationContext(unittest.TestCase):

    def setUp(self):
        self._hermetic_app_resolver = _build_hermetic_app_resolver(self)
        self.engine = ArcEngine()
        self.engine.app_resolver = self._hermetic_app_resolver
        self.engine.planner.app_resolver = self._hermetic_app_resolver
        use_executor_trusting(self.engine, self._hermetic_app_resolver)
        self.engine.process_command("start")  # Activate ARC

    @patch("executor.Executor.execute_app")
    @patch("app_closer.AppCloser.close_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_open_app_then_close_it(self, mock_verify, mock_observe, mock_close, mock_launch):
        from models import WindowDisplayState, WindowInfo
        from window_resolver import MockWindowResolver

        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict("os.environ", clean_env, clear=True):
            wr = MockWindowResolver()
            engine = ArcEngine(allow_close=True, window_resolver=wr)
            engine.app_resolver = self._hermetic_app_resolver
            engine.planner.app_resolver = self._hermetic_app_resolver
            use_executor_trusting(engine, self._hermetic_app_resolver)
            engine.process_command("start")
            engine.controller_mode = False

            def _launch_with_fg(*args, **kwargs):
                wr.add_window(WindowInfo(
                    hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
                    is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
                    is_foreground=True,
                ))
                return (True, "Notepad launched")

            mock_launch.side_effect = _launch_with_fg
            mock_observe.return_value = {"telemetry_available": True, "process_running": True}
            mock_verify.return_value = VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details="Verified"
            )

            # Step 1: Open notepad
            res1 = engine.process_command("open notepad")
            self.assertIn("notepad", res1.lower())
            self.assertEqual(engine.context_store.get_context().active_app, "notepad")

            # Step 2: Close it resolves through fresh foreground WindowCloseAction (never AppCloser)
            res2 = engine.process_command_to_result("close it")
            self.assertEqual(res2.status, ExecutionStatus.SUCCESS)
            self.assertIsNone(wr.get_window_by_hwnd(101))
            mock_close.assert_not_called()

    @patch("executor.Executor.execute_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_partial_create_file_preserves_active_app_context(self, mock_verify, mock_observe, mock_launch):
        mock_launch.return_value = (True, "Word launched")
        mock_observe.return_value = {"telemetry_available": True, "process_running": True}
        # PARTIAL status returned for create_new_file in Milestone 1A/1B
        mock_verify.return_value = VerificationResult(
            verified=True,
            status=ExecutionStatus.PARTIAL,
            category=None,
            details="Word opened/prepared for creating a new file."
        )

        # Step 1: open new file in word
        res1 = self.engine.process_command("open new file in word")
        self.assertIn("Word", res1)

        ctx = self.engine.context_store.get_context()
        self.assertEqual(ctx.active_app, "word")
        # Ensure goal completion fact is NOT stored
        self.assertFalse(hasattr(ctx, "new_document_created"))

    def test_unresolved_context_reference_stops_execution(self):
        # Normal mode (isolate ANTIGRAVITY_AGENT locally); empty context, no active app
        import os
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict("os.environ", clean_env, clear=True):
            orig_cm = self.engine.controller_mode
            self.engine.controller_mode = False
            try:
                res = self.engine.process_command("close it")
                self.assertIn("unavailable", res.lower())
                self.assertEqual(self.engine.context_store.get_context().last_execution_status, None)
            finally:
                self.engine.controller_mode = orig_cm

    def test_ambiguous_context_reference_presents_candidates(self):
        # Manually populate ambiguous context
        ctx = self.engine.context_store.get_context()
        ctx.active_app = "notepad"
        ctx.last_referenced_file = "report.docx"

        res = self.engine.process_command("open it")
        self.assertIn("Which item do you mean by 'it'?", res)
        self.assertIn("notepad", res)
        self.assertIn("report.docx", res)


if __name__ == "__main__":
    unittest.main()
