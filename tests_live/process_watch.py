"""
Notices every program that starts during a live test, also one that ends again at once, and who started it.

It asks Windows directly for the list of processes again and again. A program that ends between two looks is missed;
the live tests print how far apart the looks were. A process whose starter was missed cannot be traced back to ARC; its windows are still checked.
"""

import os
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

# What ARC runs to look around, and a text its command line must contain. Any other use is reported.
_LOOKUPS = {"tasklist.exe": ("",), "where.exe": ("",), "conhost.exe": ("",),
            "powershell.exe": ("Get-StartApps", "Get-Process | Where-Object")}


@dataclass(eq=False)
class Started:
    pid: int
    image: str
    parent: Optional["Started"]   # None: started by something that was running before
    parent_pid: int
    line: Optional[str] = None    # None: ended before its command line could be read

    def ancestors(self):
        found, one = [], self.parent
        while one is not None:
            found.append(one)
            one = one.parent
        return found


@dataclass
class Allowed:
    """One program a goal may start, at most ``times`` times. Its command line must end with ``argument``."""
    image: str
    argument: str = ""
    times: int = 1


@dataclass
class ProcessLog:
    before: dict = field(default_factory=dict)    # {pid: image} of what was running at the start
    live: dict = field(default_factory=dict)      # {pid: Started}
    last: dict = field(default_factory=dict)      # {pid: Started}, also those that ended
    started: list = field(default_factory=list)

    def update(self, rows, read_line):
        """``rows``: [(pid, parent pid, image)] of everything that is running now."""
        now = {pid for pid, _, _ in rows}
        self.live = {pid: one for pid, one in self.live.items() if pid in now}
        self.before = {pid: image for pid, image in self.before.items() if pid in now}
        new = [row for row in rows if row[0] not in self.live and row[0] not in self.before]
        fresh = []
        for pid, parent_pid, image in new:
            one = Started(pid, image.lower(), None, parent_pid, read_line(pid))
            self.live[pid] = one
            fresh.append(one)
        for one in fresh:
            parent = self.last.get(one.parent_pid) if one.parent_pid not in self.live else self.live[one.parent_pid]
            one.parent = parent if parent is not one and one.parent_pid not in self.before else None
        for one in fresh:
            self.last[one.pid] = one
        self.started += fresh
        for one in self.live.values():
            if one.line is None:
                one.line = read_line(one.pid)

    def image_of(self, pid):
        return self.live[pid].image if pid in self.live else self.before.get(pid, "")


def wrong_programs(started, arc_pid, allowed):
    """Every program that ARC started and the goal did not ask for. What an allowed program starts is its own affair."""
    wrong, used = [], Counter()
    for one in started:
        above = one.ancestors()
        if arc_pid not in [a.pid for a in above]:
            continue
        between = above[:[a.pid for a in above].index(arc_pid)]
        if any(a.image == rule.image for a in between for rule in allowed):
            continue
        line = (one.line or "").strip()
        if one.image in _LOOKUPS and any(text in line for text in _LOOKUPS[one.image]):
            continue
        for number, rule in enumerate(allowed):
            if (one.image == rule.image and used[number] < rule.times
                    and line.replace('"', "").rstrip().endswith(rule.argument)):
                used[number] += 1
                break
        else:
            wrong.append(f"program started: {one.image}: {one.line}")
    return wrong


class ProcessWatch:
    def __init__(self):
        self.log = ProcessLog(before={pid: image.lower() for pid, _, image in _snapshot()})
        self._lock, self._stop, self.problem = threading.Lock(), threading.Event(), None
        self.gaps = []  # seconds between two looks
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def look(self):
        with self._lock:
            self.log.update(_snapshot(), _command_line)

    def _run(self):
        try:
            last = time.perf_counter()
            while not self._stop.is_set():
                self.look()
                time.sleep(0.001)
                now = time.perf_counter()
                self.gaps.append(now - last)
                last = now
        except Exception as exc:  # reported by the test: a watch that stopped has seen nothing
            self.problem = repr(exc)

    def started(self):
        self.look()
        if self.problem:
            raise RuntimeError(f"the process watch stopped: {self.problem}")
        with self._lock:
            return list(self.log.started)

    def stop(self):
        self._stop.set()
        self._thread.join(5)


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _k.CreateToolhelp32Snapshot.restype = _k.OpenProcess.restype = wintypes.HANDLE
    _k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k.Process32FirstW.argtypes = _k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k.CloseHandle.argtypes = [wintypes.HANDLE]
    _query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    _query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    _query.restype = ctypes.c_long

    def _snapshot():
        handle = _k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry, rows = _Entry(dwSize=ctypes.sizeof(_Entry)), []
            more = _k.Process32FirstW(handle, ctypes.byref(entry))
            while more:
                rows.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
                more = _k.Process32NextW(handle, ctypes.byref(entry))
            return rows
        finally:
            _k.CloseHandle(handle)

    def _command_line(pid):
        handle = _k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            size = wintypes.ULONG(0)
            _query(handle, 60, None, 0, ctypes.byref(size))  # ProcessCommandLineInformation
            if not size.value:
                return None
            data = ctypes.create_string_buffer(size.value)
            if _query(handle, 60, data, size.value, ctypes.byref(size)) < 0:
                return None
            text = _UnicodeString.from_buffer(data)
            return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer else None
        finally:
            _k.CloseHandle(handle)
