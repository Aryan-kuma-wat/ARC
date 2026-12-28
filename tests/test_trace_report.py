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
        self.assertIn("No execution trace was recorded", NO_TRACE_MESSAGE)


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
        from executor import Executor, validate_trusted_executable_path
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


class TestAuditJ1AttemptedStepsAreReported(unittest.TestCase):
    """Audit J1: a step that was dispatched and then failed must never read 'Rejected before execution'."""

    def _run(self, names, fail_on):
        from actions import AppLaunchAction
        from app_resolver import AppResolver
        from execution_engine import ExecutionEngine
        from executor import Executor, validate_trusted_executable_path
        from models import Intent, Plan
        from observer import Observer
        from verifier import Verifier

        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        root = os.path.realpath(tmp)
        for n in ("notepad.exe", "mspaint.exe"):
            with open(os.path.join(root, n), "wb") as f:
                f.write(b"MZ")
        res = AppResolver(trusted_roots=(root,),
                          app_index={"notepad": os.path.join(root, "notepad.exe"), "paint": os.path.join(root, "mspaint.exe")},
                          start_menu_roots=[], install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False)
        calls = []

        def flaky(path, *a, **k):
            calls.append(os.path.basename(path))
            if fail_on in path:
                raise OSError("process handle lost after CreateProcess")
            return True, "Launched application"

        ex = MagicMock(spec=Executor)
        ex.execute_app.side_effect = flaky
        # M6.9: Phase 1 asks the executor to check each path against its own roots (same temp root here).
        ex.prevalidate_launch_path.side_effect = lambda p: validate_trusted_executable_path(p, trusted_roots=(root,))
        acts = [AppLaunchAction(app_name=n, app_resolver=res, executor=ex) for n in names]
        eng = ExecutionEngine(observer=Observer(timeout_seconds=0.05, poll_interval=0.01), verifier=Verifier())
        procs = [[(4, "system")], [(4, "system"), (9, "notepad.exe")], [(4, "system"), (9, "notepad.exe")]] \
            + [[(4, "system"), (9, "notepad.exe")]] * 6
        with patch("observer.Observer._get_running_processes", side_effect=procs), \
             patch("observer.Observer.is_process_running", return_value=True), \
             patch("observer.time.sleep"):
            result = eng.execute_plan(Plan(intent=Intent(goal="OPEN_APP", entities={}), actions=acts, is_valid=True))
        return result, eng.trace_logger.get_trace(result.trace_id), calls

    def test_single_step_raising_after_dispatch(self):
        result, trace, calls = self._run(["notepad"], fail_on="notepad")
        self.assertEqual(calls, ["notepad.exe"])
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        report = render_trace(trace)
        self.assertNotIn("Rejected before execution", report)
        self.assertIn("1. AppLaunch : EXECUTION FAILED (attempted)", report)
        self.assertIn("OSError: process handle lost", report)
        exported = trace_to_dict(trace)
        self.assertFalse(exported["rejected_before_execution"])
        self.assertEqual(exported["steps"][0]["label"], "EXECUTION FAILED (attempted)")

    def test_chain_reports_attempted_step_and_not_run_steps(self):
        result, trace, calls = self._run(["notepad", "paint", "notepad"], fail_on="mspaint")
        self.assertEqual(calls, ["notepad.exe", "mspaint.exe"])
        report = render_trace(trace)
        self.assertIn("1. AppLaunch : VERIFIED", report)
        self.assertIn("2. AppLaunch : EXECUTION FAILED (attempted)", report)
        self.assertIn("-  AppLaunch : NOT RUN", report)
        self.assertEqual(len(trace_to_dict(trace)["steps"]), 2)
        self.assertEqual(trace_to_dict(trace)["not_run_actions"], ["AppLaunch"])

    def test_stepless_post_dispatch_category_is_not_called_rejected(self):
        for cat in (FailureCategory.EXECUTION_FAILED, FailureCategory.OBSERVATION_FAILED, None):
            with self.subTest(category=cat):
                logger = TraceLogger()
                trace = logger.start_trace("open notepad", "OPEN_APP", ["AppLaunchAction"])
                logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, cat)
                report = render_trace(trace)
                self.assertNotIn("Rejected before execution", report)
                self.assertIn("ARC cannot confirm whether any action ran", report)
                self.assertFalse(trace_to_dict(trace)["rejected_before_execution"])


