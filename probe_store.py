"""Temporary CI probe: how Windows hosts Store app windows. Removed in the next commit."""
import ctypes, os, subprocess, sys, time
from ctypes import wintypes as w
u=ctypes.windll.user32; k=ctypes.windll.kernel32; dwm=ctypes.windll.dwmapi; sh=ctypes.windll.shell32
CB=ctypes.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
u.EnumChildWindows.argtypes=[w.HWND,CB,w.LPARAM]; u.EnumWindows.argtypes=[CB,w.LPARAM]
u.GetWindowThreadProcessId.argtypes=[w.HWND,ctypes.POINTER(w.DWORD)]
u.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,ctypes.c_int]; u.GetWindowTextW.argtypes=[w.HWND,w.LPWSTR,ctypes.c_int]
u.PostMessageW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM]; u.ShowWindow.argtypes=[w.HWND,ctypes.c_int]
k.OpenProcess.restype=w.HANDLE; k.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,ctypes.POINTER(w.DWORD)]
k.CloseHandle.argtypes=[w.HANDLE]; dwm.DwmGetWindowAttribute.argtypes=[w.HWND,w.DWORD,ctypes.c_void_p,w.DWORD]
class GUID(ctypes.Structure): _fields_=[("a",w.DWORD),("b",w.WORD),("c",w.WORD),("d",ctypes.c_ubyte*8)]
class PK(ctypes.Structure): _fields_=[("g",GUID),("pid",w.DWORD)]
class PV(ctypes.Structure): _fields_=[("vt",w.USHORT),("r",w.USHORT*3),("p",ctypes.c_void_p),("q",ctypes.c_void_p)]
IPS=GUID(0x886d8eeb,0x8cf2,0x4446,(ctypes.c_ubyte*8)(0x8d,0x02,0xcd,0xba,0x1d,0xbd,0xcf,0x99))
AK=PK(GUID(0x9F4C2855,0x9F79,0x4B39,(ctypes.c_ubyte*8)(0xA8,0xD0,0xE1,0xD4,0x2D,0xE1,0xD5,0xF3)),5)
sh.SHGetPropertyStoreForWindow.argtypes=[w.HWND,ctypes.POINTER(GUID),ctypes.POINTER(ctypes.c_void_p)]
def aumid(h):
    p=ctypes.c_void_p()
    hr=sh.SHGetPropertyStoreForWindow(h,ctypes.byref(IPS),ctypes.byref(p))
    if hr or not p: return f"hr={hr:#x}"
    vt=ctypes.cast(ctypes.cast(p,ctypes.POINTER(ctypes.c_void_p))[0],ctypes.POINTER(ctypes.c_void_p))
    pv=PV(); hr=ctypes.WINFUNCTYPE(ctypes.c_long,ctypes.c_void_p,ctypes.POINTER(PK),ctypes.POINTER(PV))(vt[5])(p,ctypes.byref(AK),ctypes.byref(pv))
    s=ctypes.wstring_at(pv.p) if pv.vt==31 and pv.p else f"vt={pv.vt}"
    ctypes.WINFUNCTYPE(w.ULONG,ctypes.c_void_p)(vt[2])(p); return s
def img(pid):
    h=k.OpenProcess(0x1000,False,pid)
    if not h: return "?"
    b=ctypes.create_unicode_buffer(1024); n=w.DWORD(1024); k.QueryFullProcessImageNameW(h,0,b,ctypes.byref(n)); k.CloseHandle(h); return os.path.basename(b.value)
def info(h):
    p=w.DWORD(); u.GetWindowThreadProcessId(h,ctypes.byref(p)); c=ctypes.create_unicode_buffer(256); u.GetClassNameW(h,c,256)
    t=ctypes.create_unicode_buffer(256); u.GetWindowTextW(h,t,256); cl=w.DWORD(); dwm.DwmGetWindowAttribute(h,14,ctypes.byref(cl),4)
    return dict(h=h,pid=p.value,img=img(p.value),cls=c.value,title=t.value,vis=bool(u.IsWindowVisible(h)),icon=bool(u.IsIconic(h)),zoom=bool(u.IsZoomed(h)),cloak=cl.value)
def wins(parent=None):
    out=[]
    def cb(h,_): out.append(h); return True
    f=CB(cb); (u.EnumChildWindows(parent,f,0) if parent else u.EnumWindows(f,0)); return out
def dump(label):
    print(f"--- {label}",flush=True); fr=[]
    for h in wins():
        i=info(h)
        if i["cls"] in("ApplicationFrameWindow","Windows.UI.Core.CoreWindow"):
            print("  TOP",i,"AUMID",aumid(h))
            if i["cls"]=="ApplicationFrameWindow":
                fr.append(i)
                for c in wins(h): print("     child",{a:b for a,b in info(c).items() if a in("h","pid","img","cls","title","vis")})
    out=subprocess.run(["tasklist","/FO","CSV","/NH"],capture_output=True,text=True).stdout
    print("  PROCS",[l.split(",")[:2] for l in out.splitlines() if any(s in l.lower() for s in("calc","systemsettings","applicationframe","winstore","securityhealth"))],flush=True)
    return fr
def ps(c): print(subprocess.run(["powershell","-NoProfile","-Command",c],capture_output=True,text=True).stdout,flush=True)
ps("[Environment]::OSVersion.Version; Get-AppxPackage | Select -Expand PackageFamilyName; Get-StartApps | ? AppID -match '!' | ft -a | Out-String -Width 200")
dump("start")
os.startfile("ms-settings:"); time.sleep(8); dump("settings open")
os.startfile("windowsdefender:"); time.sleep(8); fr=dump("security open")
for i in fr: u.ShowWindow(i["h"],6)
time.sleep(3); dump("all minimized")
for i in fr: u.ShowWindow(i["h"],9)
time.sleep(3); fr=dump("all restored")
s=[i for i in fr if i["title"]=="Settings" and not i["cloak"]]
if s:
    r=subprocess.run(["taskkill","/IM","SystemSettings.exe"],capture_output=True,text=True); print("taskkill",r.returncode,r.stdout,r.stderr)
    time.sleep(3); dump("after taskkill /IM SystemSettings.exe")
    u.PostMessageW(s[0]["h"],0x10,0,0); t0=time.time()
    for d in(0.3,1,3,10,20):
        time.sleep(max(0,t0+d-time.time())); dump(f"WM_CLOSE +{d}s")
    os.startfile("ms-settings:"); time.sleep(6); dump("settings reopened")
