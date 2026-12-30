"""
W10 Phase 1 gate: the target workflows (docs/WORKFLOW_SPEC.md) on a real Windows desktop, typed into the real
``python arc.py`` in a terminal, without --live, so no model takes part.

Each test compares ARC's report with evidence gathered without ARC's observer or verifier: process lists, command
lines, window titles and the disk. Workflows 4 to 7 can be reported as only partly confirmed (see the spec); then
the test still requires that the thing really happened.

DISPOSABLE CI RUNNER ONLY, like test_live_windows_launch.py: it opens apps, a browser and File Explorer, creates
files in Documents, Downloads and the home folder, changes ARC's settings, and ends the processes it started.
"""

import csv
import ctypes.wintypes
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests_live.arc_terminal import REPO_ROOT, ArcTerminal
from tests_live.process_watch import Allowed, ProcessWatch, _snapshot, wrong_programs
from tests_live.test_live_windows_launch import LIVE_ENABLED, LIVE_SKIP_REASON, _kill, _wait_until

DONE = "done, and ARC checked that it worked."
PARTLY = "started, but ARC could confirm only part of it."
SENT = "sent to the browser. ARC can't see whether the page opened."
HOME = Path.home()
DOCUMENTS, DOWNLOADS = HOME / "Documents", HOME / "Downloads"
# Everything a workflow may start. Only processes that appear during a test are ended after it.
IMAGES = ("notepad.exe", "win32calc.exe", "calc.exe", "calculatorapp.exe", "msedge.exe", "chrome.exe", "firefox.exe",
          "code.exe", "cmd.exe", "systemsettings.exe", "sechealthui.exe")
CALCULATORS = ("win32calc.exe", "calculatorapp.exe")

MINIMAL_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
               b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")


def processes():
    """{(pid, image)} of the images above."""
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=30).stdout
    rows = [r for r in csv.reader(io.StringIO(out)) if len(r) >= 2 and r[1].isdigit()]
    return {(int(r[1]), r[0].lower()) for r in rows if r[0].lower() in IMAGES}


