"""
Application Resolver for ARC Desktop Chatbot
Dynamically locates installed applications on Windows
"""

import os
import glob
from pathlib import Path
from typing import Optional, Dict


class AppResolver:
    """Resolve application names to executable paths"""
    
    def __init__(self):
        self.app_cache: Dict[str, str] = {}
        self._build_cache()
    
    def _build_cache(self):
        """Build cache of common applications"""
        # This will be populated on-demand to avoid startup delay
        pass
    
    def resolve(self, app_name: str) -> Optional[str]:
        """
        Resolve an application name to its executable path
        
        Args:
            app_name: Name of the application (e.g., "notepad", "chrome")
            
        Returns:
            Full path to executable, or None if not found
        """
        app_name_lower = app_name.lower().strip()
        
        # Check cache first
        if app_name_lower in self.app_cache:
            return self.app_cache[app_name_lower]
        
        # Try multiple resolution strategies
        strategies = [
            self._resolve_builtin,
            self._resolve_start_menu,
            self._resolve_program_files,
            self._resolve_path_env,
        ]
        
        for strategy in strategies:
            result = strategy(app_name_lower)
            if result:
                self.app_cache[app_name_lower] = result
                return result
        
        return None
    
    def _resolve_builtin(self, app_name: str) -> Optional[str]:
        """Resolve built-in Windows applications"""
        builtins = {
            "notepad": "notepad.exe",
            "calculator": "calc.exe",
            "calc": "calc.exe",
            "paint": "mspaint.exe",
            "mspaint": "mspaint.exe",
            "cmd": "cmd.exe",
            "command prompt": "cmd.exe",
            "powershell": "powershell.exe",
            "explorer": "explorer.exe",
            "wordpad": "write.exe",
            "snipping tool": "SnippingTool.exe",
            "task manager": "taskmgr.exe",
            "taskmgr": "taskmgr.exe",
            "control panel": "control.exe",
            "control": "control.exe",
        }
        
        if app_name in builtins:
            return builtins[app_name]
        
        return None
    
    def _resolve_start_menu(self, app_name: str) -> Optional[str]:
        """Search Start Menu shortcuts"""
        start_menu_paths = [
            os.path.join(os.environ.get("APPDATA", ""), "Microsoft\\Windows\\Start Menu\\Programs"),
            os.path.join(os.environ.get("PROGRAMDATA", ""), "Microsoft\\Windows\\Start Menu\\Programs"),
        ]
        
        for start_path in start_menu_paths:
            if not os.path.exists(start_path):
                continue
            
            # Search for .lnk files matching the app name
            for root, dirs, files in os.walk(start_path):
                for file in files:
                    if file.lower().endswith(".lnk"):
                        file_name_no_ext = file[:-4].lower()
                        if app_name in file_name_no_ext or file_name_no_ext in app_name:
                            # Return the shortcut path - Windows will handle it
                            return os.path.join(root, file)
        
        return None
    
    def _resolve_program_files(self, app_name: str) -> Optional[str]:
        """Search Program Files directories"""
        program_paths = [
            os.environ.get("PROGRAMFILES", "C:\\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)"),
        ]
        
        # Common executable names based on app name
        possible_exes = [
            f"{app_name}.exe",
            f"{app_name.replace(' ', '')}.exe",
        ]
        
        for program_path in program_paths:
            if not os.path.exists(program_path):
                continue
            
            # Search for matching directories
            for item in os.listdir(program_path):
                item_lower = item.lower()
                if app_name in item_lower or item_lower in app_name:
                    app_dir = os.path.join(program_path, item)
                    if os.path.isdir(app_dir):
                        # Look for executable in this directory
                        exe_path = self._find_exe_in_dir(app_dir, possible_exes)
                        if exe_path:
                            return exe_path
        
        return None
    
    def _find_exe_in_dir(self, directory: str, possible_names: list) -> Optional[str]:
        """Search for executable in a directory"""
        # First check root of directory
        for exe_name in possible_names:
            exe_path = os.path.join(directory, exe_name)
            if os.path.isfile(exe_path):
                return exe_path
        
        # Then check subdirectories (limit depth to avoid slowness)
        for root, dirs, files in os.walk(directory):
            # Limit depth
            depth = root[len(directory):].count(os.sep)
            if depth > 2:
                continue
            
            for file in files:
                if file.lower().endswith(".exe"):
                    for name in possible_names:
                        if file.lower() == name.lower():
                            return os.path.join(root, file)
        
        return None
    
    def _resolve_path_env(self, app_name: str) -> Optional[str]:
        """Check if app is in system PATH"""
        possible_exes = [
            f"{app_name}.exe",
            f"{app_name}",
        ]
        
        path_env = os.environ.get("PATH", "")
        for path_dir in path_env.split(os.pathsep):
            if not os.path.exists(path_dir):
                continue
            
            for exe_name in possible_exes:
                exe_path = os.path.join(path_dir, exe_name)
                if os.path.isfile(exe_path):
                    return exe_path
        
        return None
