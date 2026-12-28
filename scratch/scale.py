import ctypes, subprocess, sys, time, os
from ctypes import wintypes as w
u = ctypes.windll.user32; d = ctypes.windll.dwmapi; k = ctypes.windll.kernel32
u.GetWindow.restype = w.HWND; u.GetWindow.argtypes = [w.HWND, w.UINT]
u.GetAncestor.restype = w.HWND; u.GetAncestor.argtypes = [w.HWND, w.UINT]
u.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]; d.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]
k.OpenProcess.restype = w.HANDLE; k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
def name(pid):
    h = k.OpenProcess(0x1000, False, pid); b = ctypes.create_unicode_buffer(500); n = w.DWORD(500)
    return os.path.basename(b.value) if h and k.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n)) else "?"
def show(label):
    print("==", label, flush=True)
    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(h, _):
        t = ctypes.create_unicode_buffer(200); u.GetWindowTextW(h, t, 200)
        c = ctypes.create_unicode_buffer(200); u.GetClassNameW(h, c, 200)
        p = w.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(p)); v = bool(u.IsWindowVisible(h)); n = name(p.value)
        pop = "opup" in t.value + c.value
        if not (pop or t.value == "Calculator" or n.lower() == "calculatorapp.exe"): return True
        r = w.RECT(); u.GetWindowRect(h, ctypes.byref(r)); cl = w.DWORD(); d.DwmGetWindowAttribute(h, 14, ctypes.byref(cl), 4)
        print(" ", h, repr(t.value), c.value, n, "vis", v, "cloaked", cl.value, "owner", u.GetWindow(h, 4), "style", hex(u.GetWindowLongW(h, -16) & 0xffffffff), "ex", hex(u.GetWindowLongW(h, -20) & 0xffffffff), (r.left, r.top, r.right, r.bottom), flush=True)
        return True
    u.EnumWindows(each, 0)
def ps(c):
    r = subprocess.run(["powershell", "-NoProfile", "-Command", c], capture_output=True, text=True, timeout=240); print(r.stdout[-2500:], r.stderr[-1500:], flush=True)
ps("winget install --id 9WZDNCRFHVN5 --source msstore --accept-package-agreements --accept-source-agreements --disable-interactivity | Select -Last 1; Get-AppxPackage *Calculator* | fl Name,Version")


import json, pathlib
docs = pathlib.Path.home() / "Documents"; docs.mkdir(exist_ok=True); (docs / "report.txt").write_text("demo")
json.dump(["folders", "folders add " + str(docs), "windows on", "open notepad", "open calculator", "put notepad and calculator side by side", "maximise notpad", "y", "restore it",
  "create a folder called ARC Demo in Documents", "copy report.txt from Documents to ARC Demo in Documents", "copy report.txt from Documents to Documents/ARC Demo",
  "search youtube for lofi music", "open calculator then delete report.txt", "move report.txt from Documents to C:\\Windows", "close notepad", "trace",
  "routines add morning setup: open notepad then open github.com", "run morning setup", "history on", "history"], open("c.json", "w"))
subprocess.run([sys.executable, "-m", "tests_live.arc_own_window", "c.json", "r.json"], timeout=400, creationflags=16)
for step in json.load(open("r.json")): print(step["printed"]); print("   ", [v for v in step["windows"].values()], flush=True)
print(sorted(str(p.relative_to(docs)) for p in docs.rglob("*")))
