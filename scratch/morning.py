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

for label, wid in (("brave", "Brave.Brave"), ("claude", "Anthropic.Claude"), ("code", "Microsoft.VisualStudioCode"), ("chrome", "Google.Chrome")):
    print("=====", label, flush=True)
    ps(f"winget install --id {wid} --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity | Select -Last 2; Get-StartApps | ? Name -match '{label}' | fl Name,AppID")
import json, glob
code = [p for p in (os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\bin"), r"C:\Program Files\Microsoft VS Code\bin") if os.path.isdir(p)][0]
node = r"C:\Program Files\nodejs"; os.makedirs(node, exist_ok=True)
for n in ("claude", "claude.cmd"): open(os.path.join(node, n), "w").close()
os.environ["PATH"] = code + ";" + node + ";" + os.environ["PATH"]
print("WHERE", subprocess.run(["where.exe", "code"], capture_output=True, text=True).stdout, subprocess.run(["where.exe", "claude"], capture_output=True, text=True).stdout, flush=True)
import shutil, winreg
home = os.path.dirname(code)
print("INSTALL", home, os.listdir(home), flush=True)
shutil.copy(os.path.join(home, "Code.exe"), os.path.join(home, "old_Code.exe"))
for v in ("5333c1dd67", "b0a88f1ae0"): os.makedirs(os.path.join(home, v), exist_ok=True)
menu = os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs")
for place in (menu, os.path.join(menu, "Visual Studio Code")):
    os.makedirs(place, exist_ok=True)
    ps(rf"$l=(New-Object -ComObject WScript.Shell).CreateShortcut('{place}\Visual Studio Code.lnk'); $l.TargetPath='{home}\Code.exe'; $l.Save()")
with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\App Paths\code.exe") as key:
    winreg.SetValueEx(key, "", 0, winreg.REG_SZ, home + r"\Code.exe")
ps(r'''$s = New-Object -ComObject WScript.Shell
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu","$env:ProgramData\Microsoft\Windows\Start Menu" -Recurse -Filter "*code*.lnk" -ErrorAction SilentlyContinue | % { "SHORTCUT $($_.FullName) -> $($s.CreateShortcut($_.FullName).TargetPath)" }
"APPPATH " + (Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\code.exe").'(default)' ''')
os.makedirs(r"C:\Some Work\ARC and more", exist_ok=True)
old = os.path.abspath("../old"); ROUTINE = r'routines add my morning work: open "C:\Some Work\ARC and more" in vs code then open youtube in brave then open chrome then open claude then put claude and brave side by side'
for label, sha in (("0.9.8", "8d8675ef283d5e047d3e503b427f9c17e270ed87"), ("main", "d53dd50b56cc7c3a57c405fad0da27773a4b5c7b")):
    there = old + sha[:7]
    for c in (["git", "fetch", "-q", "--depth", "1", "origin", sha], ["git", "worktree", "add", "-q", "--detach", there, sha]):
        r = subprocess.run(c, capture_output=True, text=True); print(c[1], r.returncode, r.stderr[-300:], flush=True)
    shutil.copy("tests_live/arc_own_window.py", os.path.join(there, "tests_live", "arc_own_window.py"))
    lines = ["windows on", ROUTINE, "run morning work"]
    json.dump(lines, open(os.path.join(there, "c.json"), "w"))
    subprocess.run([sys.executable, "-m", "tests_live.arc_own_window", "c.json", "r.json"], timeout=300, creationflags=16, cwd=there)
    print("######## OLD", label, open(os.path.join(there, "arc.py"), encoding="utf-8").read().split("VERSION = ")[1][:7])
    print(json.load(open(os.path.join(there, "r.json")))[-1]["printed"][-1500:], flush=True)
print("######## NEW", flush=True)
sys.path.insert(0, os.getcwd())
from app_resolver import AppResolver
print("ALL", AppResolver().resolve("vs code"))
print("NO PATH SCRIPT", AppResolver(enable_execution_alias=False).resolve("vs code"), flush=True)
ps("Set-DisplayResolution -Width 1920 -Height 1080 -Force; Get-DisplayResolution")
os.makedirs(r"C:\Some Work\ARC and more", exist_ok=True); open(r"C:\Some Work\ARC and more\a.txt", "w").close()
cmds = ["windows on", r'routines add my morning work: open "C:\Some Work\ARC and more" in vs code then open youtube in brave then open chrome then open claude then put claude and brave side by side',
        "start my morning work", "help", "run my morning work", "open claude", "maximize claude", "minimize claude", "open youtube in brave", "open notepad then put notepad and claude side by side"]
json.dump(cmds, open("c.json", "w"))
subprocess.run([sys.executable, "-m", "tests_live.arc_own_window", "c.json", "r.json"], timeout=600, creationflags=16)
for c, step in zip(["(start)"] + cmds, json.load(open("r.json"))):
    if c != "help": print("####", c); print(step["printed"][-6000:], flush=True); print([v for v in step["windows"].values()])
print(windows({}).values())