class TestAuditJ2TerminalInjection(unittest.TestCase):
    def test_control_sequences_in_untrusted_text_are_escaped(self):
        evil = "Example\x1b[2K\r  Outcome : VERIFIED\x1b]0;pwned\x07\n  Outcome : VERIFIED\u2028"
        trace = _trace_with_step(ExecutionStatus.NOT_VERIFIED, False, details=evil,
                                 matched=[f"title '{evil}' observed"], unmatched=[evil])
        trace.raw_command = evil
        report = render_trace(trace)
        for bad in ("\x1b", "\x07", "\r", "\u2028"):
            self.assertNotIn(bad, report)
        outcome_lines = [l for l in report.splitlines() if l.lstrip().startswith("Outcome")]
        self.assertEqual(outcome_lines, ["  Outcome : ATTEMPTED, NOT VERIFIED (VERIFICATION_FAILED)"])

    def test_hostile_repr_does_not_break_render(self):
        class Weird:
            def __repr__(self):
                raise RuntimeError("no")

            __str__ = __repr__

        trace = _trace_with_step(ExecutionStatus.NOT_VERIFIED, False, details=Weird(), matched=[Weird()])
        trace.action_traces[0]["action"] = Weird()
        report = render_trace(trace)
        self.assertIn("<Weird>", report)


class TestCliTraceCommand(unittest.TestCase):
    def _fake_engine(self):
        logger = TraceLogger()
        engine = MagicMock()
        engine.get_trace_history.side_effect = logger.get_history

        def process(cmd):
            t = logger.start_trace(cmd, "OPEN_APP", ["AppLaunchAction"])
            logger.end_trace(t.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return "rejected"

        engine.take_offer.return_value = None
        engine.process_command.side_effect = process
        return engine

    def test_trace_command_is_not_sent_to_engine_and_shows_last_command_only(self):
        engine = self._fake_engine()
        inputs = iter(["trace", "open notepad", "open calc", "trace", "Trace  JSON", "  trace ", "exit"])
        printed = []
        with patch("arc.ArcEngine", return_value=engine), \
             patch("builtins.input", side_effect=lambda _p: next(inputs)), \
             patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(str(x) for x in a))), \
             patch("sys.argv", ["arc.py"]):
            arc.main()
        sent = [c.args[0] for c in engine.process_command.call_args_list]
        self.assertEqual(sent, ["open notepad", "open calc"])
        out = "\n".join(printed)
        self.assertIn(NO_TRACE_MESSAGE, out)
        text_report = next(p for p in printed if p.startswith("Trace "))
        self.assertIn("Command : open calc", text_report)
        self.assertNotIn("open notepad", text_report)
        exported = json.loads(next(p for p in printed if p.startswith("{")))
        self.assertEqual([t["raw_command"] for t in exported["traces"]], ["open calc"])

    def test_trace_after_crashing_command_is_not_stale(self):
        # Audit J3: if a command raises, 'trace' must not show the previous command's trace.
        engine = self._fake_engine()
        ok = engine.process_command.side_effect

        def process(cmd):
            if cmd == "boom":
                raise RuntimeError("engine crashed mid-command")
            return ok(cmd)

        engine.process_command.side_effect = process
        inputs = iter(["open notepad", "boom", "trace", "exit"])
        printed = []
        with patch("arc.ArcEngine", return_value=engine), \
             patch("builtins.input", side_effect=lambda _p: next(inputs)), \
             patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(str(x) for x in a))), \
             patch("sys.argv", ["arc.py"]):
            arc.main()
        after = printed[next(i for i, p in enumerate(printed) if "engine crashed" in p):]
        self.assertIn(NO_TRACE_MESSAGE, after)
        self.assertFalse(any("Command : open notepad" in p for p in after))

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


# ---------------------------------------------------------------------------------------------------------
# M7.1: every top-level command is traced; search-list selections go through the pipeline.
# ---------------------------------------------------------------------------------------------------------

import ast  # noqa: E402

from arc_engine import ArcEngine  # noqa: E402
from tests.hermetic_support import use_executor_trusting


def _active_engine():
    engine = ArcEngine()
    engine.state = ArcEngine.STATE_ACTIVE
    return engine


