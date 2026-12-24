"""
Drives the real ``python arc.py`` in a real Windows pseudo console (W10 Phase 1 gate).

ARC asks for approval only when stdin and stdout are a terminal, so a pipe cannot be used: this types the command,
reads the plan ARC prints, and answers it, as the user does. Nothing in ARC is patched or replaced.

Set ARC_LIVE_PROGRAM to the path of an installed ARC.exe to drive that instead of ``python arc.py``.
"""

import os
import re
import sys
import threading
import time
from dataclasses import dataclass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUESTION = "Run this plan? [y/N]"

_FORWARD = re.compile(r"\x1b\[(\d*)C")          # the console sends "move right" instead of a run of spaces
_NEW_ROW = re.compile(r"\x1b\[\d*(?:;\d*)?H")    # and an absolute position instead of some line breaks
_OTHER = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_=>]")


def plain_text(raw):
    text = _FORWARD.sub(lambda m: " " * int(m.group(1) or 1), raw)
    text = _OTHER.sub("", _NEW_ROW.sub("\n", text))
    return text.replace("\r", "")


@dataclass
class Reply:
    plans: list   # the text shown before each question
    report: str   # everything printed after the last answer


def installed_program_env(**extra):
    """The environment of a computer without Python, API key or developer settings."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("PYTHON", "ARC_", "GEMINI_")) and k.upper() not in ("ANTIGRAVITY_AGENT", "PATH")}
    folders = os.environ.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(f for f in folders if not os.path.isfile(os.path.join(f, "python.exe")))
    return dict(env, **extra)


class ArcTerminal:
    """One ARC session. Use as a context manager."""

    def __init__(self, *args, program=os.environ.get("ARC_LIVE_PROGRAM")):
        from winpty import PtyProcess

        if program:
            command, folder, env = [program], os.path.expanduser("~"), installed_program_env()
        else:
            command, folder = [sys.executable, os.path.join(REPO_ROOT, "arc.py")], REPO_ROOT
            env = dict(os.environ, PYTHONIOENCODING="utf-8")
            env.pop("ANTIGRAVITY_AGENT", None)
        self._raw, self._ended = "", False
        # Wide and tall, so that the console never wraps or scrolls a line that a test reads.
        self._pty = PtyProcess.spawn([*command, *args], cwd=folder, env=env, dimensions=(500, 1000))
        self.pid = self._pty.pid
        threading.Thread(target=self._read, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        try:
            self._pty.close(force=True)
        except PermissionError:  # Windows says this when ARC is already ending
            deadline = time.monotonic() + 10
            while self._pty.isalive():
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)

    def _read(self):
        try:
            while True:
                self._raw += self._pty.read(65536)
        except (EOFError, OSError):
            self._ended = True

    def _wait(self, start, timeout):
        """Text after ``start`` once ARC asks a question or shows its "> " prompt, and which of the two it is."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            seen = self._raw
            text = plain_text(seen[start:]).rstrip()
            asks = text.endswith(QUESTION)
            if (asks or re.search(r"(?:^|\n)>$", text)) and seen == self._raw:
                time.sleep(0.4)
                if seen == self._raw:  # nothing more is coming
                    return text, asks
            if self._ended:
                break
            time.sleep(0.05)
        raise AssertionError(f"ARC did not come back to its prompt in {timeout} s. It printed:\n{plain_text(self._raw)}")

    def _type(self, line):
        start = len(self._raw)
        self._pty.write(line + "\r")
        return start

    def start(self, answer="y", timeout=90):
        """Wait until ARC is ready. The first start asks which folders ARC may change files in."""
        return self._finish(0, answer, timeout, [])

    def command(self, line, answer="y", timeout=120):
        return self._finish(self._type(line), answer, timeout, [])

    def _finish(self, start, answer, timeout, plans):
        while True:
            text, asks = self._wait(start, timeout)
            if not asks:
                print(f"\n[terminal]\n{text}", flush=True)
                return Reply(plans, text)
            print(f"\n[terminal]\n{text} {answer}", flush=True)
            plans.append(text)
            start = self._type(answer)