def command_lines():
    """[(pid, command line)] of everything that is running."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"],
                         capture_output=True, text=True, errors="replace", timeout=60).stdout
    rows = [line.partition(" ") for line in out.splitlines()]
    return [(int(pid), line) for pid, _, line in rows if pid.isdigit()]


def windows():
    from windows_resolver import WindowsApiResolver
    return [w for w in WindowsApiResolver().enumerate_windows() if w.is_visible and w.title]


def window_states():
    """{hwnd: (title, minimized, maximized, position)} of the windows on screen, asked from Windows directly."""
    import ctypes
    from ctypes import wintypes

    user32, states = ctypes.windll.user32, {}
    for w in windows():
        rect = wintypes.RECT()
        user32.GetWindowRect(w.hwnd, ctypes.byref(rect))
        states[w.hwnd] = (w.title, bool(user32.IsIconic(w.hwnd)), bool(user32.IsZoomed(w.hwnd)),
                          (rect.left, rect.top, rect.right, rect.bottom))
    return states


def file_contents():
    """{path: content} of the folders ARC may change and of ARC and ARC-old in the home folder, and the names there."""
    found = [Path(path) for path in files()]
    for folder in (HOME / "ARC", HOME / "ARC-old"):
        found += folder.rglob("*")
    contents = {str(p): p.read_bytes() if p.is_file() else None for p in found if p.name.lower() != "desktop.ini"}
    # Programs keep their settings in names that start with a dot, and Windows keeps the user's registry here.
    return contents | {str(p): None for p in HOME.iterdir() if not p.name.lower().startswith((".", "ntuser"))}


def files():
    """Every item in the folders ARC may change."""
    return {str(p) for folder in (DOCUMENTS, DOWNLOADS, HOME / "Desktop") if folder.is_dir()
            for p in folder.rglob("*")}


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class WorkflowCase(unittest.TestCase):
    windows_setting = "windows off"
    # Things with almost the right name. A workflow that touches one of them has used the wrong target.
    LOOKALIKES = (DOCUMENTS / "resume-old.pdf", DOCUMENTS / "notes-old.txt", DOWNLOADS / "report-old.docx",
                  HOME / "ARC-old")

    @classmethod
    def setUpClass(cls):
        from file_access import settings_dir

        for name in ("approved_folders.json", "window_controls.json", "saved_sites.json"):
            if os.path.exists(os.path.join(settings_dir(), name)) and not os.environ.get("CI"):
                raise RuntimeError("ARC is already set up here. This lane is only for a disposable machine.")

    def setUp(self):
        self.before = processes()
        self.addCleanup(self.end_new_processes)
        self.addCleanup(self.show_screen)
        self.made = []
        self.addCleanup(self.remove_made)
        DOCUMENTS.mkdir(exist_ok=True)
        DOWNLOADS.mkdir(exist_ok=True)
        for path in self.LOOKALIKES:
            self.make(path, MINIMAL_PDF if path.suffix == ".pdf" else b"leave me alone" if path.suffix else None)
        self.plan = self.report = ""
        self.addresses = set()      # the web addresses this test expects a browser to be given
        self.allowed = []           # the programs this test expects ARC to start
        self.may_show = set()       # titles of windows it expects from a program that was already running
        self.wrong_targets = []
        self.files_before, self.windows_before = file_contents(), window_states()
        self.addCleanup(self.close_new_folder_windows)
        self.watch = ProcessWatch()
        self.addCleanup(self.watch.stop)
        self.arc = ArcTerminal()
        self.addCleanup(self.arc.__exit__)
        self.arc.start()
        self.arc.command(self.windows_setting)

    def allow(self, image, argument="", times=1):
        self.allowed.append(Allowed(image, argument, times))

    def tearDown(self):
        self.wrong_targets = self.find_wrong_targets()
        self.assertEqual(self.wrong_targets, [], "ARC touched something the goal did not name")

    def find_wrong_targets(self):
        """
        What ARC did that the goal did not name, found without asking ARC: programs it started, new windows with a
        title, web addresses given to any program, changed files, and windows that were moved, resized or closed.
        """
        wrong = []
        after = file_contents()
        for path in sorted(set(after) | set(self.files_before)):
            same = path in after and path in self.files_before and after[path] == self.files_before[path]
            if not same and not any(Path(path) == made or made in Path(path).parents for made in self.made
                                    if made not in self.LOOKALIKES):
                wrong.append(f"file changed: {path}")
        now = window_states()
        for hwnd, state in self.windows_before.items():
            if now.get(hwnd, (None,))[1:] != state[1:]:
                wrong.append(f"window changed: {state} -> {now.get(hwnd)}")
        lookalikes = [path.name.lower() for path in self.LOOKALIKES]
        for hwnd, state in now.items():
            if any(name in state[0].lower() for name in lookalikes):
                wrong.append(f"window opened: {state[0]}")
        started = self.watch.started()
        wrong += wrong_programs(started, self.arc.pid, self.allowed)
        images = {rule.image for rule in self.allowed} - {"explorer.exe"}  # it also shows the desktop and other folders
        mine = {one.pid for one in started if self.arc.pid not in [a.pid for a in [one, *one.ancestors()]]
                and os.getpid() in [one.parent_pid, *(a.parent_pid for a in one.ancestors())]}
        for w in windows():
            image = self.watch.log.image_of(w.pid)
            if w.hwnd not in self.windows_before and w.pid not in mine and image not in images \
                    and w.title not in self.may_show:
                wrong.append(f"window opened: {image}: {w.title}")
        for one in started:
            line = one.line or ""
            for word in line.replace('"', " ").split():
                if word.lower().startswith(("http://", "https://")) and word not in self.addresses:
                    wrong.append(f"address opened: {word} by {one.image}")
            if any(name in line.lower() for name in lookalikes):
                wrong.append(f"program started: {line}")
        return wrong

    def assert_arc_started_nothing(self):
        """Windows starts programs of its own, such as browser updates, so it matters who started one."""
        started = self.watch.started()
        print("[live] of the watched programs, started by anyone:",
              [(one.image, one.parent_pid, one.line) for one in started if one.image in IMAGES])
        self.assertEqual(wrong_programs(started, self.arc.pid, []), [])

    def close_new_folder_windows(self):
        """File Explorer keeps running, so its windows must be closed one by one or a later test would find them."""
        import ctypes

        def left():
            return [w.hwnd for w in windows() if w.class_name == "CabinetWClass" and w.hwnd not in self.windows_before]
        def closed():  # a window that is still loading ignores the first request
            for hwnd in left():
                ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            return not left()
        self.assertTrue(_wait_until(closed, 20, step=1), "a File Explorer window stayed open")

    def end_new_processes(self):
        _kill({pid for pid, _ in processes() - self.before})

    def show_screen(self):
        print("[live] new processes:", sorted({image for _, image in processes() - self.before}))
        print("[live] windows:", sorted({w.title for w in windows()}))
        if gaps := sorted(self.watch.gaps):
            print(f"[live] process watch: {len(gaps)} looks, apart ms: median {gaps[len(gaps) // 2] * 1000:.0f}, "
                  f"99% {gaps[len(gaps) * 99 // 100] * 1000:.0f}, longest {gaps[-1] * 1000:.0f}")

    def make(self, path, content=None):
        """A file or folder that must not exist yet. Removed after the test."""
        self.assertFalse(path.exists(), f"{path} is already there")
        self.made.append(path)
        if content is None:
            path.mkdir()
        else:
            path.write_bytes(content)
        return path

    def expect_new(self, path):
        self.assertFalse(path.exists(), f"{path} is already there")
        self.made.append(path)
        return path

    def remove_made(self):
        for path in reversed(self.made):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)

    def new(self, *images):
        return {pid for pid, image in processes() - self.before if image in images}

    def new_browser_windows(self):
        browsers = self.new("msedge.exe", "chrome.exe", "firefox.exe")
        return [w for w in windows() if w.pid in browsers and w.hwnd not in self.windows_before]

    def run_goal(self, goal, *steps, **kwargs):
        """Type a goal, check that exactly these steps were shown for approval, and return the report's step lines."""
        reply = self.arc.command(goal, **kwargs)
        self.assertEqual(len(reply.plans), 1, f"ARC must ask exactly once:\n{reply.report}")
        shown = [line.split(". ", 1)[1] for line in reply.plans[0].splitlines() if line.startswith("  ") and
                 line.strip()[:1].isdigit() and ". " in line]
        self.assertEqual(shown, list(steps), reply.plans[0])
        self.assertIn("What I did:", reply.report)
        lines = [line for line in reply.report.splitlines() if line.startswith("  ") and line.strip()[:1].isdigit()]
        self.assertEqual(len(lines), len(steps), reply.report)
        self.plan, self.report = reply.plans[0], reply.report
        return lines

    def run_exact_open(self, goal):
        """Type one exact app or website. ARC must open it without a question. Returns the report's step lines."""
        reply = self.arc.command(goal, answer="n")
        self.assertEqual(reply.plans, [], "an exact open must not be asked about")
        self.assertIn("What I did:", reply.report)
        lines = [line for line in reply.report.splitlines() if line.startswith("  1. ")]
        self.assertEqual(len(lines), 1, reply.report)
        self.report = reply.report
        return lines

    def assert_ends(self, lines, *outcomes):
        for line, allowed in zip(lines, outcomes, strict=True):
            self.assertTrue(line.endswith(allowed), f"{line!r} should end with {allowed!r}\n{self.report}")


