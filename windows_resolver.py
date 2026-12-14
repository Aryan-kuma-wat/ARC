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
from typing import List, Optional, Any
from ctypes import wintypes

from close_authorization import is_close_dispatch_frozen
from models import (
    WindowDisplayState,
    WindowInfo,
)
from window_resolver import IWindowResolver, is_valid_hwnd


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
            self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self._kernel32.CloseHandle.restype = wintypes.BOOL
        except (AttributeError, TypeError):
            pass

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

        process_name: Optional[str] = None
        if (
            pid > 0
            and self._kernel32
            and hasattr(self._kernel32, "OpenProcess")
            and hasattr(self._kernel32, "QueryFullProcessImageNameW")
        ):
            handle = None
            try:
                handle = self._kernel32.OpenProcess(0x1000, False, pid)
                if handle:
                    buf_len = wintypes.DWORD(1024)
                    img_buf = ctypes.create_unicode_buffer(1024)
                    if bool(self._kernel32.QueryFullProcessImageNameW(handle, 0, img_buf, ctypes.byref(buf_len))):
                        raw_img = (img_buf.value or "").strip()
                        if raw_img:
                            process_name = os.path.basename(raw_img) or None
            except Exception:
                process_name = None
            finally:
                if handle and hasattr(self._kernel32, "CloseHandle"):
                    try:
                        self._kernel32.CloseHandle(handle)
                    except Exception:
                        pass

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
        Request the operating system restore window HWND from minimized state.

        SECURITY & INTEGRITY BOUNDARIES (Milestone M5D.8):
        - Mutation must be explicitly authorized via allow_restore=True.
        - Operates strictly on a validated, existing, visible, minimized window handle.
        - Refuses invalid, stale, hidden, or non-minimized (normal) handles.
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
            if not bool(self._user32.IsIconic(hwnd)):
                # Window is not minimized; cannot restore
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
