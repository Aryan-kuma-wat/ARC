"""TEMPORARY diagnosis, not for merge: what does the first Edge start on a fresh machine show?"""
import base64, ctypes, io, os, subprocess, sys, time
from ctypes import wintypes
from pathlib import Path
from tests_live.test_live_workflows import MINIMAL_PDF, command_lines
from tests_live.test_live_windows_launch import _kill, _pids

variant = ["pdf", "pdf", "policy-pdf", "policy-pdf", "site", "policy-site", "site-kill-pdf", "site-kill-pdf",
           "policy-site-kill-pdf", "warm-pdf"][int(sys.argv[1])]
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
u = ctypes.windll.user32

def tops():
    pids, rows = _pids("msedge.exe"), []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        pid = wintypes.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids:
            t, c, r = ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(100), wintypes.RECT()
            u.GetWindowTextW(h, t, 300); u.GetClassNameW(h, c, 100); u.GetWindowRect(h, ctypes.byref(r))
            if "Chrome_WidgetWin" in c.value:
                rows.append((bool(u.IsWindowVisible(h)), t.value, c.value, r.right - r.left, r.bottom - r.top))
        return True
    u.EnumWindows(cb, 0)
    return len(pids), sorted(set(rows), key=str)

def shot(tag):
    from PIL import ImageGrab
    b = io.BytesIO(); im = ImageGrab.grab().convert("RGB"); im.thumbnail((800, 600)); im.save(b, "JPEG", quality=45)
    print(f"IMG {tag} {base64.b64encode(b.getvalue()).decode()}", flush=True)

def watch(tag, seconds):
    t0, last = time.time(), None
    while time.time() - t0 < seconds:
        now = tops()
        if now[1] != last:
            print(f"T {tag} {time.time() - t0:.1f}s processes={now[0]} {now[1]}", flush=True); last = now[1]
        time.sleep(0.5)
    shot(tag)
    for pid, line in command_lines():
        if "msedge" in line.lower() and "--type=" not in line: print("CMD", tag, pid, line)

print("VARIANT", variant, "edge before:", len(_pids("msedge.exe")), flush=True)
if "policy" in variant:
    subprocess.run(["reg", "add", r"HKLM\SOFTWARE\Policies\Microsoft\Edge", "/v", "HideFirstRunExperience", "/t", "REG_DWORD", "/d", "1", "/f"], check=True)
pdf = Path.home() / "Documents" / "resume.pdf"; pdf.parent.mkdir(exist_ok=True); pdf.write_bytes(MINIMAL_PDF)
if "site" in variant:
    subprocess.Popen([EDGE, "https://github.com"]); watch("site", 8 if "kill" in variant else 75)
    if "kill" in variant: _kill(_pids("msedge.exe")); time.sleep(2)
if variant == "warm-pdf":
    subprocess.Popen([EDGE, "about:blank"]); watch("blank", 75); _kill(_pids("msedge.exe")); time.sleep(2)
if "pdf" in variant:
    os.startfile(str(pdf)); watch("pdf", 75)