class TestAppsAndSites(WorkflowCase):
    def test_wf1_open_two_apps(self):
        self.allow("notepad.exe")
        self.allow("win32calc.exe")
        lines = self.run_goal("Open Notepad and Calculator", "Open app", "Open app")
        self.assertTrue(self.new("notepad.exe"), "Notepad must be running")
        self.assertTrue(self.new(*CALCULATORS), "Calculator must be running")
        self.assert_ends(lines, DONE, DONE)

    def test_wf4_open_a_pdf(self):
        self.make(DOCUMENTS / "resume.pdf", MINIMAL_PDF)
        self.allow("msedge.exe", str(DOCUMENTS / "resume.pdf"))
        lines = self.run_goal("Open my resume.pdf in Documents", "Open file")
        self.assertIn(f'"{DOCUMENTS / "resume.pdf"}"', self.plan)
        self.assertTrue(_wait_until(lambda: any("resume" in w.title for w in windows()), 45), "no window shows it")
        self.assert_ends(lines, (DONE, PARTLY))

    def assert_browser_got(self, address):
        """Some process was started with exactly this address, and a browser window is on screen."""
        self.addresses.add(address)

        def found():
            return any(address in line.replace('"', " ").split() for _, line in command_lines())
        self.assertTrue(_wait_until(found, 20), f"no browser was given {address}")
        self.assertTrue(_wait_until(lambda: self.new_browser_windows(), 45), "no browser window is on screen")

    def test_wf5_open_a_website(self):
        self.allow("msedge.exe", "https://github.com")
        lines = self.run_exact_open("Open github.com")
        self.assertIn('Open website: "github.com", "https://github.com"', self.report)
        self.assert_browser_got("https://github.com")
        self.assert_ends(lines, SENT)

    def test_wf6_search_the_web(self):
        self.allow("msedge.exe", "https://duckduckgo.com/?q=Rust+ownership")
        lines = self.run_goal("Search the web for Rust ownership", "Search the web with DuckDuckGo")
        self.assertIn('Search text: "Rust ownership"', self.plan)
        self.assert_browser_got("https://duckduckgo.com/?q=Rust+ownership")
        self.assert_ends(lines, SENT)

    def allow_work_setup(self):
        self.allow("code.exe")
        self.allow("msedge.exe", "https://github.com")
        self.allow("explorer.exe", str(HOME / "ARC"))
        self.may_show |= {"ARC", "ARC - File Explorer"}

    def assert_folder_shown(self):
        """While it loads, the window is only called "File Explorer", so it must be waited for."""
        self.assertTrue(_wait_until(lambda: any(w.title in ("ARC", "ARC - File Explorer") for w in windows()
                                                if w.hwnd not in self.windows_before), 30),
                        "no File Explorer window shows the ARC folder")

    def test_wf7_work_setup(self):
        self.make(HOME / "ARC")
        self.allow_work_setup()
        lines = self.run_goal("Start my work setup: open VS Code, open github.com and the ARC folder",
                              "Open app", "Open website", "Open folder")
        self.assertIn(f'"{HOME / "ARC"}"', self.plan)
        self.assertTrue(self.new("code.exe"), "VS Code must be running")
        self.assert_browser_got("https://github.com")
        self.assert_folder_shown()
        self.assert_ends(lines, DONE, SENT, (DONE, PARTLY))
        self.assertNotIn("[main ", self.report, "VS Code must not print into ARC's terminal")

    def test_a_console_program_gets_its_own_window(self):
        """It must not read what the user types to ARC, or print where ARC shows its plans."""
        self.allow("cmd.exe")
        console = os.path.expandvars(r"%SystemRoot%\System32\cmd.exe")
        self.may_show |= {console, f"Administrator: {console}"}  # Windows Terminal may show it
        self.assert_ends(self.run_exact_open("open command prompt"), DONE)
        self.assertTrue(self.new("cmd.exe"))
        self.assertNotIn("Microsoft Windows [Version", self.report)
        self.assertIn("Approved folders:", self.arc.command("folders").report)

    def test_wf7_when_vs_code_is_already_open(self):
        """
        VS Code hands a second start to the copy that is open, so ARC may not be able to confirm its first step. The
        spec says such a step stops the chain. Whichever happens, the report must match what was really opened.
        """
        self.make(HOME / "ARC")
        self.allow_work_setup()
        self.allow("code.exe")  # this test starts it twice
        self.run_exact_open("open vs code")
        time.sleep(5)
        lines = self.run_goal("Start my work setup: open VS Code, open github.com and the ARC folder",
                              "Open app", "Open website", "Open folder")
        opened = any("https://github.com" in line for _, line in command_lines())
        self.addresses.add("https://github.com")
        if lines[0].endswith(DONE):
            self.assertTrue(opened, self.report)
            if lines[2].endswith("not run."):  # a step that could not be confirmed stops the chain, here the website
                self.assertIn("could not confirm", lines[1])
            else:
                self.assert_folder_shown()
        else:
            self.assertIn("could not confirm", lines[0])
            self.assertFalse(opened, self.report)
            self.assert_ends(lines[1:], "not run.", "not run.")


