"""
M7: execution reports and trace export.

Threats covered: a report or export that overstates an outcome (NOT_VERIFIED shown as verified),
leaks live objects into an export, crashes on hostile step data, or mutates the trace it reads;
and the CLI 'trace' command reaching the engine as a desktop command.
"""

import copy
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import arc
from models import ExecutionStatus, ExecutionTrace, FailureCategory, VerificationResult
from trace_logger import TraceLogger
from trace_report import (
    NO_TRACE_MESSAGE,
    TRACE_SCHEMA_VERSION,
    render_trace,
    render_traces,
    status_label,
    trace_to_dict,
    traces_to_export,
)


def _trace_with_step(status, verified, details="", matched=(), unmatched=(), data=None, telemetry=True):
    logger = TraceLogger()
    trace = logger.start_trace("open notepad", "OPEN_APP", ["AppLaunchAction"])
    v = VerificationResult(
        verified=verified,
        status=status,
        category=None if status == ExecutionStatus.SUCCESS else FailureCategory.VERIFICATION_FAILED,
        details=details,
        telemetry_available=telemetry,
        matched_conditions=list(matched),
        unmatched_conditions=list(unmatched),
    )
    logger.record_step(trace.execution_id, "AppLaunchAction", data if data is not None else {"pid": 42}, v)
    logger.end_trace(trace.execution_id, status, v.category)
    return trace


class TestStatusWording(unittest.TestCase):
    def test_only_success_is_labelled_verified(self):
        for status in ExecutionStatus:
            label = status_label(status)
            if status == ExecutionStatus.SUCCESS:
                self.assertEqual(label, "VERIFIED")
            else:
                self.assertNotEqual(label, "VERIFIED", status)

    def test_unknown_status_is_never_success(self):
        for bogus in (None, "SUCCESS", True, 1, object()):
            self.assertEqual(status_label(bogus), "UNKNOWN")

    def test_not_verified_step_renders_as_attempted(self):
        trace = _trace_with_step(ExecutionStatus.NOT_VERIFIED, False, details="No new 'notepad.exe' process.")
        report = render_trace(trace)
        self.assertIn("Outcome : ATTEMPTED, NOT VERIFIED", report)
        self.assertIn("1. AppLaunchAction : ATTEMPTED, NOT VERIFIED", report)
        self.assertNotIn(": VERIFIED", report)
        self.assertIn("No new 'notepad.exe' process.", report)

    def test_inconsistent_verified_flag_does_not_upgrade_export(self):
        # A VerificationResult claiming verified=True with a non-SUCCESS status is exported as unverified.
        trace = _trace_with_step(ExecutionStatus.NOT_VERIFIED, True)
        exported = trace_to_dict(trace)
        self.assertFalse(exported["steps"][0]["verification"]["verified"])
        self.assertEqual(exported["status_label"], "ATTEMPTED, NOT VERIFIED")

    def test_success_report_lists_conditions(self):
        trace = _trace_with_step(
            ExecutionStatus.SUCCESS, True, matched=["new pid 42 alive"], unmatched=["window title not checked"]
        )
        report = render_trace(trace)
        self.assertIn("Outcome : VERIFIED", report)
        self.assertIn("+ new pid 42 alive", report)
        self.assertIn("- window title not checked", report)

    def test_telemetry_unavailable_is_stated(self):
        trace = _trace_with_step(ExecutionStatus.NOT_VERIFIED, False, telemetry=False)
        self.assertIn("OS telemetry was unavailable.", render_trace(trace))

    def test_rejected_before_execution(self):
        logger = TraceLogger()
        trace = logger.start_trace("open notepad then open evil", "OPEN_APP", ["AppLaunchAction", "AppLaunchAction"])
        logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
        report = render_trace(trace)
        self.assertIn("FAILED (ACTION_VALIDATION_FAILED)", report)
        self.assertIn("Rejected before execution: no action ran.", report)
        self.assertTrue(trace_to_dict(trace)["rejected_before_execution"])

    def test_no_traces_message(self):
        self.assertEqual(render_traces([]), NO_TRACE_MESSAGE)
        self.assertIn("did not reach the execution engine", NO_TRACE_MESSAGE)


