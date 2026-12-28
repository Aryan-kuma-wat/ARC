"""
Application Closer for ARC Desktop Chatbot
Asks every window of a Windows application to close
"""

import os
import re
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

from close_authorization import dispatch_close_operation, verify_close_authorization
from executor import windows_program
from window_resolver import EXPLORER, IWindowResolver, is_store_frame, shows_app


# How a close ends that asked nothing of any window. activity_report then says "not done", not "tried".
NOTHING_TO_CLOSE = " isn't open: it has no open window that ARC can find. Nothing was closed."


class AppCloser:
    """Ask Windows applications to close. Never ends a process by force."""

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
        'teams': 'ms-teams.exe',
        'microsoft teams': 'ms-teams.exe',
        'whatsapp': 'WhatsApp.Root.exe',
        'photos': 'Photos.exe',
        'camera': 'WindowsCamera.exe',
        'microsoft store': 'WinStore.App.exe',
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

    def __init__(self, window_resolver: Optional[IWindowResolver] = None):
        # Finds and closes the windows; it must itself be allowed to close.
        self.window_resolver = window_resolver
        # What the last close_app() asked to close: {"process", "windows": [hwnd], "store": bool}
        self.last_app_close: Optional[Dict[str, object]] = None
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
        Ask every window of an app to close, as the approval prompt says. Returns (success, message).

        Needs an active close authorization from ExecutionEngine. No process is ended and no key is sent, so an app
        can still ask about unsaved work. Without a window resolver, taskkill asks instead (no /F).
        """
        self.last_app_close = None
        auth_err = self._check_close_authorization(app_name, stage="closer")
        if auth_err is not None:
            return False, auth_err
        process_name = self._resolve_process_name(app_name)
        if not process_name:
            return False, f"Unknown or unsupported application '{app_name}'."
        if self._runs_arc(process_name):
            return False, f"Safety abort: Cannot close system process ({process_name})."
        if self.window_resolver is None:
            return self._close_app_taskkill(app_name)
        return self._close_windows(app_name, process_name)

    def _runs_arc(self, process_name: str) -> bool:
        """True for programs that ARC may be running in: a terminal, Python, or the installed ARC itself."""
        own = [*self.controller_processes, os.path.basename(sys.executable or "")]
        if getattr(sys, "frozen", False):  # ARC-Window.exe must not close a terminal that runs ARC.exe
            own.append("ARC.exe")
        return process_name.lower() in (name.lower() for name in own)

    def _close_windows(self, app_name: str, process_name: str) -> Tuple[bool, str]:
        """
        Send one WM_CLOSE, the usual request to close, to each window that belongs to exactly this app
        (window_resolver.shows_app). The resolver refuses windows that the app itself keeps hidden. The check just
        before each request and the request are not atomic.
        """
        def belongs(window) -> bool:
            return window.pid != os.getpid() and shows_app(
                window, self.window_resolver.get_process_name(window), process_name)

        targets = [w for w in self.window_resolver.enumerate_windows() if belongs(w)]
        if not any(w.is_visible for w in targets):
            return False, f"{app_name.title()}{NOTHING_TO_CLOSE}"

        asked: List[int] = []
        store = any(is_store_frame(w) for w in targets)

        def request_close() -> None:
            for target in targets:
                live = self.window_resolver.get_window_by_hwnd(target.hwnd)
                if live is None or (live.pid, live.class_name) != (target.pid, target.class_name) or not belongs(live):
                    continue
                if self.window_resolver.close_window(target.hwnd):
                    asked.append(target.hwnd)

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
        self.last_app_close = {"process": process_name, "windows": asked, "store": store}
        return True, f"Asked {app_name} to close."

    def _close_app_taskkill(self, app_name: str) -> Tuple[bool, str]:
        """
        Ask an app to close with taskkill, for an engine that has no window resolver.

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

        # SAFETY: Never close controller processes, or File Explorer's process: it is also the taskbar and the desktop.
        if self._runs_arc(process_name) or process_name.lower() == EXPLORER:
            return False, f"Safety abort: Cannot close system process ({process_name})."

        # Check if process is running
        if not self.is_process_running(process_name):
            return False, f"{app_name.title()} is not running."

        # Try to close gracefully using taskkill
        try:
            # Use taskkill with /IM flag to close by image name inside synchronized dispatch
            # We use the graceful close option first (without /F)
            dispatched, dispatch_msg, result = dispatch_close_operation(
                action_name="AppClose",
                target=app_name,
                dispatch_fn=lambda: subprocess.run(
                    [windows_program('taskkill.exe'), '/IM', process_name],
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
                [windows_program('tasklist.exe'), '/FI', f'IMAGENAME eq {process_name}'],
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