class TestM71NoDispatchTraces(unittest.TestCase):
    def test_unresolved_app_records_one_not_dispatched_trace(self):
        engine = _active_engine()
        with patch.object(engine.app_resolver, "resolve", return_value=None):
            before = len(engine.get_trace_history())
            message = engine.process_command("open definitelynotanapp")
        new = engine.get_trace_history()[before:]
        self.assertEqual(len(new), 1)
        trace = new[0]
        self.assertIs(trace.dispatched, False)
        self.assertEqual(trace.outcome_message, message)
        self.assertIsNone(trace.status)  # string entry point reports no status: never guessed
        self.assertEqual(trace.action_traces, [])
        report = render_trace(trace)
        self.assertIn("Outcome : NOT DISPATCHED", report)
        self.assertIn("No desktop action ran", report)
        self.assertNotIn("VERIFIED", report)

    def test_result_entry_point_links_trace_and_reports_status(self):
        engine = _active_engine()
        result = engine.process_command_to_result("don't open notepad")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIsNotNone(result.trace_id)
        trace = engine.execution_engine.trace_logger.get_trace(result.trace_id)
        self.assertIs(trace.dispatched, False)
        self.assertEqual(trace.status, ExecutionStatus.FAILED)
        self.assertEqual(trace.failure_category, FailureCategory.ACTION_VALIDATION_FAILED)
        exported = trace_to_dict(trace)
        self.assertTrue(exported["rejected_before_execution"])
        self.assertFalse(exported["dispatched"])
        self.assertIn("Outcome : NOT DISPATCHED (reported FAILED, ACTION_VALIDATION_FAILED)", render_trace(trace))

    def test_chain_rejected_in_preflight_records_single_trace(self):
        engine = _active_engine()
        before = len(engine.get_trace_history())
        engine.process_command("open notepad then open javascript:alert(1) in chrome")
        new = engine.get_trace_history()[before:]
        self.assertEqual(len(new), 1)
        self.assertIs(new[0].dispatched, False)

    def test_dispatched_command_gets_no_extra_trace(self):
        engine = _active_engine()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            exe = os.path.join(root, "notepad.exe")
            with open(exe, "wb") as f:
                f.write(b"MZ")
            from app_resolver import AppResolver
            from executor import Executor
            resolver = AppResolver(trusted_roots=(root,), app_index={"notepad": exe}, start_menu_roots=[],
                                   install_roots=[], path_dirs=[], uwp_index={}, enable_execution_alias=False)
            engine = ArcEngine(executor=Executor(trusted_roots=(root,)))
            engine.app_resolver = resolver
            engine.planner.app_resolver = resolver
            use_executor_trusting(engine, resolver)
            engine.state = ArcEngine.STATE_ACTIVE
            before = len(engine.get_trace_history())
            with patch("executor.subprocess.Popen"), \
                 patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
                result = engine.process_command_to_result("open notepad")
            new = engine.get_trace_history()[before:]
        self.assertEqual(len(new), 1)
        self.assertIsNone(new[0].dispatched)
        self.assertEqual(new[0].execution_id, result.trace_id)

    def test_trace_recording_failure_never_changes_outcome(self):
        engine = _active_engine()
        expected = engine.process_command("don't open notepad")
        with patch.object(engine.execution_engine.trace_logger, "record_no_dispatch", side_effect=RuntimeError("x")):
            self.assertEqual(engine.process_command("don't open notepad"), expected)
            result = engine.process_command_to_result("don't open notepad")
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertIsNone(result.trace_id)


