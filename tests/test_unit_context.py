"""
Unit tests for ARC ContextStore component - Milestone 1C
"""

import unittest
from models import Context, Intent, ExecutionResult, ExecutionStatus
from context_store import ContextStore


class TestContextStore(unittest.TestCase):

    def setUp(self):
        self.store = ContextStore(max_history=5)

    def test_initial_context_state(self):
        ctx = self.store.get_context()
        self.assertIsNone(ctx.active_app)
        self.assertIsNone(ctx.last_opened_app)
        self.assertIsNone(ctx.last_opened_browser)
        self.assertIsNone(ctx.last_referenced_file)
        self.assertIsNone(ctx.last_referenced_website)
        self.assertEqual(ctx.recent_commands, [])

    def test_update_from_execution_success_app(self):
        intent = Intent(
            goal="OPEN_APP",
            entities={"target_app": "notepad"},
            raw_command="open notepad"
        )
        result = ExecutionResult(
            status=ExecutionStatus.SUCCESS,
            message="Notepad launched successfully",
            trace_id="trace-101"
        )
        self.store.update_from_execution(result, intent)
        ctx = self.store.get_context()

        self.assertEqual(ctx.active_app, "notepad")
        self.assertEqual(ctx.last_opened_app, "notepad")
        self.assertEqual(ctx.last_execution_status, ExecutionStatus.SUCCESS)
        self.assertEqual(ctx.last_trace_id, "trace-101")
        self.assertEqual(ctx.recent_commands, ["open notepad"])

    def test_update_from_execution_partial_create_file(self):
        """
        PARTIAL status updates verified intermediate facts (e.g. target_app = 'word')
        but MUST NOT record full goal completion.
        """
        intent = Intent(
            goal="CREATE_NEW_FILE",
            entities={"target_app": "word"},
            raw_command="open new file in word"
        )
        result = ExecutionResult(
            status=ExecutionStatus.PARTIAL,
            message="Word opened/prepared for creating a new file.",
            trace_id="trace-102"
        )
        self.store.update_from_execution(result, intent)
        ctx = self.store.get_context()

        # Active app updated as intermediate fact
        self.assertEqual(ctx.active_app, "word")
        self.assertEqual(ctx.last_opened_app, "word")
        # Ensure no goal completion boolean exists
        self.assertFalse(hasattr(ctx, "new_document_created"))

    def test_update_from_execution_failed_does_not_update_verified_facts(self):
        intent = Intent(
            goal="OPEN_APP",
            entities={"target_app": "nonexistent_app"},
            raw_command="open nonexistent_app"
        )
        result = ExecutionResult(
            status=ExecutionStatus.FAILED,
            message="Application not found",
            trace_id="trace-103"
        )
        self.store.update_from_execution(result, intent)
        ctx = self.store.get_context()

        self.assertIsNone(ctx.active_app)
        self.assertIsNone(ctx.last_opened_app)
        self.assertEqual(ctx.last_execution_status, ExecutionStatus.FAILED)

    def test_update_from_execution_blocked_does_not_update_verified_facts(self):
        intent = Intent(
            goal="OPEN_APP",
            entities={"target_app": "notepad"},
            raw_command="open notepad"
        )
        result = ExecutionResult(
            status=ExecutionStatus.BLOCKED,
            message="Execution safety blocked",
            trace_id="trace-104"
        )
        self.store.update_from_execution(result, intent)
        ctx = self.store.get_context()

        self.assertIsNone(ctx.active_app)
        self.assertEqual(ctx.last_execution_status, ExecutionStatus.BLOCKED)

    def test_update_from_execution_not_verified_does_not_update_verified_facts(self):
        intent = Intent(
            goal="OPEN_APP",
            entities={"target_app": "notepad"},
            raw_command="open notepad"
        )
        result = ExecutionResult(
            status=ExecutionStatus.NOT_VERIFIED,
            message="Observation unavailable",
            trace_id="trace-105"
        )
        self.store.update_from_execution(result, intent)
        ctx = self.store.get_context()

        self.assertIsNone(ctx.active_app)
        self.assertEqual(ctx.last_execution_status, ExecutionStatus.NOT_VERIFIED)

    def test_max_history_bounding(self):
        for i in range(10):
            intent = Intent(
                goal="OPEN_APP",
                entities={"target_app": f"app_{i}"},
                raw_command=f"cmd_{i}"
            )
            result = ExecutionResult(status=ExecutionStatus.SUCCESS, message="ok")
            self.store.update_from_execution(result, intent)

        ctx = self.store.get_context()
        self.assertEqual(len(ctx.recent_commands), 5)
        self.assertEqual(ctx.recent_commands, ["cmd_5", "cmd_6", "cmd_7", "cmd_8", "cmd_9"])

    def test_clear_context(self):
        intent = Intent(goal="OPEN_APP", entities={"target_app": "notepad"})
        result = ExecutionResult(status=ExecutionStatus.SUCCESS, message="ok")
        self.store.update_from_execution(result, intent)

        self.store.clear_context()
        ctx = self.store.get_context()
        self.assertIsNone(ctx.active_app)
        self.assertEqual(ctx.recent_commands, [])


if __name__ == "__main__":
    unittest.main()
