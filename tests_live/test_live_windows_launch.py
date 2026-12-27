"""
M6.5 live Windows evidence lane.

These tests perform REAL desktop side effects (they launch notepad.exe, since M8.4 close Notepad windows
through ARC's "close it", and since M12 open the default browser on a local test page) and are meant to run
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


def _approve_all():
    """Stands in for the user on the disposable CI runner: approves every plan and prints what was shown."""
    from permission import ApprovalDecision, PlanApprover, render_request

    class _Approve(PlanApprover):
        def decide(self, request):
            print("\n[live] approved plan:\n" + render_request(request))
            return ApprovalDecision.APPROVED

    return _Approve()


def _notepad_pids():
    return _pids("notepad.exe")


def _pids(image):
    out = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {image}"],
        capture_output=True, text=True, timeout=15,
    ).stdout
    pids = set()
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 2 and row[0].strip().lower() == image:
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

        engine = ArcEngine(plan_approver=_approve_all())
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

        engine = ArcEngine(plan_approver=_approve_all())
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


def _alive(pid):
    out = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH", "/FI", f"PID eq {int(pid)}"],
        capture_output=True, text=True, timeout=15,
    ).stdout
    return any(len(r) >= 2 and r[1].strip() == str(int(pid)) for r in csv.reader(io.StringIO(out)))


def _wait_until(predicate, seconds=10.0, step=0.25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class TestLiveContextualClose(unittest.TestCase):
    """
    M8.4: real-desktop evidence for M8.2/M8.3. "close it" in a chain may only close the window of the
    Notepad that the same chain launched; a Notepad that was already open must survive. Close is
    authorized only for these engines (allow_close on both the engine policy and the native resolver).
    """

    def setUp(self):
        self._before = _notepad_pids()
        self.addCleanup(lambda: _kill(_notepad_pids() - self._before))

    def _engine(self):
        from arc_engine import ArcEngine
        from windows_resolver import WindowsApiResolver

        engine = ArcEngine(allow_close=True, window_resolver=WindowsApiResolver(allow_close=True),
                           plan_approver=_approve_all())
        engine.state = ArcEngine.STATE_ACTIVE
        return engine

    def _report(self, label, engine, before_traces, result):
        from trace_report import render_trace

        print(f"\n[live] {label}: status={result.status} category={result.failure_category} "
              f"msg={result.message!r}")
        for t in engine.get_trace_history()[before_traces:]:
            print(render_trace(t))

    def test_close_it_closes_only_the_notepad_the_chain_launched(self):
        from models import ExecutionStatus

        engine = self._engine()
        before_traces = len(engine.get_trace_history())
        result = engine.process_command_to_result("open notepad then close it")
        self._report("open notepad then close it", engine, before_traces, result)
        chains = [t for t in engine.get_trace_history()[before_traces:] if getattr(t, "chain_steps", None)]
        self.assertEqual(len(chains), 1)
        launch_traces = chains[0].chain_steps[0]["trace_ids"]
        self.assertEqual(chains[0].chain_steps[0]["status"], ExecutionStatus.SUCCESS, result.message)
        self.assertTrue(launch_traces)
        # Whatever the outcome, every Notepad that existed before the chain is still running.
        for pid in self._before:
            self.assertTrue(_alive(pid), f"pre-existing notepad {pid} was closed")
        self.assertIn(result.status, (ExecutionStatus.SUCCESS, ExecutionStatus.NOT_VERIFIED), result.message)
        self.assertTrue(chains[0].chain_steps[1]["dispatched"], "close it was not dispatched")
        self.assertTrue(_wait_until(lambda: not (_notepad_pids() - self._before)),
                        f"launched notepad still running: {sorted(_notepad_pids() - self._before)}")

    def _start_guard(self):
        guard = subprocess.Popen([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "notepad.exe")])
        # Kill through the Popen handle (not taskkill by PID), so a reused PID is never hit.
        self.addCleanup(lambda: guard.poll() is None and guard.kill())
        self.assertTrue(_wait_until(lambda: _alive(guard.pid), 10), "guard notepad did not start")
        return guard

    def _chain_trace(self, engine, before_traces):
        chains = [t for t in engine.get_trace_history()[before_traces:] if getattr(t, "chain_steps", None)]
        self.assertEqual(len(chains), 1)
        return chains[0]

    def test_close_it_never_closes_a_notepad_that_was_already_open(self):
        from models import ExecutionStatus

        guard = self._start_guard()
        time.sleep(1.0)  # let its window appear
        guard_pids = _notepad_pids() - self._before

        engine = self._engine()
        before_traces = len(engine.get_trace_history())
        result = engine.process_command_to_result("open notepad then close it")
        self._report("guard + open notepad then close it", engine, before_traces, result)
        chain = self._chain_trace(engine, before_traces)
        for pid in guard_pids | self._before:
            self.assertTrue(_alive(pid), f"notepad {pid} that was open before the chain was closed")
        self.assertTrue(_alive(guard.pid))
        self.assertEqual(result.status, ExecutionStatus.SUCCESS, result.message)
        self.assertEqual(chain.chain_steps[0]["status"], ExecutionStatus.SUCCESS)
        self.assertTrue(chain.chain_steps[1]["dispatched"], "close it was not dispatched")
        # The chain's own Notepad (any new PID other than the guard) is gone.
        self.assertTrue(_wait_until(lambda: not (_notepad_pids() - self._before - guard_pids)),
                        f"chain's notepad still running: {sorted(_notepad_pids() - self._before - guard_pids)}")

    def test_close_it_refuses_when_the_foreground_window_is_a_preexisting_notepad(self):
        # The guard Notepad (real window, real PID) is what the foreground observation returns when "close it"
        # resolves. Forcing the real foreground is not reliable on a CI desktop, so only that one read-only
        # observation is pinned to the guard's real WindowInfo; launch, binding check and resolver are real.
        import dataclasses
        from models import ExecutionStatus

        guard = self._start_guard()
        engine = self._engine()
        resolver = engine.window_resolver
        self.assertTrue(_wait_until(lambda: bool(resolver.find_windows_for_process(guard.pid)), 10),
                        "guard notepad window did not appear")
        guard_win = dataclasses.replace(resolver.find_windows_for_process(guard.pid)[0], is_foreground=True)
        closes = []
        real_close = resolver.close_window
        resolver.close_window = lambda h: (closes.append(h), real_close(h))[1]
        resolver.get_foreground_window = lambda: guard_win

        before_traces = len(engine.get_trace_history())
        result = engine.process_command_to_result("open notepad then close it")
        self._report("foreground=guard, open notepad then close it", engine, before_traces, result)
        chain = self._chain_trace(engine, before_traces)
        self.assertEqual(closes, [], "close_window must never be called")
        self.assertTrue(_alive(guard.pid), "guard notepad was closed")
        self.assertEqual(chain.chain_steps[0]["status"], ExecutionStatus.SUCCESS)
        self.assertFalse(chain.chain_steps[1]["dispatched"])
        self.assertEqual(result.status, ExecutionStatus.PARTIAL, result.message)
        self.assertIn("not the app launched earlier in this command", result.message)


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


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class TestLiveBrowser(unittest.TestCase):
    """M12: a real browser asks a web server on this machine for exactly the address ARC was given."""

    def setUp(self):
        import http.server
        import threading
        from arc_engine import ArcEngine

        self.requests, self.agents = requests, agents = [], set()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                agents.add(self.headers.get("User-Agent", ""))
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<title>ARC live test</title>ok")

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.address = f"http://127.0.0.1:{server.server_port}"

        self.engine = ArcEngine(plan_approver=_approve_all())
        self.engine.state = ArcEngine.STATE_ACTIVE
        browser = self.engine.web_resolver.resolve_browser()
        self.assertIsNotNone(browser, "the runner has Edge and Chrome")
        images = {os.path.basename(browser).lower(), "chrome.exe", "firefox.exe"}
        browsers_before, notepad_before = {i: _pids(i) for i in images}, _notepad_pids()
        self.addCleanup(lambda: _kill(set().union(*(_pids(i) - browsers_before[i] for i in images))
                                      | (_notepad_pids() - notepad_before)))

    def run_and_wait(self, command, path):
        from trace_report import render_trace
        from windows_resolver import WindowsApiResolver

        result = self.engine.process_command_to_result(command)
        deadline = time.time() + 45
        while path not in self.requests and time.time() < deadline:
            time.sleep(0.25)
        print(f"\n[live] {command!r} status={result.status} requests={self.requests} msg={result.message!r}")
        print(render_trace(self.engine.get_last_trace()))
        shown = [(w.process_name, w.title) for w in WindowsApiResolver().enumerate_windows() if w.is_visible]
        self.assertIn(path, self.requests, f"the browser must ask for the exact address; windows: {shown}")
        return result

    def test_addresses_arrive_unchanged_and_chains_continue(self):
        self.check_addresses("")

    def test_chrome_when_it_is_named(self):
        # The first time ever, Chrome asks about signing in and opens no page before that is answered. This empty file
        # is Chrome's own mark that it has been used, as it has on a PC whose user names Chrome.
        used = os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data\First Run")
        os.makedirs(os.path.dirname(used), exist_ok=True)
        open(used, "a").close()
        self.check_addresses(" in chrome", "chrome.exe")

    def test_firefox_when_it_is_named(self):
        self.check_addresses(" in firefox", "firefox.exe")

    def check_addresses(self, where, image=None):
        from models import ExecutionStatus

        first = self.run_and_wait(f"open {self.address}/First/Page_/?Q=C%23+%26+x{where}", "/First/Page_/?Q=C%23+%26+x")
        self.assertEqual(first.status, ExecutionStatus.PARTIAL, first.message)
        if image:
            name = {"chrome.exe": "Chrome/", "firefox.exe": "Firefox/"}[image]
            self.assertTrue(all(name in a and "Edg/" not in a for a in self.agents), self.agents)

        # The browser is running now, as it usually is. The website step must not stop the chain.
        for number in range(3):
            with self.subTest(number=number):
                before = _notepad_pids()
                self.run_and_wait(f"open {self.address}/Chain{number}{where} then open notepad", f"/Chain{number}")
                self.assertTrue(_notepad_pids() - before, "the step after the website must run")
                # What Observer relies on when it sees no new browser process.
                self.assertEqual(self.engine.executor.last_browser_process.wait(timeout=15), 0)


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class TestLiveWindowControlsFromCommandLine(unittest.TestCase):
    """
    M13.1: the engine arc.py builds after "windows on", against a real Notepad window. Each result must match the
    window's real state: SUCCESS only if the window really changed.
    """

    def setUp(self):
        import arc
        from activity_report import ApprovalMemory
        from file_access import ApprovedFolders
        from saved_sites import SavedSites
        from window_setting import WindowSetting

        before = _notepad_pids()
        self.addCleanup(lambda: _kill(_notepad_pids() - before))
        setting = WindowSetting()
        setting._on = True  # what "windows on" leaves behind; nothing is saved on the runner
        self.arc = arc
        self.memory = ApprovalMemory(_approve_all())
        self.engine = arc.build_engine(False, self.memory, ApprovedFolders(), SavedSites(), setting)
        self.run_command("open notepad")
        self.assertTrue(_wait_until(lambda: len(self.windows()) == 1, 15), self.windows())

    def windows(self):
        return self.engine.window_resolver.find_windows_by_title("Notepad")

    def run_command(self, command):
        report, traces = self.arc.run_command(self.engine, self.memory, command)
        print(f"\n[live] {command!r}\n{report}")
        return report, traces[-1]

    def test_window_steps_really_happen(self):
        from models import ExecutionStatus
        from window_resolver import WindowDisplayState

        for command, state in (("maximize notepad", WindowDisplayState.MAXIMIZED),
                               ("minimize notepad", WindowDisplayState.MINIMIZED),
                               ("restore notepad", None)):
            with self.subTest(command=command):
                _report, trace = self.run_command(command)
                self.assertEqual(trace.status, ExecutionStatus.SUCCESS)
                now = self.windows()[0].display_state
                if state is None:
                    self.assertNotEqual(now, WindowDisplayState.MINIMIZED)
                else:
                    self.assertEqual(now, state)

    def test_focus_and_maximize_is_reported_honestly(self):
        """Workflow 3. Windows may refuse a focus change, so the report is compared with the real foreground."""
        from models import ExecutionStatus
        from window_resolver import WindowDisplayState

        report, trace = self.run_command("focus notepad then maximize it")
        foreground = self.engine.window_resolver.get_foreground_window()
        window = self.windows()[0]
        self.assertTrue(trace.chain_steps and trace.chain_steps[0]["dispatched"], report)
        if trace.status is ExecutionStatus.SUCCESS:
            self.assertEqual((foreground.hwnd, window.display_state), (window.hwnd, WindowDisplayState.MAXIMIZED))
        else:
            self.assertNotEqual(window.display_state, WindowDisplayState.MAXIMIZED, report)

    def test_close_really_closes(self):
        report, _trace = self.run_command("close notepad")
        self.assertTrue(_wait_until(lambda: not self.windows(), 15), report)
        self.assertNotIn("not run", report.lower())


if __name__ == "__main__":
    unittest.main()
