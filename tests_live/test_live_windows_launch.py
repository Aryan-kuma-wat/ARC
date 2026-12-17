"""
M6.5 live Windows evidence lane.

These tests perform REAL desktop side effects (they launch notepad.exe) and are meant to run
only on a disposable CI runner (the `pytest-windows-live` job in .github/workflows/tests.yml).
They are outside pytest.ini `testpaths`, so `python -m pytest -q` never collects them.
Do not run them on a personal machine unless you accept a Notepad window being opened and
closed. Cleanup kills notepad.exe PIDs that appeared during the test, which on a shared
machine could include a Notepad the user opened meanwhile; hence the explicit opt-in below.
"""

import csv
import glob
import io
import os
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

IS_WINDOWS = os.name == "nt"
# Explicit opt-in: set only by the pytest-windows-live CI job. Without it every test here skips,
# so an accidental local run never launches or kills anything (audit E1).
LIVE_OPT_IN = os.environ.get("ARC_LIVE_DESKTOP_TESTS") == "1"
LIVE_ENABLED = IS_WINDOWS and LIVE_OPT_IN
LIVE_SKIP_REASON = "live Windows lane: requires Windows and ARC_LIVE_DESKTOP_TESTS=1 (CI runner only)"


def _notepad_pids():
    out = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq notepad.exe"],
        capture_output=True, text=True, timeout=15,
    ).stdout
    pids = set()
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 2 and row[0].strip().lower() == "notepad.exe":
            try:
                pids.add(int(row[1]))
            except ValueError:
                pass
    return pids


def _kill(pids):
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15)


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class TestLiveNotepadLaunchVerification(unittest.TestCase):
    def setUp(self):
        self._before = _notepad_pids()
        self.addCleanup(lambda: _kill(_notepad_pids() - self._before))

    def test_open_notepad_fresh_launch_is_success_with_new_pid(self):
        from arc_engine import ArcEngine
        from models import ExecutionStatus

        engine = ArcEngine()
        engine.state = ArcEngine.STATE_ACTIVE
        result = engine.process_command_to_result("open notepad")
        new_pids = _notepad_pids() - self._before
        print(f"\n[live] status={result.status} category={result.failure_category} "
              f"before={sorted(self._before)} new={sorted(new_pids)} msg={result.message!r}")

        self.assertTrue(new_pids, "a real notepad process must have been launched")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)

        # M7: the trace of this real launch must render and export with the same, honest outcome.
        import json
        from trace_report import render_trace, trace_to_dict

        trace = engine.get_last_trace()
        self.assertIsNotNone(trace)
        self.assertEqual(trace.execution_id, result.trace_id)
        report = render_trace(trace)
        print(f"[live] trace report:\n{report}")
        self.assertIn("Outcome : VERIFIED", report)
        exported = json.loads(json.dumps(trace_to_dict(trace), allow_nan=False))
        self.assertEqual(exported["status"], "SUCCESS")
        self.assertTrue(exported["steps"] and exported["steps"][-1]["verification"]["verified"])

    def test_two_step_chain_runs_both_steps_with_chain_trace(self):
        # M8: a real two-step chain; each step must produce its own new notepad PID and the chain trace
        # must list both steps as verified.
        from arc_engine import ArcEngine
        from models import ExecutionStatus
        from trace_report import render_trace

        engine = ArcEngine()
        engine.state = ArcEngine.STATE_ACTIVE
        before_traces = len(engine.get_trace_history())
        result = engine.process_command_to_result("open notepad then open notepad")
        new_pids = _notepad_pids() - self._before
        traces = engine.get_trace_history()[before_traces:]
        chains = [t for t in traces if getattr(t, "chain_steps", None) is not None]
        print(f"\n[live] chain status={result.status} new={sorted(new_pids)} msg={result.message!r}")
        for t in traces:
            print(render_trace(t))
        self.assertEqual(len(chains), 1)
        self.assertGreaterEqual(len(new_pids), 2, "each step must launch its own notepad process")
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertEqual([s["status"] for s in chains[0].chain_steps],
                         [ExecutionStatus.SUCCESS, ExecutionStatus.SUCCESS])

    def test_observer_snapshot_is_nonempty_and_parses_real_tasklist(self):
        from observer import Observer

        procs = Observer()._get_running_processes()
        self.assertIsInstance(procs, list)
        self.assertTrue(procs, "real tasklist output must parse to a non-empty list")
        self.assertTrue(any(img == "system" for _, img in procs) or len(procs) > 5)


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class TestLiveAppExecutionAliasRejected(unittest.TestCase):
    def test_real_windowsapps_alias_is_rejected_as_reparse_point(self):
        from executor import validate_trusted_executable_path

        alias_dir = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")
        aliases = sorted(glob.glob(os.path.join(alias_dir, "*.exe")))
        if not aliases:
            self.skipTest(f"no App Execution Alias found under {alias_dir!r} on this runner")
        alias = aliases[0]
        st = os.lstat(alias)
        attrs = getattr(st, "st_file_attributes", 0)
        print(f"\n[live] alias={alias!r} attrs=0x{attrs:x} reparse_tag=0x{getattr(st, 'st_reparse_tag', 0):x}")
        self.assertTrue(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT, "real alias should carry the reparse attribute")

        ok, _, reason = validate_trusted_executable_path(alias, trusted_roots=(alias_dir,))
        self.assertFalse(ok)
        self.assertIn("reparse point", reason.lower())


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class TestLiveStartMenuShortcutParsing(unittest.TestCase):
    """M6.7: the MS-SHLLINK parser against the runner's real Start Menu shortcuts (read-only)."""

    def test_real_start_menu_shortcuts_parse_or_fail_closed(self):
        from executor import read_shortcut_target_path

        roots = [
            os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "Microsoft", "Windows", "Start Menu", "Programs"),
            os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
        ]
        links = []
        for root in roots:
            links.extend(glob.glob(os.path.join(root, "**", "*.lnk"), recursive=True))
        if not links:
            self.skipTest("no Start Menu shortcuts on this runner")
        parsed = {}
        for lnk in links[:200]:
            parsed[lnk] = read_shortcut_target_path(lnk)  # must never raise
        resolved = {k: v for k, v in parsed.items() if v}
        print(f"\n[live] shortcuts={len(parsed)} resolved={len(resolved)} unverifiable={len(parsed) - len(resolved)}")
        for k, v in list(resolved.items())[:15]:
            print(f"[live]   {os.path.basename(k)} -> {v}")
        self.assertTrue(resolved, "expected at least one real shortcut with a readable local target")
        for v in resolved.values():
            self.assertTrue(os.path.isabs(v), v)

        # M6.8: every app shortcut (known or not) now launches its verified .exe target, so measure how
        # many real targets pass the default trusted-path validation (read-only; nothing is launched).
        from executor import validate_trusted_executable_path
        launchable = {k: v for k, v in resolved.items()
                      if v.lower().endswith(".exe") and validate_trusted_executable_path(v)[0]}
        print(f"[live] M6.8 launchable exe targets under default roots: {len(launchable)}/{len(parsed)}")
        for k, v in resolved.items():
            if k not in launchable:
                print(f"[live]   rejected: {os.path.basename(k)} -> {v}")
        self.assertTrue(launchable, "expected at least one real shortcut whose .exe target passes trusted validation")


if __name__ == "__main__":
    unittest.main()