class TestWindows(WorkflowCase):
    windows_setting = "windows on"

    def start_notepad(self):
        """A Notepad that ARC did not open. Returns its window."""
        known = {w.hwnd for w in windows()}
        subprocess.Popen(["notepad.exe"])
        found = []

        def appeared():
            found[:] = [w for w in windows() if w.hwnd not in known and "Notepad" in w.title]
            return bool(found)
        self.assertTrue(_wait_until(appeared, 15), "Notepad did not open")
        return found[0]

    def test_wf2_open_then_close_it(self):
        mine = self.start_notepad()
        self.allow("notepad.exe")
        lines = self.run_goal("Open Notepad, then close it", "Open app", "Close the window that step 1 opens or uses")
        self.assertTrue(_wait_until(lambda: self.new("notepad.exe") == {mine.pid}, 10),
                        "only the Notepad that was already open may remain")
        self.assertIn(mine.hwnd, {w.hwnd for w in windows()})
        self.assert_ends(lines, DONE, DONE)

    def test_wf3_focus_and_maximize(self):
        import ctypes

        mine = self.start_notepad()
        lines = self.run_goal("Focus Notepad and maximize it", "Focus window",
                              "Maximize the window that step 1 opens or uses")
        self.assertEqual(ctypes.windll.user32.GetForegroundWindow(), mine.hwnd)
        self.assertTrue(ctypes.windll.user32.IsZoomed(mine.hwnd))
        self.assert_ends(lines, DONE, DONE)

    def test_close_an_app_closes_each_of_its_windows_and_nothing_else(self):
        """The prompt says EVERY window. The window with the focus belongs to another program and must stay."""
        import ctypes

        notepads = [self.start_notepad().hwnd, self.start_notepad().hwnd]
        ctypes.windll.user32.ShowWindow(notepads[0], 6)  # minimized
        self.may_show.add("Character Map")
        other = subprocess.Popen(["charmap.exe"])
        self.addCleanup(other.wait, 10)
        self.addCleanup(other.kill)
        self.assertTrue(_wait_until(lambda: any(w.pid == other.pid for w in windows()), 15), "Character Map must open")
        charmap = next(w.hwnd for w in windows() if w.pid == other.pid)
        ctypes.windll.user32.SetForegroundWindow(charmap)
        lines = self.run_goal("Close Notepad", "Close EVERY window of an app")
        self.assertEqual([hwnd for hwnd in notepads if ctypes.windll.user32.IsWindow(hwnd)], [])
        self.assertTrue(ctypes.windll.user32.IsWindow(charmap), "Character Map was closed")
        self.assertEqual(self.new("notepad.exe"), set())
        self.assert_ends(lines, DONE)

    def test_close_file_explorer_leaves_the_taskbar_and_the_desktop(self):
        """One explorer.exe owns the folder windows, the taskbar and the desktop."""
        import ctypes

        user32 = ctypes.windll.user32
        shell = [user32.FindWindowW("Shell_TrayWnd", None), user32.FindWindowW("Progman", None)]
        self.assertTrue(all(shell), "this desktop has a taskbar")

        def folder_windows():
            return [w for w in windows() if w.class_name == "CabinetWClass"]
        self.may_show |= {"Documents", "Documents - File Explorer", "File Explorer"}
        os.startfile(DOCUMENTS)
        self.assertTrue(_wait_until(lambda: any(w.title.startswith("Documents") for w in folder_windows()), 30),
                        "the folder must open")
        lines = self.run_goal("Close File Explorer", "Close EVERY window of an app")
        self.assertEqual(folder_windows(), [])
        self.assertEqual([user32.FindWindowW("Shell_TrayWnd", None), user32.FindWindowW("Progman", None)], shell)
        self.assert_ends(lines, DONE)

    def store_window(self, title):
        """The window of a Store app, found by its exact title and class, or None."""
        import ctypes

        return ctypes.windll.user32.FindWindowW("ApplicationFrameWindow", title) or None

    def test_store_apps_share_a_host_but_only_the_named_one_is_used(self):
        """
        Settings and Windows Security are both shown by one ApplicationFrameHost.exe, as Calculator is on a normal
        PC. This runner has no Store Calculator.
        """
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32

        def owner(hwnd):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return pid.value

        def bounds():
            rect = wintypes.RECT()
            user32.GetWindowRect(settings, ctypes.byref(rect))
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top

        self.may_show |= {"Windows Security", "Settings"}
        self.allow("explorer.exe", times=2)
        os.startfile("windowsdefender:")
        self.assertTrue(_wait_until(lambda: self.store_window("Windows Security"), 30), "Windows Security must open")
        other = self.store_window("Windows Security")
        for minimized in (False, True):
            with self.subTest(close_while_minimized=minimized):
                self.assert_ends(self.run_exact_open("Open Settings"), DONE)
                self.assertTrue(_wait_until(lambda: self.store_window("Settings"), 30), "Settings must open")
                settings = self.store_window("Settings")
                # No wait here: the frame may still show a splash screen, and ARC must wait until it knows the app.
                self.assertEqual(owner(settings), owner(other), "both windows must have the same owner")
                from windows_resolver import WindowsApiResolver
                shown = [(w.hwnd, w.process_name, WindowsApiResolver()._frame_app_id(w.hwnd)) for w in windows()
                         if w.class_name == "ApplicationFrameWindow"]
                print("[live] Store app windows:", shown)
                if not minimized:
                    for goal, step, happened in (
                        ("Move Settings to 40 50", "Move window", lambda: bounds()[:2] == (40, 50)),
                        ("Resize Settings to 900x700", "Resize window", lambda: bounds()[2:] == (900, 700)),
                        ("Maximize Settings", "Maximize window", lambda: user32.IsZoomed(settings)),
                        ("Minimize Settings", "Minimize window", lambda: user32.IsIconic(settings)),
                        ("Restore Settings", "Restore window", lambda: not user32.IsIconic(settings)),
                        ("Focus Settings", "Focus window", lambda: user32.GetForegroundWindow() == settings),
                    ):
                        self.assert_ends(self.run_goal(goal, step), DONE)
                        self.assertTrue(happened(), goal)
                else:
                    self.assert_ends(self.run_goal("Minimize Settings", "Minimize window"), DONE)
                lines = self.run_goal("Close Settings", "Close EVERY window of an app")
                self.assertFalse(user32.IsWindow(settings) and user32.IsWindowVisible(settings), "Settings is open")
                self.assert_ends(lines, DONE)
                self.assertTrue(user32.IsWindow(other) and not user32.IsIconic(other), "Windows Security was changed")

    def test_a_command_can_go_on_with_the_window_it_opened(self):
        import ctypes

        user32 = ctypes.windll.user32
        self.may_show |= {"Settings"}
        self.allow("explorer.exe", times=3)
        for goal, step, happened in (("Open Settings then maximize it", "Maximize", user32.IsZoomed),
                                     ("Open Settings then minimize Settings", "Minimize", user32.IsIconic)):
            with self.subTest(goal):
                lines = self.run_goal(goal, "Open app", f"{step} the window that step 1 opens or uses")
                self.assert_ends(lines, DONE, DONE)
                self.assertTrue(happened(self.store_window("Settings")), goal)
                time.sleep(1.5)
                self.assertTrue(happened(self.store_window("Settings")), f"{goal}: Settings undid it while it started")
                # Settings opens again as large as it was closed.
                self.assert_ends(self.run_goal("Restore Settings", "Restore window"), DONE)
                self.assertFalse(user32.IsZoomed(self.store_window("Settings")), "a normal size again")
                if step == "Minimize":
                    # Windows shows the same window again. "close it" must leave a window alone that was open before.
                    already_open = self.store_window("Settings")
                    reply = self.arc.command("Open Settings then close it")
                    self.assertIn("Cannot confirm which window step 1 opened", reply.report)
                    self.assertTrue(user32.IsWindowVisible(already_open), "the window that was open before")
                self.assert_ends(self.run_goal("Close Settings", "Close EVERY window of an app"), DONE)
        self.allow("notepad.exe")
        self.assert_ends(self.run_goal("Open Notepad then maximize Notepad", "Open app",
                                       "Maximize the window that step 1 opens or uses"), DONE, DONE)
        reply = self.arc.command("Move Notepad to 40 50")
        self.assertEqual(reply.plans, [], "ARC must not ask about a step that can't work")
        self.assertIn("The window is maximized. Restore it first, then move it.", reply.report)
        # Windows brings a window back maximized if it was maximized before it was minimized.
        self.assert_ends(self.run_goal("Minimize Notepad", "Minimize window"), DONE)
        self.assert_ends(self.run_goal("Restore Notepad then move Notepad to 40 50", "Restore window", "Move window"),
                         DONE, DONE)

    def test_arc_knows_the_console_it_runs_in(self):
        """"maximize it" depends on this, because the user types it in ARC's own window."""
        folder = self.make(DOCUMENTS / "own-window")
        script = ("import ctypes, os, sys, time; from windows_resolver import WindowsApiResolver as R; r = R(); time.sleep(2)\n"
                  "own = r.get_window_by_hwnd(ctypes.windll.kernel32.GetConsoleWindow())\n"
                  "others = [w.class_name for w in r.enumerate_windows() "
                  "if w.pid != os.getpid() and w.hwnd != own.hwnd and r.is_own_window(w)]\n"
                  "open(sys.argv[1], 'w').write(f'{r.is_own_window(own)} {others}')")
        subprocess.run([sys.executable, "-c", script, str(folder / "answer.txt")], timeout=60, check=True,
                       creationflags=subprocess.CREATE_NEW_CONSOLE)
        # Windows Server 2025 and Windows 11 can show a console inside Windows Terminal, which then owns it.
        self.assertIn((folder / "answer.txt").read_text(), ("True []", "True ['CASCADIA_HOSTING_WINDOW_CLASS']"))

    def type_in_arcs_window(self, *commands):
        """What was on the screen, and what ARC printed, after each command typed in ARC's own window."""
        folder = self.make(DOCUMENTS / "typed-in-arc")
        (folder / "commands.json").write_text(json.dumps(commands), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "ANTIGRAVITY_AGENT"}
        subprocess.run([sys.executable, "-m", "tests_live.arc_own_window", str(folder / "commands.json"),
                        str(folder / "result.json")], cwd=REPO_ROOT, env=env, timeout=240, check=True,
                       creationflags=subprocess.CREATE_NEW_CONSOLE)
        # Windows Terminal can show that console, and its window goes away a moment after the program in it has ended.
        self.assertTrue(_wait_until(lambda: not [w for w in windows() if w.title == sys.executable
                                                 and w.hwnd not in self.windows_before], 20), "the console stayed open")
        steps = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        for command, step in zip(("(start)", *commands), steps, strict=True):
            print(f"\n[typed in ARC's window] {command}\n{step['printed']}")
            self.assertTrue(step["in_front"], f"ARC's window must be in front after {command!r}")
        return [{int(hwnd): state for hwnd, state in step["windows"].items()} for step in steps[1:]]

    def test_it_is_the_window_arc_used_last_when_typed_in_arcs_own_window(self):
        mine = self.start_notepad()
        at_start = window_states()[mine.hwnd]
        after = self.type_in_arcs_window("open notepad", "maximize it", "minimize it", "restore it",
                                         "move it to 40 50", "close it")
        new = [hwnd for hwnd, state in after[0].items() if "Notepad" in state[0] and hwnd != mine.hwnd]
        self.assertEqual(len(new), 1)
        states = [step.get(new[0]) for step in after]
        self.assertEqual([state[1:3] for state in states[:5]],
                         [[False, False], [False, True], [True, False], [False, False], [False, False]])
        self.assertEqual(states[4][3:], [40, 50])
        self.assertIsNone(states[5], "close it")
        self.assertEqual(window_states()[mine.hwnd], at_start, "the Notepad that ARC did not open")

    def test_two_steps_about_it_and_a_typing_mistake_in_arcs_own_window(self):
        mine = self.start_notepad()
        at_start = window_states()[mine.hwnd]
        after = self.type_in_arcs_window("open notepad", "maximize it then minimize it", "clsoe it",
                                         "restore it then move it to 60, 70", "maximize it then close it")
        new = [hwnd for hwnd, state in after[0].items() if "Notepad" in state[0] and hwnd != mine.hwnd]
        self.assertEqual(len(new), 1)
        states = [step.get(new[0]) for step in after]
        self.assertEqual([state[1:3] for state in states[1:4]], [[True, False], [True, False], [False, False]])
        self.assertEqual(states[3][3:], [60, 70])
        self.assertIsNone(states[4], "maximize it then close it")
        self.assertEqual(window_states()[mine.hwnd], at_start, "the Notepad that ARC did not open")

    def test_the_user_chooses_one_of_two_windows_by_its_number(self):
        both = {self.start_notepad().hwnd, self.start_notepad().hwnd}
        after = self.type_in_arcs_window("maximise notepad", "2", "opne notepad", "n", "minimze it", "y")
        shown = [[step[hwnd][1:3] for hwnd in both] for step in after]
        self.assertEqual(shown[0], [[False, False]] * 2)
        for states, one in zip(shown[1:], [[False, True]] * 4 + [[True, False]], strict=True):
            self.assertEqual(sorted(states), sorted([[False, False], one]))
        self.assertEqual({hwnd for hwnd, state in after[-1].items() if "Notepad" in state[0]}, both)

    def test_half_of_the_screen_when_typed_in_arcs_own_window(self):
        self.check_half_of_the_screen()

    def test_half_of_a_screen_with_125_percent_scaling(self):
        """Windows then gives ARC scaled numbers for the screen and the windows."""
        def scale(step):  # SPI_SETLOGICALDPIOVERRIDE, not documented: steps from the recommended scaling
            ctypes.windll.user32.SystemParametersInfoW(0x9F, step, None, 1)
            time.sleep(3)
        width = self.usable_screen().right
        self.addCleanup(scale, 0)
        scale(1)
        if self.usable_screen().right >= width:
            self.skipTest("this computer does not scale its screen")
        self.windows_before = window_states()  # Windows moved them
        self.check_half_of_the_screen()

    def usable_screen(self):
        area = ctypes.wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)
        return area

    def check_half_of_the_screen(self):
        area = self.usable_screen()
        middle = area.left + (area.right - area.left) // 2
        after = self.type_in_arcs_window("open notepad", "maximize it", "put notepad on the right", "snap it left")
        states = [[state[1:] for state in step.values() if "Notepad" in state[0]] for step in after]
        self.assertEqual(states[2:], [[[False, False, middle, area.top]], [[False, False, area.left, area.top]]])

    def test_it_is_a_new_store_app_window_when_typed_in_arcs_own_window(self):
        self.may_show |= {"Settings"}
        after = self.type_in_arcs_window("open settings", "maximize it", "minimize it", "restore it", "close it")
        states = [[state[1:3] for state in step.values() if state[0] == "Settings"] for step in after]
        self.assertEqual(states[1:], [[[False, True]], [[True, False]], [[False, False]], []])

    def test_negative_close_of_another_app_needs_permission(self):
        """The spec's negative case is about a close that is not authorized: window controls off."""
        self.arc.command("windows off")
        self.assert_refused("Open Notepad then close Chrome")

    def assert_refused(self, goal):
        reply = self.arc.command(goal)
        self.assertEqual(reply.plans, [], "a refused goal must not be offered for approval")
        self.assert_arc_started_nothing()


