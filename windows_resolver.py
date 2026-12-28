"""
ARC Windows Desktop Window Resolver Layer — Milestone M5D.5
Concrete Windows OS integration for READ-ONLY window observation.

READ-ONLY SECURITY BOUNDARY — ABSOLUTE:
- The resolver is strictly permitted to OBSERVE desktop state.
- Desktop manipulation, focus setting, minimization, maximization, restoration,
  keyboard injection, mouse injection, shell execution, and process execution are PROHIBITED.
- Any mutation method from IWindowResolver fails closed (returns False).
- Silent emulation of successful actions is strictly prohibited.
"""

from __future__ import annotations
import os
import sys
import ctypes
from typing import Any, Callable, List, Optional, Set, Tuple
from ctypes import wintypes

from close_authorization import is_close_dispatch_frozen
from executor import windows_folder
from models import (
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import (
    STORE_CORE_CLASS,
    STORE_FRAME_CLASS,
    STORE_FRAME_HOST,
    IWindowResolver,
    is_starting_store_app,
    is_store_frame,
    is_valid_hwnd,
)

_DWMWA_CLOAKED = 14
_GA_ROOTOWNER = 3
_SPI_GETWORKAREA = 0x30
_MONITOR_DEFAULTTONULL = 0
_VT_LPWSTR = 31


class _GUID(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", wintypes.DWORD)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3),
                ("pointer", ctypes.c_void_p), ("extra", ctypes.c_void_p)]


_IID_IPROPERTYSTORE = _GUID(0x886D8EEB, 0x8CF2, 0x4446, (ctypes.c_ubyte * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99))
_PKEY_APPUSERMODEL_ID = _PROPERTYKEY(
    _GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_ubyte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3)), 5)


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


class _ProcessEntry(ctypes.Structure):
    """PROCESSENTRY32W."""
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260)]


def running_processes(kernel32: Optional[Any] = None) -> Optional[List[Tuple[int, str]]]:
    """
    (process ID, program name in lower case) of every running program, or None if Windows does not give the whole
    list. It is read directly: tasklist can take more than ten seconds while a large app starts.
    """
    try:
        if kernel32 is None:  # a copy of its own, so that no argument types are changed for other callers
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            for name in ("Process32FirstW", "Process32NextW"):
                getattr(kernel32, name).argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
                getattr(kernel32, name).restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if snapshot in (None, 0, ctypes.c_void_p(-1).value):
            return None
        try:
            entry, found = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry)), []
            more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                found.append((entry.th32ProcessID, entry.szExeFile.lower()))
                more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            # Any other end than "no more files" means that programs are missing.
            return found if found and ctypes.get_last_error() == 18 else None
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:  # not Windows, or the call is not there: the caller has another way
        return None


