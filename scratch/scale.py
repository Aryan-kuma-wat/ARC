import ctypes, subprocess, sys, time
from ctypes import wintypes as w
u = ctypes.windll.user32
u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
u.GetDpiForSystem.restype = w.UINT
def work():
    r = w.RECT(); u.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0); return r.left, r.top, r.right, r.bottom
def rect(h):
    r = w.RECT(); u.GetWindowRect(h, ctypes.byref(r)); return r.left, r.top, r.right - r.left, r.bottom - r.top
if sys.argv[1:] == ["aware"]:
    u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    print("  aware set:", u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)), "dpi", u.GetDpiForSystem(), "work", work()); sys.exit()
if sys.argv[1:] == ["measure"]:
    aw = ctypes.windll.shcore; v = ctypes.c_int(); aw.GetProcessDpiAwareness(None, ctypes.byref(v))
    print("  process awareness", v.value, "dpi", u.GetDpiForSystem(), "work", work(), flush=True)
    subprocess.run([sys.executable, __file__, "aware"])
    p = subprocess.Popen(["notepad.exe"]); time.sleep(6)
    found = []
    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(h, _):
        t = ctypes.create_unicode_buffer(200); u.GetWindowTextW(h, t, 200)
        if u.IsWindowVisible(h) and t.value.endswith("Notepad"): found.append(h)
        return True
    u.EnumWindows(each, 0); h = found[0]; u.ShowWindow(h, 9)
    bad = []
    for x in range(0, 64):
        u.SetWindowPos(h, 0, x, x + 7, 0, 0, 0x215); time.sleep(.01); g = rect(h)[:2]
        if g != (x, x + 7): bad.append(((x, x + 7), g))
    print("  moves off:", len(bad), bad[:6])
    bad = []
    for n in range(500, 564):
        u.SetWindowPos(h, 0, 0, 0, n, n - 90, 0x216); time.sleep(.01); g = rect(h)[2:]
        if g != (n, n - 90): bad.append(((n, n - 90), g))
    print("  sizes off:", len(bad), bad[:6])
    bad = []
    for x in range(0, 64):
        for n in (500, 511, 512, 513):
            u.SetWindowPos(h, 0, x, x, 0, 0, 0x215); u.SetWindowPos(h, 0, 0, 0, n, n, 0x216); g = rect(h)
            if g != (x, x, n, n): bad.append(((x, n), g))
    print("  move then size off:", len(bad), "of 256", bad[:8])
    subprocess.run(["taskkill", "/IM", "notepad.exe", "/F"], capture_output=True); sys.exit()
for step in (0, 1, 2, 3):
    ok = u.SystemParametersInfoW(0x9F, step, None, 1); time.sleep(3)
    print("scale step", step, "set:", ok, flush=True)
    subprocess.run([sys.executable, __file__, "measure"])
