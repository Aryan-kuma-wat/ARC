"""
Unit Tests for ExecutionTrace and TraceLogger - Milestone 1B
"""

import unittest
from trace_logger import TraceLogger
from models import ExecutionStatus, FailureCategory, VerificationResult


class TestUnitExecutionTrace(unittest.TestCase):
    """Unit tests verifying in-memory lifecycle trace recording"""

    def setUp(self):
        self.logger = TraceLogger(max_history=5)

    def test_start_trace_generates_unique_id(self):
        """Test start_trace creates trace with unique UUID prefix"""
        t1 = self.logger.start_trace("open chrome", intent_goal="OPEN_APP", plan_action_names=["AppLaunch"])
        t2 = self.logger.start_trace("open youtube", intent_goal="OPEN_WEBSITE", plan_action_names=["WebOpen"])
        
        self.assertTrue(t1.execution_id.startswith("trace-"))
        self.assertTrue(t2.execution_id.startswith("trace-"))
        self.assertNotEqual(t1.execution_id, t2.execution_id)
        self.assertEqual(t1.raw_command, "open chrome")

    def test_record_step_and_end_trace(self):
        """Test recording step telemetry and ending trace lifecycle"""
        trace = self.logger.start_trace("open notepad", intent_goal="OPEN_APP", plan_action_names=["AppLaunch"])
        
        ver = VerificationResult(
            verified=True,
            status=ExecutionStatus.SUCCESS,
            details="Verified notepad process active"
        )
        
        self.logger.record_step(trace.execution_id, "AppLaunch", {"app": "notepad"}, ver)
        ended_trace = self.logger.end_trace(trace.execution_id, ExecutionStatus.SUCCESS)
        
        self.assertIsNotNone(ended_trace)
        self.assertEqual(ended_trace.status, ExecutionStatus.SUCCESS)
        self.assertGreater(ended_trace.end_time, 0.0)
        self.assertEqual(len(ended_trace.action_traces), 1)
        self.assertEqual(len(ended_trace.verification_results), 1)

    def test_history_cap_enforcement(self):
        """Test max_history limits in-memory buffer"""
        for i in range(10):
            self.logger.start_trace(f"cmd_{i}")
        
        history = self.logger.get_history()
        self.assertEqual(len(history), 5)
        self.assertEqual(history[0].raw_command, "cmd_5")
        self.assertEqual(history[-1].raw_command, "cmd_9")


if __name__ == "__main__":
    unittest.main()