class WindowsApiResolver(IWindowResolver):
    """
    Concrete Windows implementation of IWindowResolver for READ-ONLY window observation.

    Uses native Win32 User32 APIs via ctypes.
    All mutation methods fail closed without modifying OS state.
    """

    def __init__(
        self,
        user32: Optional[Any] = None,
        kernel32: Optional[Any] = None,
        allow_focus: bool = False,
        allow_minimize: bool = False,
        allow_restore: bool = False,
        allow_maximize: bool = False,
        allow_close: bool = False,
        allow_move: bool = False,
        allow_resize: bool = False,
    ):
        """
        Initialize WindowsApiResolver.

        Args:
            user32: Optional ctypes User32 library double for controlled deterministic testing.
                    Defaults to ctypes.windll.user32 on Windows.
            kernel32: Optional ctypes Kernel32 library double for controlled deterministic testing.
                    Defaults to ctypes.windll.kernel32 on Windows.
            allow_focus: Explicit opt-in flag to authorize native window focus mutation.
                         Defaults to False (fail-closed).
            allow_minimize: Explicit opt-in flag to authorize native window minimization.
                            Defaults to False (fail-closed).
            allow_restore: Explicit opt-in flag to authorize native window restoration.
                            Defaults to False (fail-closed).
            allow_maximize: Explicit opt-in flag to authorize native window maximization.
                            Defaults to False (fail-closed).
            allow_close: Explicit opt-in flag to authorize native window closure.
                         Defaults to False (fail-closed).
            allow_move: Explicit opt-in flag to authorize native window movement.
                        Defaults to False (fail-closed).
            allow_resize: Explicit opt-in flag to authorize native window resizing.
                          Defaults to False (fail-closed).
        """
        self._is_windows = (sys.platform == "win32")
        self._allow_focus = True if (isinstance(allow_focus, bool) and allow_focus) else False
        self._allow_minimize = True if (isinstance(allow_minimize, bool) and allow_minimize) else False
        self._allow_restore = True if (isinstance(allow_restore, bool) and allow_restore) else False
        self._allow_maximize = True if (isinstance(allow_maximize, bool) and allow_maximize) else False
        self._allow_close = True if (isinstance(allow_close, bool) and allow_close) else False
        self._allow_move = True if (isinstance(allow_move, bool) and allow_move) else False
        self._allow_resize = True if (isinstance(allow_resize, bool) and allow_resize) else False
        self.WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        if user32 is not None and kernel32 is None:
            raise ValueError(
                "WindowsApiResolver requires an explicit 'kernel32' double whenever 'user32' is injected."
            )

        if user32 is not None:
            self._user32 = user32
        elif self._is_windows:
            self._user32 = ctypes.windll.user32
            self._setup_native_signatures()
        else:
            self._user32 = None

        if kernel32 is not None:
            self._kernel32 = kernel32
        elif self._is_windows:
            self._kernel32 = ctypes.windll.kernel32
            self._setup_kernel32_signatures()
        else:
            self._kernel32 = None

        # Only used for Store app windows. Absent with test doubles, which override the methods that use them.
        native = self._is_windows and user32 is None
        # Unlike the others, Windows does not always take this DLL from its own folder, so the path is given.
        self._dwmapi = ctypes.WinDLL(os.path.join(windows_folder(), "System32", "dwmapi.dll")) if native else None
        self._shell32 = ctypes.windll.shell32 if native else None
        if native:
            self._setup_store_app_signatures()

    def _setup_kernel32_signatures(self) -> None:
        """Configure ctypes Kernel32 signatures for 64-bit HANDLE safety."""
        if not self._kernel32:
            return
        try:
            self._kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            self._kernel32.OpenProcess.restype = wintypes.HANDLE
        except (AttributeError, TypeError):
            pass
        try:
            self._kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            self._kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass
        try:
            self._kernel32.GetConsoleWindow.argtypes = []
            self._kernel32.GetConsoleWindow.restype = wintypes.HWND
        except (AttributeError, TypeError):
            pass
        try:
            self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self._kernel32.CloseHandle.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

    def is_own_window(self, window: Optional[WindowInfo]) -> bool:
        """
        Read-only. ARC's own window, the console it runs in, or the terminal that Windows names as the owner of that
        console. Never decided by a title. A terminal that does not name itself as the owner is not recognized.
        """
        hwnd = getattr(window, "hwnd", None)
        if not is_valid_hwnd(hwnd):
            return False
        try:
            if window.pid == os.getpid():
                return True
            console = self._kernel32.GetConsoleWindow()
            if not console:
                return False
            return hwnd in (int(console), int(self._user32.GetAncestor(console, _GA_ROOTOWNER) or 0))
        except Exception:
            return False

    def get_work_area(self, hwnd: Optional[int] = None) -> Optional[Tuple[int, int, int, int]]:
        """
        Read-only. A minimized window counts for the screen that it would come back to. Numbers are in the same units as
        GetWindowRect and SetWindowPos, also on a scaled screen.
        """
        try:
            info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
            if hwnd is None:
                found = self._user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(info.rcWork), 0)
            else:
                monitor = self._user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONULL)
                found = monitor and self._user32.GetMonitorInfoW(monitor, ctypes.byref(info))
            area = info.rcWork
            width, height = area.right - area.left, area.bottom - area.top
            return (area.left, area.top, width, height) if found and width > 0 and height > 0 else None
        except Exception:
            return None

    def _setup_store_app_signatures(self) -> None:
        """Configure the calls that identify the app inside a Store app window."""
        self._user32.EnumChildWindows.argtypes = [wintypes.HWND, self.WNDENUMPROC, wintypes.LPARAM]
        self._user32.EnumChildWindows.restype = wintypes.BOOL
        self._dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        self._dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        self._shell32.SHGetPropertyStoreForWindow.argtypes = [
            wintypes.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        self._shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long
        self._kernel32.GetApplicationUserModelId.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
        self._kernel32.GetApplicationUserModelId.restype = wintypes.LONG

    # ---- Processes and Store app windows ----------------------------------------------------------------

    def _with_process(self, pid: int, read: Callable[[Any], Optional[str]]) -> Optional[str]:
        """``read(handle)`` on a query-only handle of the process, or None on any failure."""
        if pid <= 0 or not self._kernel32 or not hasattr(self._kernel32, "OpenProcess"):
            return None
        handle = None
        try:
            handle = self._kernel32.OpenProcess(0x1000, False, pid)
            return read(handle) if handle else None
        except Exception:
            return None
        finally:
            if handle and hasattr(self._kernel32, "CloseHandle"):
                try:
                    self._kernel32.CloseHandle(handle)
                except Exception:
                    pass

    def _process_image_name(self, pid: int) -> Optional[str]:
        """Executable basename of a process, or None."""
        def read(handle):
            if not hasattr(self._kernel32, "QueryFullProcessImageNameW"):
                return None
            size, buf = wintypes.DWORD(1024), ctypes.create_unicode_buffer(1024)
            if not bool(self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))):
                return None
            return os.path.basename((buf.value or "").strip()) or None
        return self._with_process(pid, read)

    def _process_app_id(self, pid: int) -> Optional[str]:
        """Application id of a packaged process, or None."""
        def read(handle):
            size, buf = wintypes.UINT(256), ctypes.create_unicode_buffer(256)
            if self._kernel32.GetApplicationUserModelId(handle, ctypes.byref(size), buf) != 0:
                return None
            return buf.value or None
        return self._with_process(pid, read)

    def _frame_app_id(self, hwnd: int) -> Optional[str]:
        """Application id that Windows stores on a Store app's frame window, or None."""
        if self._shell32 is None:
            return None
        store = ctypes.c_void_p()
        try:
            if self._shell32.SHGetPropertyStoreForWindow(
                hwnd, ctypes.byref(_IID_IPROPERTYSTORE), ctypes.byref(store)) != 0 or not store:
                return None
        except Exception:
            return None
        table = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        value = _PROPVARIANT()
        try:
            # IPropertyStore: 0-2 IUnknown (2 is Release), 3 GetCount, 4 GetAt, 5 GetValue.
            get_value = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(table[5])
            # A negative result is a failure. Windows returns a positive one here together with a valid value.
            if get_value(store, ctypes.byref(_PKEY_APPUSERMODEL_ID), ctypes.byref(value)) < 0:
                return None
            return ctypes.wstring_at(value.pointer) if value.vt == _VT_LPWSTR and value.pointer else None
        except Exception:
            return None
        finally:
            if value.vt:
                ctypes.windll.ole32.PropVariantClear(ctypes.byref(value))
            ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(table[2])(store)

    def _is_cloaked(self, hwnd: int) -> bool:
        """True when Windows keeps the window off the screen although IsWindowVisible says it is visible."""
        if self._dwmapi is None:
            return False
        value = wintypes.DWORD()
        try:
            hr = self._dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            return False
        return hr == 0 and value.value != 0

    def _core_window_pids(self, parent: Optional[int], host_pid: int) -> Set[int]:
        """Processes other than the frame host that own a CoreWindow inside ``parent`` (None: on the desktop)."""
        pids: Set[int] = set()

        def visit(hwnd, _lparam):
            try:
                name = ctypes.create_unicode_buffer(256)
                self._user32.GetClassNameW(hwnd, name, 256)
                if name.value == STORE_CORE_CLASS:
                    pid = wintypes.DWORD()
                    self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value and pid.value != host_pid:
                        pids.add(int(pid.value))
            except Exception:
                pass
            return True

        callback = self.WNDENUMPROC(visit)
        if parent is None:
            self._user32.EnumWindows(callback, 0)
        else:
            self._user32.EnumChildWindows(parent, callback, 0)
        return pids

    def get_store_app_id(self, window: Optional[WindowInfo]) -> Optional[str]:
        """
        Read-only. Only for a frame that the shared frame host owns and whose app is already identified, so that no
        other program can pass its own window off as a Store app.
        """
        if not is_store_frame(window) or is_starting_store_app(window):
            return None
        if (self._process_image_name(window.pid) or "").lower() != STORE_FRAME_HOST:
            return None
        return self._frame_app_id(window.hwnd)

    def _store_app_process_name(self, hwnd: int, host_pid: int) -> Optional[str]:
        """
        Executable of the app shown in a Store app's frame window, or None unless exactly one process fits.

        An open window contains the app's CoreWindow. While it is minimized, Windows moves the CoreWindow out of
        the frame; then the app is the process whose application id equals the one stored on the frame. The
        window title is never used: any program can show any title.
        """
        try:
            pids = self._core_window_pids(hwnd, host_pid)
            if not pids:
                app_id = self._frame_app_id(hwnd)
                if not app_id:
                    return None
                pids = {pid for pid in self._core_window_pids(None, host_pid)
                        if (self._process_app_id(pid) or "").lower() == app_id.lower()}
        except Exception:
            return None
        return self._process_image_name(pids.pop()) if len(pids) == 1 else None

    def _setup_native_signatures(self) -> None:
        """Configure ctypes argument and return types for 32/64-bit safety."""
        if not self._user32:
            return

        try:
            self._user32.EnumWindows.argtypes = [self.WNDENUMPROC, wintypes.LPARAM]
            self._user32.EnumWindows.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.IsWindow.argtypes = [wintypes.HWND]
            self._user32.IsWindow.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.IsWindowVisible.argtypes = [wintypes.HWND]
            self._user32.IsWindowVisible.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            self._user32.GetWindowTextLengthW.restype = ctypes.c_int
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            self._user32.GetWindowTextW.restype = ctypes.c_int
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            self._user32.GetClassNameW.restype = ctypes.c_int
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.GetForegroundWindow.argtypes = []
            self._user32.GetForegroundWindow.restype = wintypes.HWND
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            self._user32.GetAncestor.restype = wintypes.HWND
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.IsIconic.argtypes = [wintypes.HWND]
            self._user32.IsIconic.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.IsZoomed.argtypes = [wintypes.HWND]
            self._user32.IsZoomed.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.IsHungAppWindow.argtypes = [wintypes.HWND]
            self._user32.IsHungAppWindow.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            self._user32.SetForegroundWindow.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            self._user32.ShowWindow.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.CloseWindow.argtypes = [wintypes.HWND]
            self._user32.CloseWindow.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            self._user32.PostMessageW.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
            self._user32.SystemParametersInfoW.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            self._user32.MonitorFromWindow.restype = wintypes.HANDLE
            self._user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MonitorInfo)]
            self._user32.GetMonitorInfoW.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            self._user32.GetWindowRect.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

        try:
            self._user32.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            self._user32.SetWindowPos.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

    def _build_window_info(self, hwnd: int, fg_hwnd: Optional[int] = None) -> Optional[WindowInfo]:
        """
        Build an immutable WindowInfo snapshot for an active HWND.
        Returns None if window handle is invalid or was destroyed.
        """
        if not isinstance(hwnd, int) or hwnd <= 0:
            return None
        if not self._user32:
            return None

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return None
        except Exception:
            return None

        # PID query
        try:
            pid_val = wintypes.DWORD()
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            pid = int(pid_val.value)
            if pid < 0:
                pid = 0
        except Exception:
            pid = 0

        # Title query
        try:
            length = self._user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                self._user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
            else:
                title = ""
        except Exception:
            title = ""

        # Class Name query
        try:
            class_buf = ctypes.create_unicode_buffer(256)
            self._user32.GetClassNameW(hwnd, class_buf, 256)
            class_name = class_buf.value
        except Exception:
            class_name = ""

        # Visibility query
        try:
            is_visible = bool(self._user32.IsWindowVisible(hwnd))
        except Exception:
            is_visible = False
        # A minimized Store app leaves its CoreWindow behind as a second "visible" window that nobody can see.
        if is_visible and class_name in (STORE_FRAME_CLASS, STORE_CORE_CLASS) and self._is_cloaked(hwnd):
            is_visible = False

        # Display State query
        try:
            if not is_visible:
                display_state = WindowDisplayState.HIDDEN
            elif bool(self._user32.IsIconic(hwnd)):
                display_state = WindowDisplayState.MINIMIZED
            elif bool(self._user32.IsZoomed(hwnd)):
                display_state = WindowDisplayState.MAXIMIZED
            else:
                display_state = WindowDisplayState.NORMAL
        except Exception:
            display_state = WindowDisplayState.UNKNOWN

        # Foreground Status query
        if fg_hwnd is None:
            try:
                fg_raw = self._user32.GetForegroundWindow()
                fg_hwnd = int(fg_raw) if fg_raw else None
            except Exception:
                fg_hwnd = None

        is_fg = (hwnd == fg_hwnd)

        # Enforce WindowInfo model boundary invariants:
        # Invisible, MINIMIZED, or HIDDEN windows cannot be marked is_foreground=True
        if not is_visible or display_state in (WindowDisplayState.MINIMIZED, WindowDisplayState.HIDDEN):
            is_fg = False

        # HIDDEN windows cannot be marked is_visible=True
        if display_state == WindowDisplayState.HIDDEN:
            is_visible = False

        try:
            is_responsive = self.is_window_responsive(hwnd)
        except Exception:
            is_responsive = True

        # Position and Dimension query (Milestones M5D.12, M5D.14)
        x_val: Optional[int] = None
        y_val: Optional[int] = None
        width_val: Optional[int] = None
        height_val: Optional[int] = None
        try:
            if hasattr(self._user32, "GetWindowRect"):
                rect = wintypes.RECT()
                res = self._user32.GetWindowRect(hwnd, ctypes.byref(rect))
                if bool(res):
                    w = int(rect.right - rect.left)
                    h = int(rect.bottom - rect.top)
                    if 0 < w <= 50_000 and 0 < h <= 50_000:
                        width_val = w
                        height_val = h
                        x_val = int(rect.left)
                        y_val = int(rect.top)
        except Exception:
            pass

        # `pid` stays the process that owns the window. For a Store app that is the shared frame host, so the name is
        # the app's own process; a frame whose app cannot be identified keeps the host's name and matches no app.
        process_name = self._process_image_name(pid)
        if process_name and process_name.lower() == STORE_FRAME_HOST and class_name == STORE_FRAME_CLASS:
            process_name = self._store_app_process_name(hwnd, pid) or process_name

        try:
            return WindowInfo(
                hwnd=hwnd,
                pid=pid,
                title=title,
                class_name=class_name,
                is_visible=is_visible,
                is_responsive=is_responsive,
                display_state=display_state,
                is_foreground=is_fg,
                x=x_val,
                y=y_val,
                width=width_val,
                height=height_val,
                process_name=process_name,
            )
        except ValueError:
            # If any post-init invariant fails due to OS race, return None defensively
            return None

    def enumerate_windows(self) -> List[WindowInfo]:
        """
        Enumerate all current top-level desktop windows.
        Observation is strictly read-only and non-mutating.
        """
        if not self._user32:
            return []

        windows: List[WindowInfo] = []
        try:
            fg_raw = self._user32.GetForegroundWindow()
            fg_hwnd = int(fg_raw) if fg_raw else None
        except Exception:
            fg_hwnd = None

        def enum_callback(hwnd, lparam):
            try:
                if hwnd and self._user32.IsWindow(hwnd):
                    info = self._build_window_info(int(hwnd), fg_hwnd=fg_hwnd)
                    if info is not None:
                        windows.append(info)
            except Exception:
                pass
            return True

        try:
            cb = self.WNDENUMPROC(enum_callback)
            self._user32.EnumWindows(cb, 0)
        except Exception:
            pass

        return windows

    def find_windows_for_process(self, pid: int) -> List[WindowInfo]:
        """Return all top-level windows belonging to the given process ID."""
        if not isinstance(pid, int) or pid < 0:
            raise ValueError(f"pid must be a non-negative integer, got {pid!r}")
        return [w for w in self.enumerate_windows() if w.pid == pid]

    def find_windows_by_title(self, title_query: str, case_sensitive: bool = False) -> List[WindowInfo]:
        """Search for top-level windows whose title contains title_query."""
        if not isinstance(title_query, str):
            raise ValueError(f"title_query must be a string, got {type(title_query).__name__}")
        if not title_query.strip():
            raise ValueError("title_query must be a non-empty string")
        target = title_query if case_sensitive else title_query.lower()
        matches = []
        for w in self.enumerate_windows():
            title = w.title if case_sensitive else w.title.lower()
            if target in title:
                matches.append(w)
        return matches

    def get_window_by_hwnd(self, hwnd: int) -> Optional[WindowInfo]:
        """
        Retrieve an observational snapshot of a specific window by HWND.
        Observation is strictly read-only and non-mutating.
        """
        if not is_valid_hwnd(hwnd):
            return None
        if not self._user32:
            return None
        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return None
            fg_raw = self._user32.GetForegroundWindow()
            fg_hwnd = int(fg_raw) if fg_raw else None
            return self._build_window_info(hwnd, fg_hwnd=fg_hwnd)
        except Exception:
            return None

    def get_foreground_window(self) -> Optional[WindowInfo]:
        """Return an observational snapshot of the current active foreground window."""
        if not self._user32:
            return None
        try:
            fg_raw = self._user32.GetForegroundWindow()
            if not fg_raw or not bool(self._user32.IsWindow(fg_raw)):
                return None
            return self._build_window_info(int(fg_raw), fg_hwnd=int(fg_raw))
        except Exception:
            return None

    def is_window_responsive(self, hwnd: int, timeout_ms: int = 500) -> bool:
        """
        Check if the window's message queue is responsive (not hung / deadlocked).
        Non-destructive and non-blocking read-only query.
        """
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise ValueError(f"timeout_ms must be a positive integer strictly greater than zero, got {timeout_ms!r}")
        if not is_valid_hwnd(hwnd):
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsHungAppWindow(hwnd)):
                return False
        except Exception:
            pass

        return True

    # =========================================================================
    # Milestone M5D.6: Controlled Single Window Focus Action
    # =========================================================================

    def set_foreground_window(self, hwnd: int) -> bool:
        """
        Request the operating system bring window HWND to the foreground.

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.6, M5D.20):
        - Strictly disabled by default; requires explicit allow_focus=True.
        - Operates strictly on a validated, existing, visible, non-minimized window handle.
        - Strictly adheres to OS foreground restrictions without bypass mechanisms (no AttachThreadInput,
          no simulated mouse/key injection, no focus-stealing workarounds).
        - If SetForegroundWindow returns 0 / False, fails closed and returns False.
        """
        if not self._allow_focus:
            return False

        if not is_valid_hwnd(hwnd):
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsWindowVisible(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsIconic(hwnd)):
                return False
        except Exception:
            return False

        try:
            return bool(self._user32.SetForegroundWindow(hwnd))
        except Exception:
            return False

    # =========================================================================
    # Milestone M5D.7: Controlled Single Window Minimize Action
    # =========================================================================

    def minimize_window(self, hwnd: int) -> bool:
        """
        Request the operating system minimize window HWND.

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.7):
        - Mutation must be explicitly authorized via allow_minimize=True.
        - Operates strictly on a validated, existing, visible, non-minimized window handle.
        - Refuses invalid, stale, hidden, or already-minimized handles.
        - Uses native ShowWindow(hwnd, SW_MINIMIZE) (SW_MINIMIZE=6) or CloseWindow(hwnd).
        - If the API returns False or throws, fails closed and returns False.
        """
        if not self._allow_minimize:
            return False

        if not is_valid_hwnd(hwnd):
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsWindowVisible(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsIconic(hwnd)):
                return False
        except Exception:
            return False

        try:
            # SW_MINIMIZE = 6
            if hasattr(self._user32, "ShowWindow"):
                return bool(self._user32.ShowWindow(hwnd, 6))
            elif hasattr(self._user32, "CloseWindow"):
                return bool(self._user32.CloseWindow(hwnd))
            return False
        except Exception:
            return False

    def restore_window(self, hwnd: int) -> bool:
        """
        Request the operating system restore window HWND from minimized or maximized state.

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.8):
        - Mutation must be explicitly authorized via allow_restore=True.
        - Operates strictly on a validated, existing, visible, minimized or maximized window handle.
        - Refuses invalid, stale, hidden, or normal handles.
        - Uses native ShowWindow(hwnd, SW_RESTORE) (SW_RESTORE=9).
        - If the API returns False or throws, fails closed and returns False.
        """
        if not self._allow_restore:
            return False

        if not is_valid_hwnd(hwnd):
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsWindowVisible(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsIconic(hwnd)) and not bool(self._user32.IsZoomed(hwnd)):
                # Window is neither minimized nor maximized; there is nothing to restore
                return False
        except Exception:
            return False

        try:
            # SW_RESTORE = 9
            if hasattr(self._user32, "ShowWindow"):
                return bool(self._user32.ShowWindow(hwnd, 9))
            return False
        except Exception:
            return False

    def maximize_window(self, hwnd: int) -> bool:
        """
        Request the operating system maximize window HWND from normal or existing state.

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.9):
        - Mutation must be explicitly authorized via allow_maximize=True.
        - Operates strictly on a validated, existing, visible window handle.
        - Refuses invalid, stale, hidden, or already-maximized handles.
        - Uses native ShowWindow(hwnd, SW_MAXIMIZE) (SW_MAXIMIZE=3).
        - If the API returns False or throws, fails closed and returns False.
        """
        if not self._allow_maximize:
            return False

        if not is_valid_hwnd(hwnd):
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsWindowVisible(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsZoomed(hwnd)):
                # Window is already maximized; cannot maximize
                return False
        except Exception:
            return False

        try:
            # SW_MAXIMIZE = 3
            if hasattr(self._user32, "ShowWindow"):
                return bool(self._user32.ShowWindow(hwnd, 3))
            return False
        except Exception:
            return False

    def set_window_display_state(self, hwnd: int, display_state: WindowDisplayState) -> bool:
        """
        Request a display state transition for window HWND.

        SECURITY BOUNDARIES (Milestone M5D.7, M5D.8, M5D.9):
        - WindowDisplayState.MINIMIZED delegates to minimize_window(hwnd) (if allow_minimize=True).
        - WindowDisplayState.NORMAL delegates to restore_window(hwnd) (if allow_restore=True).
        - WindowDisplayState.MAXIMIZED delegates to maximize_window(hwnd) (if allow_maximize=True).
        - Other display state mutations (HIDDEN) remain strictly prohibited and fail closed.
        """
        if display_state == WindowDisplayState.MINIMIZED:
            return self.minimize_window(hwnd)
        elif display_state == WindowDisplayState.NORMAL:
            return self.restore_window(hwnd)
        elif display_state == WindowDisplayState.MAXIMIZED:
            return self.maximize_window(hwnd)
        return False

    def close_window(self, hwnd: int) -> bool:
        """
        Request closure of window HWND using standard Win32 WM_CLOSE message.

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.10):
        - Mutation must be explicitly authorized via allow_close=True.
        - Operates strictly on a validated, existing window handle.
        - Refuses invalid, negative, zero, or non-existent handles.
        - Dispatches standard WM_CLOSE (0x0010) via PostMessageW.
        - Does NOT force-terminate, kill processes, or interact with dialogs.
        - If API returns False or throws, fails closed and returns False.
        """
        if not self._allow_close:
            return False

        if is_close_dispatch_frozen():
            return False

        if not is_valid_hwnd(hwnd):
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsWindowVisible(hwnd)):
                return False
        except Exception:
            return False

        try:
            if is_close_dispatch_frozen():
                return False
            # WM_CLOSE = 0x0010
            # PostMessageW requests standard window closure asynchronously
            if hasattr(self._user32, "PostMessageW"):
                return bool(self._user32.PostMessageW(hwnd, 0x0010, 0, 0))
            return False
        except Exception:
            return False

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        """
        Request movement of window HWND to screen coordinates (x, y).

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.16):
        - Strictly disabled by default; requires explicit allow_move=True.
        - Refuses invalid, negative, zero, boolean, float, or non-existent handles.
        - Validates integer coordinates (|x| <= 100,000, |y| <= 100,000).
        - Refuses hidden, iconic (minimized), or zoomed (maximized) handles.
        - Dispatches native SetWindowPos with:
            SWP_NOSIZE (0x0001) - preserves current (width, height) dimensions
            SWP_NOZORDER (0x0004) - preserves current Z-order
            SWP_NOACTIVATE (0x0010) - prevents window activation / focus stealing
            SWP_NOOWNERZORDER (0x0200) - preserves owner window Z-order
        - Never reports success without validating native API return value.
        - Fails closed on any error or rejection.
        """
        if not self._allow_move:
            return False

        if not is_valid_hwnd(hwnd):
            return False
        if not isinstance(x, int) or isinstance(x, bool) or abs(x) > 100_000:
            return False
        if not isinstance(y, int) or isinstance(y, bool) or abs(y) > 100_000:
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsWindowVisible(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsIconic(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsZoomed(hwnd)):
                return False
        except Exception:
            return False

        try:
            # Win32 flags:
            # SWP_NOSIZE = 0x0001 (retain size)
            # SWP_NOZORDER = 0x0004 (retain Z-order)
            # SWP_NOACTIVATE = 0x0010 (do not activate)
            # SWP_NOOWNERZORDER = 0x0200 (retain owner Z-order)
            flags = 0x0001 | 0x0004 | 0x0010 | 0x0200
            if hasattr(self._user32, "SetWindowPos"):
                res = self._user32.SetWindowPos(
                    hwnd,
                    0,
                    x,
                    y,
                    0,
                    0,
                    flags,
                )
                return bool(res)
            return False
        except Exception:
            return False

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        """
        Request resizing of window HWND to screen dimensions (width, height).

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.14):
        - Strictly disabled by default; requires explicit allow_resize=True.
        - Refuses invalid, negative, zero, boolean, float, or non-existent handles.
        - Validates integer dimensions (0 < width <= 50,000, 0 < height <= 50,000).
        - Refuses hidden, iconic (minimized), or zoomed (maximized) handles.
        - Dispatches native SetWindowPos with:
            SWP_NOMOVE (0x0002) - preserves current (X, Y) coordinates
            SWP_NOZORDER (0x0004) - preserves current Z-order
            SWP_NOACTIVATE (0x0010) - prevents window activation / focus stealing
            SWP_NOOWNERZORDER (0x0200) - preserves owner window Z-order
        - Never reports success without validating native API return value.
        - Fails closed on any error or rejection.
        """
        if not self._allow_resize:
            return False

        if not is_valid_hwnd(hwnd):
            return False
        if not isinstance(width, int) or isinstance(width, bool) or width <= 0 or width > 50_000:
            return False
        if not isinstance(height, int) or isinstance(height, bool) or height <= 0 or height > 50_000:
            return False
        if not self._user32:
            return False

        try:
            if not bool(self._user32.IsWindow(hwnd)):
                return False
        except Exception:
            return False

        try:
            if not bool(self._user32.IsWindowVisible(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsIconic(hwnd)):
                return False
        except Exception:
            return False

        try:
            if bool(self._user32.IsZoomed(hwnd)):
                return False
        except Exception:
            return False

        try:
            # Win32 flags:
            # SWP_NOMOVE = 0x0002 (retain position)
            # SWP_NOZORDER = 0x0004 (retain Z-order)
            # SWP_NOACTIVATE = 0x0010 (do not activate)
            # SWP_NOOWNERZORDER = 0x0200 (retain owner Z-order)
            flags = 0x0002 | 0x0004 | 0x0010 | 0x0200
            if hasattr(self._user32, "SetWindowPos"):
                res = self._user32.SetWindowPos(
                    hwnd,
                    0,
                    0,
                    0,
                    width,
                    height,
                    flags,
                )
                return bool(res)
            return False
        except Exception:
            return False

    # =========================================================================
    # STRICT SECURITY BOUNDARY: Prohibited Mutation Methods (Fail-Closed)
    # =========================================================================
    # Force process termination (TerminateProcess/taskkill), process killing,
    # keyboard injection, mouse injection, shell execution, and dialog automation
    # remain strictly prohibited and fail closed.
