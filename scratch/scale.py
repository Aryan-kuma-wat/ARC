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

u.FindWindowW.restype = w.HWND
def move(x, y, click=0):
    u.SetCursorPos(x, y); u.mouse_event(1, 1, 1, 0, 0); time.sleep(.3); u.mouse_event(1, 1, 0, 0, 0)
    if click: u.mouse_event(2 * click if click == 1 else 8, 0, 0, 0, 0); time.sleep(.1); u.mouse_event(4 if click == 1 else 16, 0, 0, 0, 0)
subprocess.run(["cmd", "/c", "start", "", "calculator:"]); time.sleep(12)
r = w.RECT(); h = u.FindWindowW("ApplicationFrameWindow", "Calculator"); u.GetWindowRect(h, ctypes.byref(r)); print(r.left, r.top, r.right, r.bottom)
for dx, dy in ((28, 52), (150, 52), (r.right - r.left - 28, 52), (60, 250), (120, 300)):
    move(r.left + dx, r.top + dy); time.sleep(2)
show("after hovering")
move(r.left + 150, r.top + 130, 2); time.sleep(2); show("context menu on the result"); 
move(r.left + 28, r.top + 52, 1); time.sleep(2); show("menu open")
u.keybd_event(0x1B, 0, 0, 0); u.keybd_event(0x1B, 0, 2, 0); time.sleep(4); show("closed again")
u.ShowWindow(h, 6); time.sleep(2); show("minimized")