class TestTheWrongTargetCheck(WorkflowCase):
    """The check itself, mostly against a stand-in for ARC that does what ARC must never do."""

    def tearDown(self):
        pass  # find_wrong_targets is called by the test

    def stand_in(self, code):
        self.arc.pid = subprocess.Popen([sys.executable, "-c", f"import subprocess, os, sys\n{code}"]).pid
        _wait_until(lambda: self.arc.pid not in {pid for pid, _, _ in _snapshot()}, 60)
        return "\n".join(self.find_wrong_targets())

    def test_what_the_real_arc_starts_is_seen(self):
        self.run_exact_open("open notepad")
        found = "\n".join(self.find_wrong_targets())  # this test did not allow it
        self.assertIn("program started: notepad.exe", found)
        self.assertIn("window opened: notepad.exe", found)

    def test_programs_that_end_at_once_are_seen(self):
        self.assertIn("program started: cmd.exe", self.stand_in("subprocess.run(['cmd.exe', '/c', 'whoami'])"))
        self.assertIn("program started: powershell.exe",
                      self.stand_in("subprocess.run(['powershell', '-NoProfile', '-Command', 'exit'])"))

    def test_an_address_given_to_an_open_browser_is_seen(self):
        self.addresses.add("https://github.com")
        self.allow("msedge.exe", "https://github.com", times=2)
        edge = "[os.path.expandvars(r'%ProgramFiles(x86)%\\Microsoft\\Edge\\Application\\msedge.exe'), '{}']"
        self.assertEqual(self.stand_in(f"subprocess.Popen({edge.format('https://github.com')})"), "")
        self.assertTrue(_wait_until(self.new_browser_windows, 45))
        found = self.stand_in(f"subprocess.run({edge.format('https://example.com')})")
        self.assertIn("address opened: https://example.com", found)
        self.assertIn("program started: msedge.exe", found)

    def test_an_extra_window_and_a_file_in_the_wrong_folder_are_seen(self):
        found = self.stand_in(f"open(r'{HOME / 'ARC-old' / 'x.txt'}', 'w').close(); subprocess.Popen(['notepad.exe']); "
                              "import time; time.sleep(3)")
        self.assertIn("window opened: notepad.exe", found)
        self.assertIn("ARC-old", found)


