"""
ARC's window (M18) on a real Windows desktop: the real ``arc.py --window``, started without a console as the shortcut
does, driven only with the keyboard and checked with process lists and window titles.

DISPOSABLE CI RUNNER ONLY, like test_live_workflows.py. ARC's settings go to a temporary folder.
"""

import csv
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests_live.arc_terminal import REPO_ROOT
from tests_live.test_live_windows_launch import LIVE_ENABLED, LIVE_SKIP_REASON, _kill, _notepad_pids, _wait_until

READY, ASKING = "ARC", "ARC needs your answer"


@unittest.skipUnless(LIVE_ENABLED, LIVE_SKIP_REASON)
class TestWindow(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="arc_m18_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.note = Path(os.path.realpath(folder.name)) / "arc-live-m18.txt"
        self.note.write_text("hello")
        self.before = _notepad_pids()
        self.addCleanup(lambda: _kill(self.new()))
        env = dict(os.environ, LOCALAPPDATA=folder.name)
        env.pop("ANTIGRAVITY_AGENT", None)
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        self.arc = subprocess.Popen([str(pythonw), "arc.py", "--window"], cwd=REPO_ROOT, env=env)
        self.addCleanup(self.arc.wait, 10)
        self.addCleanup(self.arc.kill)

    def new(self):
        return _notepad_pids() - self.before

    def everything(self):
        out = subprocess.run(["tasklist", "/V", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace").stdout
        rows = [r for r in csv.reader(io.StringIO(out)) if len(r) > 8 and r[1].isdigit()]
        return {(int(r[1]), r[0], r[8]) for r in rows}

    def titles(self):
        from windows_resolver import WindowsApiResolver
        return {w.title: w.hwnd for w in WindowsApiResolver().enumerate_windows() if w.pid == self.arc.pid and w.is_visible}

    def wait_for_title(self, title):
        self.assertTrue(_wait_until(lambda: title in self.titles(), 30), f"no window {title!r}: {self.titles()}")
        self.activate()

    def activate(self):
        """Click the empty right end of the status line, which has no action of its own."""
        import ctypes
        from ctypes import wintypes

        import pyautogui

        hwnd = next(iter(self.titles().values()))
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 40, 40, 0, 0, 0x0001)  # keep the size, come to the top
        rect = wintypes.RECT()
        ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect))
        corner = wintypes.POINT(rect.right - 12, rect.bottom - 8)
        ctypes.windll.user32.ClientToScreen(hwnd, ctypes.byref(corner))
        pyautogui.click(corner.x, corner.y)
        self.assertTrue(_wait_until(lambda: ctypes.windll.user32.GetForegroundWindow() == hwnd, 5), "not in front")

    def press(self, *keys):
        import pyautogui

        for key in keys:
            pyautogui.press(key)
            time.sleep(0.2)

    def type_goal(self, goal):
        import pyautogui

        self.wait_for_title(READY)
        time.sleep(0.5)
        pyautogui.write(goal, interval=0.01)
        self.press("enter")

    def test_keyboard_only(self):
        self.wait_for_title(ASKING)  # first start: may ARC change files in the usual folders?
        self.press("enter")          # no
        self.type_goal(f"open {self.note}")
        self.wait_for_title(ASKING)
        time.sleep(1)
        self.press("enter")          # no
        self.wait_for_title(READY)
        time.sleep(2)
        self.assertEqual(self.new(), set())

        self.type_goal("please open notepad")  # not named exactly, so ARC asks
        self.wait_for_title(ASKING)
        time.sleep(1)                # Yes is active after half a second
        self.press("tab", "space")   # yes
        self.assertTrue(_wait_until(self.new, 30), "Notepad did not open")
        self.wait_for_title(READY)
        _kill(self.new())

        # DIAGNOSTIC, to be removed: what does the default app for .txt do here?
        old = self.everything()
        self.type_goal(f"open {self.note}")
        self.wait_for_title(ASKING)
        time.sleep(1)
        self.press("tab", "space")
        time.sleep(15)
        print("[live] txt opened:", sorted(self.everything() - old), "titles:", self.titles())
        import pyautogui
        pyautogui.screenshot("live-window.png")
        import base64
        print("[live] shot", base64.b64encode(open("live-window.png", "rb").read()).decode())
        _kill({pid for pid, image, _title in self.everything() - old if image in ("OpenWith.exe", "Code.exe", "notepad.exe")})

        self.type_goal("open notepad")  # named exactly, so no question
        self.assertTrue(_wait_until(self.new, 30), "Notepad did not open")
        self.type_goal("exit")
        self.assertEqual(self.arc.wait(30), 0)


if __name__ == "__main__":
    unittest.main()
