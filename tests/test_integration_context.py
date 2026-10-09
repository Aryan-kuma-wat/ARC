"""
Integration tests for ARC Context & State Continuity - Milestone 1C
"""

import unittest
from unittest.mock import MagicMock, patch
from arc_engine import ArcEngine
from models import ExecutionResult, ExecutionStatus, VerificationResult


class TestIntegrationContext(unittest.TestCase):

    def setUp(self):
        self.engine = ArcEngine()
        self.engine.process_command("start")  # Activate ARC

    @patch("executor.Executor.execute_app")
    @patch("app_closer.AppCloser.close_app")
    @patch("observer.Observer.observe_state")
    @patch("verifier.Verifier.verify")
    def test_open_app_then_close_it(self, mock_verify, mock_observe, mock_close, mock_launch):
        with patch.dict("os.environ", {}, clear=True):
            self.engine.controller_mode = False
            mock_launch.return_value = (True, "Notepad launched")
            mock_close.return_value = (True, "Closed notepad")
            mock_observe.return_value = {"telemetry_available": True, "process_running": True}
            mock_verify.return_value = VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details="Notepad launched successfully"
            )

            # Step 1: Open notepad
            res1 = self.engine.process_command("open notepad")
            self.assertIn("notepad", res1.lower())
            self.assertEqual(self.engine.context_store.get_context().active_app, "notepad")

            # Step 2: Close it (contextual reference)
            res2 = self.engine.process_command("close it")
            self.assertIn("Closed notepad", res2)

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
        # Empty context, no active app
        res = self.engine.process_command("close it")
        self.assertIn("Could not resolve reference 'it'", res)
        self.assertEqual(self.engine.context_store.get_context().last_execution_status, None)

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
