"""
Application Closer for ARC Desktop Chatbot
Handles graceful closing of Windows applications with window-focus safety
"""

import os
import re
import subprocess
import time
from typing import Dict, List, Optional, Tuple

from close_authorization import dispatch_close_operation, verify_close_authorization
from window_resolver import STORE_FRAME_HOST, IWindowResolver, is_store_frame


class AppCloser:
    """Close Windows applications gracefully with focus-safety"""

    DEFAULT_PROCESS_NAME_MAP: Dict[str, str] = {
        # Browsers
        'chrome': 'chrome.exe',
        'google chrome': 'chrome.exe',
        'edge': 'msedge.exe',
        'microsoft edge': 'msedge.exe',
        'ms edge': 'msedge.exe',
        'firefox': 'firefox.exe',
        'mozilla firefox': 'firefox.exe',
        'brave': 'brave.exe',
        'brave browser': 'brave.exe',
        'opera': 'opera.exe',
        'arc': 'Arc.exe',

        # Microsoft Office
        'word': 'WINWORD.EXE',
        'ms word': 'WINWORD.EXE',
        'microsoft word': 'WINWORD.EXE',
        'excel': 'EXCEL.EXE',
        'powerpoint': 'POWERPNT.EXE',
        'outlook': 'OUTLOOK.EXE',
        'onenote': 'ONENOTE.EXE',

        # Common apps
        'notepad': 'notepad.exe',
        'notepad++': 'notepad++.exe',
        'calculator': 'CalculatorApp.exe',
        'calc': 'CalculatorApp.exe',
        'paint': 'mspaint.exe',
        'mspaint': 'mspaint.exe',
        'task manager': 'Taskmgr.exe',
        'taskmgr': 'Taskmgr.exe',
        'file explorer': 'explorer.exe',
        'explorer': 'explorer.exe',
        'settings': 'SystemSettings.exe',
        'windows settings': 'SystemSettings.exe',
        'registry editor': 'regedit.exe',
        'regedit': 'regedit.exe',
        'command prompt': 'cmd.exe',
        'cmd': 'cmd.exe',
        'powershell': 'powershell.exe',
        'control panel': 'control.exe',
        'control': 'control.exe',
        'snipping tool': 'SnippingTool.exe',
        'wordpad': 'write.exe',
        'code': 'Code.exe',
        'vscode': 'Code.exe',
        'vs code': 'Code.exe',
        'visual studio code': 'Code.exe',
        'spotify': 'Spotify.exe',
        'discord': 'Discord.exe',
        'teams': 'Teams.exe',
        'slack': 'slack.exe',
        'zoom': 'Zoom.exe',
        'vlc': 'vlc.exe',
        'obs': 'obs64.exe',
        'obs studio': 'obs64.exe',
        'tableau': 'tableau.exe',
        'minitab': 'Mtb.exe',
        'tabnine': 'TabNine.exe',
        'tabby': 'Tabby.exe',
        'crontab': 'crontab.exe',
    }

    # Store apps in the map above. Windows may keep their process after the window has closed, so a running
    # process does not mean that there is something to close.
    STORE_APP_PROCESSES = frozenset({'calculatorapp.exe', 'systemsettings.exe'})

    def __init__(self, window_resolver: Optional[IWindowResolver] = None):
        # Finds and closes Store app windows; it must itself be allowed to close.
        self.window_resolver = window_resolver
        # What the last close_app() asked a Store app to close: {"process", "windows": {hwnd: was on screen}}
        self.last_store_app_close: Optional[Dict[str, object]] = None
        # Common app name to process name mappings
        self.process_name_map = dict(self.DEFAULT_PROCESS_NAME_MAP)
        
        # Controller process exclusions - NEVER close these
        self.controller_processes = [
            'python.exe',
            'pythonw.exe',
            'cmd.exe',
            'powershell.exe',
            'WindowsTerminal.exe',
            'conhost.exe'
        ]
    
    def _check_close_authorization(self, app_name: str, *, stage: str = "verify") -> Optional[str]:
        """Enforce development freeze and ExecutionEngine close authorization on every close path."""
        if os.environ.get("ANTIGRAVITY_AGENT") is not None:
            return "Close actions are disabled in development mode."
        auth_ok, auth_msg = verify_close_authorization(
            action_name="AppClose",
            target=app_name,
            stage=stage,
        )
        if not auth_ok:
            return auth_msg
        return None

    def close_app(self, app_name: str) -> Tuple[bool, str]:
        """
        Close an application with window-focus safety
        
        This is the primary close method that uses Windows API for safe targeting.
        Falls back to taskkill if Windows API is unavailable.
        
        SAFETY PROTOCOL:
        0. Verify development freeze is inactive and active ExecutionEngine close authorization grant exists
        1. Find target application window by process name
        2. Verify target is NOT the ARC controller process
        3. Focus the target window
        4. Verify focus succeeded
        5. Send close signal only if all checks pass
        
        Args:
            app_name: Name of the application (e.g., "chrome", "word")
            
        Returns:
            Tuple of (success, message)
        """
        self.last_store_app_close = None
        auth_err = self._check_close_authorization(app_name, stage="closer")
        if auth_err is not None:
            return False, auth_err

        store_answer = self._close_store_app(app_name)
        if store_answer is not None:
            return store_answer

        # Try window-safe close first
        try:
            import win32gui
            import win32process
            import pyautogui
            
            return self._close_app_window_safe(app_name)
        except ImportError:
            # Fall back to taskkill if pywin32 not available
            return self._close_app_taskkill(app_name)
    
    def _close_store_app(self, app_name: str) -> Optional[Tuple[bool, str]]:
        """
        Close every window of a Store app, or return None if the app shows no Store app window.

        Windows shows these apps in windows owned by the shared ApplicationFrameHost.exe, so the app's process owns
        no window, and taskkill on it reports success and closes nothing. Each window that belongs to exactly this
        app gets one WM_CLOSE, the same as its X button. No process is ended, no key is sent, and a frame whose app
        cannot be identified is left alone. The check just before each request and the request are not atomic.
        """
        process_name = self._resolve_process_name(app_name)
        if self.window_resolver is None or not process_name or process_name.lower() == STORE_FRAME_HOST:
            return None
        windows = self.window_resolver.enumerate_windows()

        def belongs(window) -> bool:
            name = self.window_resolver.get_process_name(window) if is_store_frame(window) else None
            return name is not None and name.lower() == process_name.lower()

        targets = [w for w in windows if belongs(w)]
        if not targets:
            own_window = any(w.is_visible and (self.window_resolver.get_process_name(w) or "").lower()
                             == process_name.lower() for w in windows)
            if process_name.lower() in self.STORE_APP_PROCESSES and not own_window \
                    and self.is_process_running(process_name):
                return False, f"{app_name.title()} has no open window that ARC can find. Nothing was closed."
            return None

        asked: Dict[int, bool] = {}

        def request_close() -> None:
            for target in targets:
                live = self.window_resolver.get_window_by_hwnd(target.hwnd)
                if live is None or live.pid != target.pid or not belongs(live):
                    continue
                if self.window_resolver.close_window(target.hwnd):
                    asked[target.hwnd] = target.is_visible

        dispatched, message, _ = dispatch_close_operation(
            action_name="AppClose",
            target=app_name,
            dispatch_fn=request_close,
            verify_fn=verify_close_authorization,
        )
        if not dispatched:
            return False, message
        if not asked:
            return False, f"Windows did not accept the request to close {app_name}."
        self.last_store_app_close = {"process": process_name, "windows": asked}
        return True, f"Asked {app_name} to close."

    def _close_app_window_safe(self, app_name: str) -> Tuple[bool, str]:
        """
        Close application using window-safe focus targeting with Windows API
        
        Args:
            app_name: Name of the application
            
        Returns:
            Tuple of (success, message)
        """
        auth_err = self._check_close_authorization(app_name, stage="safe")
        if auth_err is not None:
            return False, auth_err

        import win32gui
        import win32process
        import pyautogui
        
        # Resolve app name to process name
        process_name = self._resolve_process_name(app_name)
        if not process_name:
            return False, f"Unknown or unsupported application '{app_name}'."

        # Check if process is running
        if not self.is_process_running(process_name):
            return False, f"{app_name.title()} is not running."
        
        # SAFETY: Never close controller processes
        for controller_proc in self.controller_processes:
            if process_name.lower() == controller_proc.lower():
                return False, f"Safety abort: Cannot close system process ({process_name})."
        
        # Get controller (ARC) process ID to exclude it
        controller_pid = os.getpid()
        
        # Find all windows for the target process
        target_windows = []
        
        def enum_callback(hwnd, _):
            """Callback to enumerate windows and find target"""
            if win32gui.IsWindowVisible(hwnd):
                try:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    
                    # Get process name for this window
                    result = subprocess.run(
                        ['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'],
                        capture_output=True,
                        text=True,
                        timeout=1
                    )
                    
                    if process_name.lower() in result.stdout.lower():
                        # This is a window of the target process
                        # CRITICAL SAFETY: Exclude controller process
                        if pid != controller_pid:
                            window_title = win32gui.GetWindowText(hwnd)
                            target_windows.append((hwnd, pid, window_title))
                except:
                    pass
            return True
        
        # Enumerate all windows
        try:
            win32gui.EnumWindows(enum_callback, None)
        except Exception as e:
            return False, f"Error finding {app_name} window: {str(e)}"
        
        if not target_windows:
            # Process is running but no visible windows found
            # This can happen with background apps or system apps
            # Fall back to taskkill method
            return self._close_app_taskkill(app_name)
        
        # Get the first visible window (usually the main window)
        target_hwnd, target_pid, window_title = target_windows[0]
        
        # SAFETY CHECK: Verify target is not controller
        if target_pid == controller_pid:
            return False, "Safety abort: Cannot close ARC controller process."
        
        # Activate the target window to bring it to foreground
        try:
            win32gui.SetForegroundWindow(target_hwnd)
            time.sleep(0.4)  # Give time for window activation
        except Exception as e:
            # Some windows can't be brought to foreground programmatically
            # Fall back to taskkill
            return self._close_app_taskkill(app_name)
        
        # Verify focus succeeded
        try:
            focused_hwnd = win32gui.GetForegroundWindow()
            if focused_hwnd != target_hwnd:
                # Focus verification failed - try taskkill instead
                return self._close_app_taskkill(app_name)
        except:
            # Can't verify focus - use taskkill for safety
            return self._close_app_taskkill(app_name)
        
        # SAFE TO CLOSE: Target window is in foreground and verified
        try:
            # Synchronize final authorization check + dispatch under _DISPATCH_LOCK
            dispatched, dispatch_msg, _ = dispatch_close_operation(
                action_name="AppClose",
                target=app_name,
                dispatch_fn=lambda: pyautogui.hotkey('alt', 'f4'),
                verify_fn=verify_close_authorization,
            )
            if not dispatched:
                return False, dispatch_msg

            time.sleep(0.5)
            
            # Check if process closed
            if not self.is_process_running(process_name):
                return True, f"Closed {app_name}."
            else:
                # Still running - may have save dialog or multiple windows
                return True, f"Close request sent to {app_name}. (May require saving changes)"
                
        except Exception as e:
            return False, f"Error sending close signal: {str(e)}"
    
    def _close_app_taskkill(self, app_name: str) -> Tuple[bool, str]:
        """
        Close application using taskkill (fallback method)
        
        This is safer than Alt+F4 for background apps since it targets
        the process directly instead of relying on window focus.
        
        Args:
            app_name: Name of the application
            
        Returns:
            Tuple of (success, message)
        """
        auth_err = self._check_close_authorization(app_name, stage="verify")
        if auth_err is not None:
            return False, auth_err

        # Resolve app name to process name
        process_name = self._resolve_process_name(app_name)
        if not process_name:
            return False, f"Unknown or unsupported application '{app_name}'."

        # Check if process is running
        if not self.is_process_running(process_name):
            return False, f"{app_name.title()} is not running."
        
        # SAFETY: Never close controller processes
        controller_pid = os.getpid()
        for controller_proc in self.controller_processes:
            if process_name.lower() == controller_proc.lower():
                return False, f"Safety abort: Cannot close system process ({process_name})."
        
        # Try to close gracefully using taskkill
        try:
            # Use taskkill with /IM flag to close by image name inside synchronized dispatch
            # We use the graceful close option first (without /F)
            dispatched, dispatch_msg, result = dispatch_close_operation(
                action_name="AppClose",
                target=app_name,
                dispatch_fn=lambda: subprocess.run(
                    ['taskkill', '/IM', process_name],
                    capture_output=True,
                    text=True,
                    timeout=5
                ),
                verify_fn=verify_close_authorization,
            )
            if not dispatched:
                return False, dispatch_msg
            
            # Wait a moment for the process to close
            time.sleep(0.5)
            
            # Verify the process closed
            if not self.is_process_running(process_name):
                return True, f"Closed {app_name}."
            else:
                # If still running, it might have unsaved changes
                return True, f"Close request sent to {app_name}. (May require saving changes)"
                
        except subprocess.TimeoutExpired:
            return False, f"Timeout while closing {app_name}."
        except Exception as e:
            return False, f"Error closing {app_name}: {str(e)}"
    
    def is_process_running(self, process_name: str) -> bool:
        """
        Check if a process is currently running
        
        Args:
            process_name: Name of the process (e.g., "chrome.exe")
            
        Returns:
            True if process is running, False otherwise
        """
        try:
            # Use tasklist to check if process exists
            result = subprocess.run(
                ['tasklist', '/FI', f'IMAGENAME eq {process_name}'],
                capture_output=True,
                text=True,
                timeout=3
            )
            
            # If process is running, its name will appear in the output
            return process_name.lower() in result.stdout.lower()
            
        except Exception:
            return False
    
    def _resolve_process_name(self, app_name: str) -> Optional[str]:
        """
        Resolve app name to process name via allowlisted process_name_map.
        Rejects standalone 'tab'/'tabs' phrases and arbitrary unmapped strings.
        """
        if not app_name or not isinstance(app_name, str):
            return None

        app_name_lower = re.sub(r"\s+", " ", app_name.strip()).lower()
        if not app_name_lower:
            return None
        if re.search(r"\btabs?\b", app_name_lower):
            return None

        # Check explicit allowlist mapping
        if app_name_lower in self.process_name_map:
            return self.process_name_map[app_name_lower]

        # Allow explicit .exe names only if they match a known process in process_name_map
        if app_name_lower.endswith('.exe') and ' ' not in app_name_lower:
            for known_proc in self.process_name_map.values():
                if known_proc.lower() == app_name_lower:
                    return known_proc

        # Do NOT blindly append .exe or accept arbitrary unmapped strings
        return None
    
    def resolve_app_name_to_process(self, app_name: str) -> Optional[str]:
        """
        Public method to resolve app name to process name
        Used by ArcEngine for context tracking
        
        Args:
            app_name: User-friendly app name
            
        Returns:
            Process name or None
        """
        return self._resolve_process_name(app_name)
