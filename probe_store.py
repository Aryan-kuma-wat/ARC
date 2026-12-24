"""Temporary CI probe, removed in the next commit."""
import ctypes, os, sys, time
from windows_resolver import WindowsApiResolver
r=WindowsApiResolver(allow_minimize=True,allow_restore=True); u=ctypes.windll.user32
def look(label):
    print("---",label,flush=True)
    for w in r.enumerate_windows():
        if w.class_name in("ApplicationFrameWindow","Windows.UI.Core.CoreWindow") or (w.process_name or "").lower()=="systemsettings.exe":
            x=""
            if w.class_name=="ApplicationFrameWindow":
                x=f"in={r._core_window_pids(w.hwnd,w.pid)} out={[(p,r._process_image_name(p),r._process_app_id(p)) for p in r._core_window_pids(None,w.pid)]} id={r._frame_app_id(w.hwnd)!r}"
                s=ctypes.c_void_p(); import windows_resolver as m
                x+=f" hr={r._shell32.SHGetPropertyStoreForWindow(w.hwnd,ctypes.byref(m._IID_IPROPERTYSTORE),ctypes.byref(s)):#x}"
            print(" ",w.hwnd,w.pid,w.process_name,repr(w.title),w.class_name,w.is_visible,"cloak",r._is_cloaked(w.hwnd),x,flush=True)
look("start"); os.startfile("ms-settings:"); t=time.time()
for i in range(16): look(f"opening +{time.time()-t:.1f}"); time.sleep(.5)
h=u.FindWindowW("ApplicationFrameWindow","Settings"); print("min",r.minimize_window(h)); t=time.time()
for i in range(8): look(f"minimized +{time.time()-t:.1f}"); time.sleep(.5)
