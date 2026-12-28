"""
Runs the real ``arc.py`` in the console that this script gets, with that window in front whenever a command is typed.

The other live tests drive ARC through a hidden pseudo console, so ARC's window is never in front there. A user has to be
in ARC's window to type, and "it" depends on what is in front. Only ``input`` is replaced: it brings ARC's window to the
front, notes the windows on the screen, and returns the next command. Every question is answered with yes.

    python -m tests_live.arc_own_window commands.json result.json
"""

import builtins
import ctypes
import json
import runpy
import sys
import time


def own_window():
    return ctypes.windll.user32.GetAncestor(ctypes.windll.kernel32.GetConsoleWindow(), 3)  # GA_ROOTOWNER


def bring_to_front(timeout=15):
    user32, deadline = ctypes.windll.user32, time.monotonic() + timeout
    while time.monotonic() < deadline:
        user32.SwitchToThisWindow(own_window(), True)
        user32.SetForegroundWindow(own_window())
        time.sleep(0.3)
        if user32.GetForegroundWindow() == own_window():
            return True
    return False


def look():
    """{hwnd: [title, minimized, maximized, left, top]} of the windows on the screen."""
    from ctypes import wintypes

    from windows_resolver import WindowsApiResolver

    user32, seen = ctypes.windll.user32, {}
    for window in WindowsApiResolver().enumerate_windows():
        if window.is_visible and window.title:
            rect = wintypes.RECT()
            user32.GetWindowRect(window.hwnd, ctypes.byref(rect))
            seen[window.hwnd] = [window.title, bool(user32.IsIconic(window.hwnd)), bool(user32.IsZoomed(window.hwnd)),
                                 rect.left, rect.top]
    return seen


class Copy:
    """Writes to the console and keeps the text."""

    def __init__(self, console):
        self.console, self.text = console, ""

    def write(self, text):
        self.text += text
        return self.console.write(text)

    def __getattr__(self, name):
        return getattr(self.console, name)


def main(commands_file, result_file):
    with open(commands_file, encoding="utf-8") as fh:
        commands = json.load(fh)
    left, steps, copy = list(commands), [], Copy(sys.stdout)

    last = ['']

    def type_next(prompt=""):
        copy.write(prompt)
        if "[y/N]" in prompt:
            return "n" if last[-1] == "close notepad" else "y"
        time.sleep(1.5)  # an app may still be drawing its window
        in_front = bring_to_front()
        steps.append({"in_front": in_front, "windows": look(), "printed": copy.text})
        copy.text = ""
        last.append(left.pop(0) if left else "exit")
        return last[-1]

    builtins.input, sys.stdout, sys.argv = type_next, copy, ["arc.py"]
    try:
        runpy.run_path("arc.py", run_name="__main__")
    finally:
        with open(result_file, "w", encoding="utf-8") as fh:
            json.dump(steps, fh)


if __name__ == "__main__":
    main(*sys.argv[1:])
