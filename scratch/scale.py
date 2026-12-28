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

def windows(old):
    out = {}
    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(h, _):
        t = ctypes.create_unicode_buffer(200); u.GetWindowTextW(h, t, 200); c = ctypes.create_unicode_buffer(200); u.GetClassNameW(h, c, 200)
        p = w.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if t.value and u.IsWindowVisible(h): out[h] = (t.value, c.value, name(p.value))
        return True
    u.EnumWindows(each, 0)
    return {h: v for h, v in out.items() if h not in old}
sys.path.insert(0, os.getcwd())

for label, wid, src in (("whatsapp", "9NKSQGP7F2NH", "msstore"), ("teams", "Microsoft.Teams", "winget"), ("outlook", "9NRX63209R7B", "msstore"),
                        ("photos", "9WZDNCRFJBH4", "msstore"), ("camera", "9WZDNCRFJBBG", "msstore")):
    print("=====", label, flush=True)
    ps(f"winget install --id {wid} --source {src} --accept-package-agreements --accept-source-agreements --disable-interactivity | Select -Last 1; Get-StartApps | ? Name -match '{label}' | fl Name,AppID")
import json
cmds = ["windows on"]
for a in ("whatsapp", "teams", "photos", "camera", "microsoft store"): cmds += [f"open {a}", f"maximize {a}", f"minimize {a}", f"restore {a}", f"close {a}"]
cmds += ["open outlook", "maximize it", "close it"]
json.dump(cmds, open("c.json", "w"))
subprocess.run([sys.executable, "-m", "tests_live.arc_own_window", "c.json", "r.json"], timeout=500, creationflags=16)
for c, step in zip(["(start)"] + cmds, json.load(open("r.json"))): print("####", c); print(step["printed"][-700:], flush=True)
print(windows({}).values())