class TestExportSafety(unittest.TestCase):
    def test_export_is_json_and_allowlisted(self):
        class Handle:
            pass

        hostile = {
            "pid": 42,
            "resolver": Handle(),
            "nan": float("nan"),
            "inf": float("inf"),
            "long": "x" * 5000,
            "nested": {"a": [1, 2, {"b": {"c": {"d": {"e": "deep"}}}}]},
            "many": list(range(500)),
            7: "non-string key",
            "bytes": b"\x00\x01",
            "set": {1, 2},
        }
        trace = _trace_with_step(ExecutionStatus.SUCCESS, True, data=hostile)
        exported = traces_to_export([trace])
        text = json.dumps(exported, allow_nan=False)  # must not raise
        data = exported["traces"][0]["steps"][0]["data"]
        self.assertEqual(exported["schema_version"], TRACE_SCHEMA_VERSION)
        self.assertEqual(data["pid"], 42)
        self.assertEqual(data["resolver"], "<Handle>")
        self.assertIsNone(data["nan"])
        self.assertIsNone(data["inf"])
        self.assertTrue(data["long"].endswith("...[truncated]"))
        self.assertLess(len(data["long"]), 600)
        self.assertEqual(data["bytes"], "<bytes>")
        self.assertEqual(data["set"], "<set>")
        self.assertNotIn(7, data)
        self.assertEqual(len(data["many"]), 51)
        self.assertNotIn("deep", text)
        self.assertNotIn("Handle object at", text)

    def test_render_and_export_do_not_mutate_trace(self):
        trace = _trace_with_step(ExecutionStatus.SUCCESS, True, matched=["ok"], data={"a": [1, {"b": 2}]})
        before = copy.deepcopy(trace)
        render_trace(trace)
        trace_to_dict(trace)
        traces_to_export([trace])
        self.assertEqual(trace, before)

    def test_missing_verification_for_step(self):
        logger = TraceLogger()
        trace = logger.start_trace("open notepad", "OPEN_APP", ["AppLaunchAction"])
        logger.record_step(trace.execution_id, "AppLaunchAction", {"pid": 1}, None)
        logger.end_trace(trace.execution_id, ExecutionStatus.NOT_VERIFIED, FailureCategory.OBSERVATION_FAILED)
        self.assertIn("NO VERIFICATION RECORDED", render_trace(trace))
        self.assertIsNone(trace_to_dict(trace)["steps"][0]["verification"])


class TestEngineTraceEndToEnd(unittest.TestCase):
    """A real ExecutionEngine run (Popen patched) produces a trace whose report stays honest."""

    def test_launch_without_new_process_reports_not_verified(self):
        from actions import AppLaunchAction
        from execution_engine import ExecutionEngine
        from executor import Executor
        from models import Intent, Plan

        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            exe = os.path.join(root, "notepad.exe")
            with open(exe, "wb") as f:
                f.write(b"MZ")
            resolver = MagicMock()
            resolver._trusted_roots = (root,)
            resolver.resolve.return_value = exe
            action = AppLaunchAction(app_name="notepad", app_resolver=resolver, executor=Executor(trusted_roots=(root,)))
            plan = Plan(intent=Intent(goal="OPEN_APP", entities={"target_app": "notepad"}, raw_command="open notepad"),
                        actions=[action], is_valid=True)
            engine = ExecutionEngine()
            with patch("executor.subprocess.Popen"), \
                 patch("executor.os.startfile", create=True), \
                 patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
                result = engine.execute_plan(plan)

        trace = engine.trace_logger.get_trace(result.trace_id)
        self.assertIsNotNone(trace)
        self.assertNotEqual(result.status, ExecutionStatus.SUCCESS)
        report = render_trace(trace)
        self.assertNotIn("Outcome : VERIFIED", report)
        self.assertEqual(trace_to_dict(trace)["status"], result.status.value)


class TestCliTraceCommand(unittest.TestCase):
    def _fake_engine(self):
        logger = TraceLogger()
        engine = MagicMock()
        engine.get_trace_history.side_effect = logger.get_history

        def process(cmd):
            t = logger.start_trace(cmd, "OPEN_APP", ["AppLaunchAction"])
            logger.end_trace(t.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return "rejected"

        engine.process_command.side_effect = process
        return engine

    def test_trace_command_is_not_sent_to_engine_and_shows_last_command_only(self):
        engine = self._fake_engine()
        inputs = iter(["trace", "open notepad", "open calc", "trace", "trace json", "exit"])
        printed = []
        with patch("arc.ArcEngine", return_value=engine), \
             patch("builtins.input", side_effect=lambda _p: next(inputs)), \
             patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(str(x) for x in a))), \
             patch("sys.argv", ["arc.py"]):
            arc.main()
        sent = [c.args[0] for c in engine.process_command.call_args_list]
        self.assertEqual(sent, ["open notepad", "open calc", "exit"])
        out = "\n".join(printed)
        self.assertIn(NO_TRACE_MESSAGE, out)
        text_report = next(p for p in printed if p.startswith("Trace "))
        self.assertIn("Command : open calc", text_report)
        self.assertNotIn("open notepad", text_report)
        exported = json.loads(next(p for p in printed if p.startswith("{")))
        self.assertEqual([t["raw_command"] for t in exported["traces"]], ["open calc"])

    def test_one_shot_trace_flags(self):
        for flag, marker in (("--trace", "Trace "), ("--trace-json", '"schema_version"')):
            with self.subTest(flag=flag):
                engine = self._fake_engine()
                printed = []
                with patch("arc.ArcEngine", return_value=engine), \
                     patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(str(x) for x in a))), \
                     patch("sys.argv", ["arc.py", flag, "open", "notepad"]):
                    arc.main()
                engine.process_command.assert_called_once_with("open notepad")
                self.assertTrue(any(marker in p for p in printed), printed)


if __name__ == "__main__":
    unittest.main()