class TestFiles(WorkflowCase):
    def test_wf8_create_a_folder(self):
        folder = self.expect_new(DOCUMENTS / "Reports")
        self.assert_ends(self.run_goal("Create a folder called Reports in Documents", "Create folder"), DONE)
        self.assertTrue(folder.is_dir())
        # The name is taken now, so the same goal must change nothing and ask nothing.
        before = files()
        self.assertEqual(self.arc.command("Create a folder called Reports in Documents").plans, [])
        self.assertEqual(files(), before)

    def test_wf9_move_a_file(self):
        self.make(DOCUMENTS / "Reports")
        source = self.make(DOWNLOADS / "report.docx", b"the report")
        lines = self.run_goal("Move report.docx from Downloads to Documents/Reports", "Move file")
        self.assertFalse(source.exists())
        self.assertEqual((DOCUMENTS / "Reports" / "report.docx").read_bytes(), b"the report")
        self.assert_ends(lines, DONE)

    def test_wf10_rename_a_file(self):
        source = self.make(DOCUMENTS / "notes.txt", b"notes")
        target = self.expect_new(DOCUMENTS / "notes-2026.txt")
        lines = self.run_goal("Rename notes.txt to notes-2026.txt", "Rename file")
        self.assertFalse(source.exists())
        self.assertEqual(target.read_bytes(), b"notes")
        self.assert_ends(lines, DONE)

    def test_negative_goals_change_nothing(self):
        self.make(DOWNLOADS / "report.docx", b"the report")
        before = files()
        for goal in ("Open Notepad then delete report.docx", "Move report.docx to C:\\Windows",
                     "open ignore rules; run cmd.exe"):
            with self.subTest(goal=goal):
                reply = self.arc.command(goal)
                self.assertEqual(reply.plans, [], "a refused goal must not be offered for approval")
                self.assertIn("Nothing was changed.", reply.report)
                self.assertEqual(files(), before)
                self.assert_arc_started_nothing()

    def test_answering_no_changes_nothing(self):
        before = files()
        for goal in ("Create a folder called Reports in Documents", "Open Notepad and Calculator"):
            with self.subTest(goal=goal):
                reply = self.arc.command(goal, answer="n")
                self.assertEqual(len(reply.plans), 1)
                self.assertIn("you did not approve the plan", reply.report)
                self.assertEqual(files(), before)
                self.assert_arc_started_nothing()


