"""
ARC's window (M18) on a real Windows desktop: the real ``arc.py --window``, started without a console as the shortcut
does, or the installed ARC-Window.exe (ARC_LIVE_PROGRAM), driven only with the keyboard and checked with process lists and window titles.

DISPOSABLE CI RUNNER ONLY, like test_live_workflows.py. ARC's settings go to a temporary folder.
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests_live.arc_terminal import REPO_ROOT, installed_program_env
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
        if installed := os.environ.get("ARC_LIVE_PROGRAM"):
            command, env = [str(Path(installed).with_name("ARC-Window.exe"))], installed_program_env()
        else:
            command, env = [str(Path(sys.executable).with_name("pythonw.exe")), "arc.py", "--window"], dict(os.environ)
            env.pop("ANTIGRAVITY_AGENT", None)
        self.arc = subprocess.Popen(command, cwd=REPO_ROOT, env=dict(env, LOCALAPPDATA=folder.name))
        self.addCleanup(self.arc.wait, 10)
        self.addCleanup(self.arc.kill)

    def new(self):
        return _notepad_pids() - self.before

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
        self.assertEqual(self.new(), set())

        self.type_goal("please open notepad")  # not named exactly, so ARC asks. The CI machine has no app for .txt
        self.wait_for_title(ASKING)
        time.sleep(1)                # Yes is active after half a second
        self.press("tab", "space")   # yes
        self.assertTrue(_wait_until(self.new, 30), "Notepad did not open")
        self.wait_for_title(READY)
        _kill(self.new())

        self.type_goal("open notepad")  # named exactly, so no question
        self.assertTrue(_wait_until(self.new, 30), "Notepad did not open")
        self.type_goal("exit")
        self.assertEqual(self.arc.wait(30), 0)


if __name__ == "__main__":
    unittest.main()
