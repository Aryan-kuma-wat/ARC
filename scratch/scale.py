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
                        ("telegram", "Telegram.TelegramDesktop", "winget"), ("spotify", "9NCBCSZSJRSB", "msstore")):
    print("=====", label, flush=True); old = windows({})
    try:
        ps(f"winget install --id {wid} --source {src} --accept-package-agreements --accept-source-agreements --disable-interactivity | Select -Last 1; Get-StartApps | ? Name -match '{label}' | fl Name,AppID")
        subprocess.run(["powershell", "-NoProfile", "-Command", f"$a=(Get-StartApps | ? Name -match '{label}' | Select -First 1).AppID; if($a){{Start-Process ('shell:AppsFolder\\'+$a)}}"], timeout=60)
    except Exception as e: print("failed", e)
    time.sleep(20)
    for v in windows(old).values(): print("  WINDOW", v, flush=True)
    ps(f"Get-Process | ? {{$_.Name -match '{label}|olk'}} | Select -Unique Name,Path | ft -Wrap")