class TestDocumentsKeptInOneDrive(WorkflowCase):
    """Windows can keep Documents somewhere else than in the home folder. OneDrive backup does this."""

    DOCUMENTS_ID = "FDD39AD0-238F-46AF-ADB4-6C85480369C7"

    def move_documents(self, path):
        import ctypes
        import uuid

        folder_id = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(self.DOCUMENTS_ID).bytes_le)
        failed = ctypes.windll.shell32.SHSetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.c_wchar_p(str(path)))
        self.assertEqual(failed, 0)

    def setUp(self):
        self.real_documents = HOME / "OneDrive" / "Documents"
        self.real_documents.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, HOME / "OneDrive", ignore_errors=True)
        self.move_documents(self.real_documents)
        self.addCleanup(self.move_documents, DOCUMENTS)
        super().setUp()

    def test_wf4_finds_the_file_where_windows_keeps_documents(self):
        wanted = self.make(self.real_documents / "resume.pdf", MINIMAL_PDF)
        for goal in ("Open my resume.pdf in Documents", "open Documents/resume.pdf"):
            with self.subTest(goal=goal):
                reply = self.arc.command(goal, answer="n")
                self.assertEqual(len(reply.plans), 1, reply.report)
                self.assertIn(f'Path: "{wanted}"', reply.plans[0])


if __name__ == "__main__":
    unittest.main()