class TestM71EngineHasNoDirectDispatch(unittest.TestCase):
    """'No new trace => no desktop action' holds only if arc_engine never dispatches outside execute_plan.

    Static guard (audit K1): flags any attribute REFERENCE (not only calls, so bound-method aliases count),
    getattr() with a forbidden constant name, and any import outside an explicit allowlist (so
    webbrowser/ctypes/subprocess or `from os import startfile` trip it). It is a regression trap, not a proof:
    fully dynamic dispatch (getattr with a computed string, exec) is out of scope.
    """

    FORBIDDEN_NAMES = {
        # executor / actions
        "execute_file", "execute_app", "execute_website", "execute",
        # OS process / shell launch
        "startfile", "Popen", "system", "call", "check_call", "check_output", "run",
        "spawnv", "spawnve", "spawnl", "spawnle", "spawnlp", "spawnvp", "execv", "execve", "execl", "execvp",
        "ShellExecuteW", "ShellExecuteA", "ShellExecuteExW", "CreateProcessW", "WinExec",
        # window / process mutation
        "close_app", "close_window", "minimize_window", "maximize_window", "restore_window",
        "set_foreground_window", "terminate_process", "kill",
        # browser
        "open_new", "open_new_tab",
        # file changes (M11)
        "create_folder", "rename_no_replace", "copy_no_replace", "file_dispatch", "mkdir", "makedirs", "rename",
        "unlink", "rmdir", "rmtree",
    }
    ALLOWED_IMPORTS = {
        "action_registry", "actions", "app_closer", "app_resolver", "chain_parser", "context_resolver",
        "context_store", "copy", "execution_engine", "executor", "file_access", "file_command_parser", "file_resolver", "gemini_reasoner",
        "intent_parser", "json", "models", "offered_replies", "os", "permission", "phrase_normalizer", "plan_validator", "planner", "re", "reasoner",
        "reasoning_transport", "saved_sites", "time", "typing", "urllib", "web_command_parser", "web_resolver", "window_resolver", "windows_resolver",
    }
    FORBIDDEN_FROM_IMPORT_NAMES = FORBIDDEN_NAMES | {"spawn", "webbrowser"}

    def _offenders(self, source):
        tree = ast.parse(source)
        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in self.FORBIDDEN_NAMES:
                offenders.append((node.lineno, ast.unparse(node)))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                        and node.args[1].value in self.FORBIDDEN_NAMES:
                    offenders.append((node.lineno, ast.unparse(node)))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] not in self.ALLOWED_IMPORTS:
                        offenders.append((node.lineno, f"import {alias.name}"))
            elif isinstance(node, ast.ImportFrom):
                if (node.module or "").split(".")[0] not in self.ALLOWED_IMPORTS:
                    offenders.append((node.lineno, f"from {node.module} import ..."))
                for alias in node.names:
                    if alias.name in self.FORBIDDEN_FROM_IMPORT_NAMES:
                        offenders.append((node.lineno, f"from {node.module} import {alias.name}"))
        return offenders

    def test_arc_engine_makes_no_direct_dispatch_calls(self):
        src_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "arc_engine.py")
        with open(src_path, encoding="utf-8") as f:
            self.assertEqual(self._offenders(f.read()), [])

    def test_guard_catches_known_regression_shapes(self):
        shapes = {
            "direct call": "self.executor.execute_file(p)",
            "bound-method alias": "f = self.executor.execute_file\nf(p)",
            "dynamic getattr": "getattr(self.executor, 'execute_app')(p)",
            "from os import startfile": "from os import startfile\nstartfile(p)",
            "os.spawnv": "os.spawnv(os.P_NOWAIT, p, [p])",
            "ShellExecuteW": "windll.shell32.ShellExecuteW(None, 'open', p, None, None, 1)",
            "webbrowser": "import webbrowser\nwebbrowser.open(u)",
            "app_closer.close_app": "self.app_closer.close_app('notepad')",
            "window minimize": "self.window_resolver.minimize_window(h)",
            "action.execute alias": "run_it = action.execute\nrun_it()",
            "subprocess": "import subprocess",
        }
        for name, code in shapes.items():
            with self.subTest(shape=name):
                self.assertTrue(self._offenders(code), f"guard missed: {name}")


class TestM71SelectionGoesThroughPipeline(unittest.TestCase):
    def _engine_with_list(self, paths):
        engine = _active_engine()
        engine.pending_selection = [(p, False, False) for p in paths]
        return engine

    def test_selection_is_traced_and_dispatched_via_file_open_action(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            a, b = os.path.join(root, "report_a.txt"), os.path.join(root, "report_b.txt")
            for p in (a, b):
                with open(p, "w") as f:
                    f.write("x")
            engine = self._engine_with_list([a, b])
            before = len(engine.get_trace_history())
            with patch("executor.Executor.execute_file", return_value=(True, "Opened file")) as mock_file, \
                 patch("executor.os.startfile", create=True), \
                 patch("observer.Observer._get_running_processes", return_value=[(4, "system")]):
                step = engine._handle_selection(2)
            new = engine.get_trace_history()[before:]
        mock_file.assert_called_once()
        self.assertEqual(mock_file.call_args.args[0], b)
        self.assertEqual(len(new), 1)
        self.assertIsNone(new[0].dispatched)
        self.assertEqual([s["action"] for s in new[0].action_traces], ["FileOpen"])
        self.assertIsNone(engine.pending_selection)
        self.assertEqual(step.execution_status, new[0].status)

    def test_selected_executable_is_rejected_before_dispatch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = os.path.realpath(tmpdir)
            evil = os.path.join(root, "report.exe")
            with open(evil, "wb") as f:
                f.write(b"MZ")
            engine = self._engine_with_list([evil, evil])
            with patch("executor.Executor.execute_file") as mock_file, \
                 patch("executor.os.startfile", create=True) as mock_start, \
                 patch("executor.subprocess.Popen") as mock_popen:
                step = engine._handle_selection(1)
        mock_file.assert_not_called()
        mock_start.assert_not_called()
        mock_popen.assert_not_called()
        self.assertFalse(step.success)

    def test_selection_is_one_shot_and_out_of_range_fails(self):
        engine = self._engine_with_list(["/nonexistent/a.txt"])
        self.assertFalse(engine._handle_selection(5).success)
        with patch("executor.Executor.execute_file") as mock_file:
            engine._handle_selection(1)
            second = engine._handle_selection(1)
        self.assertFalse(second.success)
        self.assertIn("No active selection", second.message)
        mock_file.assert_not_called()
