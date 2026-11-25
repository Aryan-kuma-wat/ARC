"""
Application Resolver for ARC Desktop Chatbot
Dynamically locates installed applications on Windows
"""

import os
import glob
import subprocess
import time
from pathlib import Path
from typing import Optional, Dict, List


class AppResolver:
    """Resolve application names to executable paths"""
    
    # Sensitive administrative applications that must NEVER be matched via fuzzy/partial matching
    SENSITIVE_ADMIN_APPS = {
        "registry editor", "regedit",
        "command prompt", "cmd", "powershell", "windows powershell",
        "task manager", "taskmgr",
        "device manager", "disk management", "computer management",
        "services", "event viewer", "group policy editor", "gpedit",
        "local security policy", "secpol", "system configuration", "msconfig",
    }

    # Generic terms that are ambiguous and must never silently resolve to compound application names
    GENERIC_AMBIGUOUS_TERMS = {
        "editor", "text editor", "prompt", "terminal", "tool", "manager", "app", "application"
    }

    # Canonical alias normalization for deterministic, environment-independent resolution
    CANONICAL_APP_ALIASES: Dict[str, str] = {
        "vs code": "visual studio code",
        "vscode": "visual studio code",
        "code": "visual studio code",
        "visual studio code": "visual studio code",
        "ms edge": "edge",
        "microsoft edge": "edge",
        "edge": "edge",
        "ms word": "word",
        "microsoft word": "word",
        "word": "word",
    }

    def __init__(self):
        self.app_cache: Dict[str, str] = {}
        
        # App discovery index and caching
        self._app_index: Optional[Dict[str, str]] = None
        self._index_timestamp: float = 0
        self._index_ttl: int = 300  # 5 minutes cache
    
    def resolve(self, app_name: str) -> Optional[str]:
        """
        Resolve an application name to its executable path
        
        Priority order:
        1. Cache check
        2. App Execution Alias (where command)
        3. Browsers (known paths)
        4. UWP apps (known AppIDs)
        5. Built-in Windows commands
        6. App index (Start Menu + Install dirs) with fuzzy matching
        7. Legacy strategies (for edge cases)
        
        Args:
            app_name: Name of the application (e.g., "notepad", "chrome", "vscode")
            
        Returns:
            Full path to executable, .lnk file, or uwp: prefix, or None if not found
        """
        app_name_lower = app_name.lower().strip()
        app_name_lower = self.CANONICAL_APP_ALIASES.get(app_name_lower, app_name_lower)
        
        # PRIORITY 0: Check cache first (fastest)
        if app_name_lower in self.app_cache:
            return self.app_cache[app_name_lower]
        
        # PRIORITY 1: App Execution Alias (modern Windows apps)
        # Examples: code (VS Code), python, node, etc.
        alias_path = self._check_execution_alias(app_name_lower)
        if not alias_path and app_name_lower == "visual studio code":
            alias_path = self._check_execution_alias("code")
        if alias_path:
            self.app_cache[app_name_lower] = alias_path
            return alias_path
        
        # PRIORITY 2: Browsers (hardcoded paths for reliability)
        browser_map = {
            "chrome": "chrome",
            "google chrome": "chrome",
            "edge": "edge",
            "microsoft edge": "edge",
            "ms edge": "edge",
            "browser": "edge",  # Default to Edge on Windows
            "firefox": "firefox",
            "mozilla firefox": "firefox",
            "brave": "brave",
            "brave browser": "brave",
            "opera": "opera",
        }
        
        if app_name_lower in browser_map:
            browser_name = browser_map[app_name_lower]
            browser_path = self._find_browser(browser_name)
            if browser_path:
                self.app_cache[app_name_lower] = browser_path
                return browser_path
        
        # PRIORITY 3: UWP/Store apps (hardcoded AppIDs)
        uwp_result = self._find_uwp_app(app_name_lower)
        if uwp_result:
            self.app_cache[app_name_lower] = uwp_result
            return uwp_result
        
        # PRIORITY 4: Built-in Windows commands (notepad, calc, etc.)
        builtin = self._resolve_builtin(app_name_lower)
        if builtin:
            self.app_cache[app_name_lower] = builtin
            return builtin
        
        # Check if query is a generic ambiguous term
        if app_name_lower in self.GENERIC_AMBIGUOUS_TERMS:
            # Only exact builtin or alias is allowed; do not fall through to fuzzy or legacy substring matching
            builtin = self._resolve_builtin(app_name_lower)
            if builtin:
                self.app_cache[app_name_lower] = builtin
                return builtin
            return None

        # PRIORITY 5: App Index (Start Menu + Install directories) with fuzzy matching
        # This is where most user-installed apps are found
        app_index = self._get_app_index()
        
        # Try fuzzy matching
        matched_name = self._fuzzy_match(app_name_lower, list(app_index.keys()))
        if matched_name:
            result = app_index[matched_name]
            self.app_cache[app_name_lower] = result
            return result
        
        # PRIORITY 6: Legacy strategies (for edge cases)
        # These are the old Start Menu and Program Files scanners
        # Kept as fallback but should rarely be hit now
        legacy_strategies = [
            self._resolve_start_menu,
            self._resolve_program_files,
            self._resolve_path_env,
        ]
        
        for strategy in legacy_strategies:
            result = strategy(app_name_lower)
            if result:
                self.app_cache[app_name_lower] = result
                return result
        
        return None
    
    def _check_execution_alias(self, app_name: str) -> Optional[str]:
        """
        Check if app is accessible via Windows App Execution Alias
        Examples: python, code (VS Code), discord, spotify
        """
        try:
            result = subprocess.run(
                ["where", app_name],
                capture_output=True,
                text=True,
                timeout=2,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            if result.returncode == 0 and result.stdout.strip():
                # Return first path found
                paths = result.stdout.strip().split('\n')
                if paths:
                    path = paths[0].strip()
                    # Filter out Windows Store execution aliases (they don't work directly)
                    if 'WindowsApps' not in path:
                        return path
        except Exception:
            pass
        return None
    
    def _scan_start_menu(self) -> Dict[str, str]:
        """
        Scan Start Menu shortcuts and collect app references
        Returns: {app_name_lower: lnk_file_path}
        """
        apps = {}
        start_menu_paths = [
            os.path.join(os.environ.get("APPDATA", ""), "Microsoft\\Windows\\Start Menu\\Programs"),
            os.path.join(os.environ.get("PROGRAMDATA", ""), "Microsoft\\Windows\\Start Menu\\Programs"),
        ]
        
        for start_path in start_menu_paths:
            if not os.path.exists(start_path):
                continue
            
            try:
                # Recursively find all .lnk files
                for root, dirs, files in os.walk(start_path):
                    for file in files:
                        if file.lower().endswith('.lnk'):
                            lnk_path = os.path.join(root, file)
                            # Use just the filename without extension as app name
                            app_name = os.path.splitext(file)[0].lower()
                            # Store .lnk path (executor will launch it directly)
                            apps[app_name] = lnk_path
            except Exception:
                continue
        
        return apps
    
    def _scan_install_dirs(self) -> Dict[str, str]:
        """
        Scan common install directories for .exe files
        Returns: {exe_name_lower: exe_full_path}
        """
        apps = {}
        search_roots = [
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
        ]
        
        skip_dirs = {
            'windows', 'windowsapps', 'common files', 'internet explorer',
            'windows defender', 'windows mail', 'windows media player',
            'windows photo viewer', 'windows security', 'windowspowershell',
            'uninstall information', '$recycle.bin', 'system volume information'
        }
        
        for root_dir in search_roots:
            if not root_dir or not os.path.exists(root_dir):
                continue
            
            try:
                # Scan with depth limit
                for dirpath, dirnames, filenames in os.walk(root_dir):
                    # Calculate depth
                    depth = dirpath[len(root_dir):].count(os.sep)
                    if depth > 2:
                        dirnames.clear()  # Don't recurse deeper
                        continue
                    
                    # Filter out system/unwanted directories
                    dirnames[:] = [d for d in dirnames if d.lower() not in skip_dirs]
                    
                    # Find .exe files
                    for file in filenames:
                        if file.lower().endswith('.exe'):
                            exe_name = os.path.splitext(file)[0].lower()
                            exe_path = os.path.join(dirpath, file)
                            # Only store if not already found (first match wins)
                            if exe_name not in apps:
                                apps[exe_name] = exe_path
            except Exception:
                continue
        
        return apps
    
    def _fuzzy_match(self, query: str, app_names: List[str]) -> Optional[str]:
        """
        Safely match user query to an app name.
        Enforces:
        1. Exact match priority.
        2. Exclusion of sensitive administrative tools from partial/fuzzy matching.
        3. Exclusion of generic ambiguous terms from matching compound names.
        4. Whole-word token matching requiring unique unambiguous resolution.
        Returns: matched app name or None.
        """
        query_lower = query.lower().strip()
        if not query_lower:
            return None

        # 1. Exact match (case-insensitive and stripping .lnk if present)
        for name in app_names:
            clean_name = name.lower().strip()
            if clean_name.endswith('.lnk'):
                clean_name = clean_name[:-4].strip()
            if query_lower == clean_name or query_lower == name.lower().strip():
                return name

        # 2. Block generic ambiguous terms from silently matching compound apps
        if query_lower in self.GENERIC_AMBIGUOUS_TERMS:
            return None

        # 3. Whole-word token-based matching for specific multi-word or compound queries
        query_tokens = [t for t in query_lower.split() if t]
        if not query_tokens:
            return None

        candidates = []
        for name in app_names:
            clean_name = name.lower().strip()
            if clean_name.endswith('.lnk'):
                clean_name = clean_name[:-4].strip()

            # Sensitive admin apps MUST NEVER be selected via partial/fuzzy matching
            if clean_name in self.SENSITIVE_ADMIN_APPS or any(admin_app == clean_name for admin_app in self.SENSITIVE_ADMIN_APPS):
                continue

            # Negative matching protection: Visual Studio must NEVER resolve to Visual Studio Code
            if query_lower in ["visual studio", "microsoft visual studio"] and "code" in clean_name.split():
                continue

            name_tokens = clean_name.split()
            # Whole-word token check: all query tokens must match words in name_tokens
            if all(qt in name_tokens for qt in query_tokens):
                candidates.append(name)

        # Unambiguous resolution: return candidate only if exactly one matched
        if len(candidates) == 1:
            return candidates[0]

        # If 0 or >1 candidates match, return None (requires clarification or not found)
        return None
    
    def _get_app_index(self) -> Dict[str, str]:
        """
        Get cached app index or rebuild if stale
        Returns: {app_name_lower: path_or_lnk}
        """
        now = time.time()
        
        # Check if index needs rebuild
        if self._app_index is None or (now - self._index_timestamp) > self._index_ttl:
            self._app_index = self._build_app_index()
            self._index_timestamp = now
        
        return self._app_index
    
    def _build_app_index(self) -> Dict[str, str]:
        """
        Build complete app index from all discovery sources
        Returns: {app_name_lower: path_or_lnk}
        """
        index = {}
        
        # Scan Start Menu (higher priority - user-installed apps)
        index.update(self._scan_start_menu())
        
        # Scan install directories (lower priority - may include system files)
        install_apps = self._scan_install_dirs()
        for name, path in install_apps.items():
            # Only add if not already in index (Start Menu takes precedence)
            if name not in index:
                index[name] = path
        
        return index
    
    def _resolve_builtin(self, app_name: str) -> Optional[str]:
        """Resolve built-in Windows applications"""
        builtins = {
            # Classic Windows apps (on PATH)
            "notepad": "notepad.exe",
            "calculator": "calc.exe",
            "calc": "calc.exe",
            "paint": "mspaint.exe",
            "mspaint": "mspaint.exe",
            "cmd": "cmd.exe",
            "command prompt": "cmd.exe",
            "powershell": "powershell.exe",
            "explorer": "explorer.exe",
            "file explorer": "explorer.exe",
            "wordpad": "write.exe",
            "snipping tool": "SnippingTool.exe",
            "task manager": "taskmgr.exe",
            "taskmgr": "taskmgr.exe",
            "control panel": "control.exe",
            "control": "control.exe",
            "registry editor": "regedit.exe",
            "regedit": "regedit.exe",
        }
        
        if app_name in builtins:
            return builtins[app_name]
        
        return None
    
    def _find_uwp_app(self, app_name: str) -> Optional[str]:
        """
        Find UWP/Store app by name using dynamic discovery
        Returns: uwp:<AppUserModelID> or None
        """
        # Get or build UWP app index
        uwp_index = self._get_uwp_index()
        
        # Try fuzzy matching on UWP app names
        matched_name = self._fuzzy_match(app_name, list(uwp_index.keys()))
        
        if matched_name:
            app_id = uwp_index[matched_name]
            return f"uwp:{app_id}"
        
        return None
    
    def _get_uwp_index(self) -> Dict[str, str]:
        """
        Get cached UWP app index or build if not exists
        Returns: {app_name_lower: AppUserModelID}
        """
        # Check if UWP index exists (built once per session)
        if not hasattr(self, '_uwp_index') or self._uwp_index is None:
            self._uwp_index = self._discover_uwp_apps()
        
        return self._uwp_index
    
    def _discover_uwp_apps(self) -> Dict[str, str]:
        """
        Dynamically discover ALL installed UWP/Store apps using PowerShell
        Returns: {app_name_lower: AppUserModelID}
        """
        uwp_apps = {}
        
        try:
            # Use PowerShell Get-StartApps to enumerate UWP apps
            # This gives us both display names and AppUserModelIDs
            ps_command = "Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }"
            
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_command],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            
            if result.returncode == 0 and result.stdout.strip():
                # Parse output: "Display Name|AppUserModelID"
                for line in result.stdout.strip().split('\n'):
                    if '|' in line:
                        parts = line.split('|', 1)
                        if len(parts) == 2:
                            display_name = parts[0].strip()
                            app_id = parts[1].strip()
                            
                            if display_name and app_id:
                                # Store with lowercase key for matching
                                uwp_apps[display_name.lower()] = app_id
        
        except Exception as e:
            # If PowerShell fails, fall back to hardcoded essentials
            uwp_apps = self._get_fallback_uwp_apps()
        
        return uwp_apps
    
    def _get_fallback_uwp_apps(self) -> Dict[str, str]:
        """
        Fallback UWP apps if PowerShell discovery fails
        Returns: {app_name_lower: AppUserModelID}
        """
        return {
            "settings": "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel",
            "microsoft store": "Microsoft.WindowsStore_8wekyb3d8bbwe!App",
            "store": "Microsoft.WindowsStore_8wekyb3d8bbwe!App",
            "calculator": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
            "camera": "Microsoft.WindowsCamera_8wekyb3d8bbwe!App",
            "photos": "Microsoft.Windows.Photos_8wekyb3d8bbwe!App",
        }
    
    def _find_browser(self, browser_name: str) -> Optional[str]:
        """
        Locate browser executable on Windows
        Returns full absolute path to browser executable
        """
        browser_paths = {
            "chrome": [
                os.path.join(os.environ.get("PROGRAMFILES", ""), "Google\\Chrome\\Application\\chrome.exe"),
                os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google\\Chrome\\Application\\chrome.exe"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google\\Chrome\\Application\\chrome.exe"),
            ],
            "edge": [
                os.path.join(os.environ.get("PROGRAMFILES", ""), "Microsoft\\Edge\\Application\\msedge.exe"),
                os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Microsoft\\Edge\\Application\\msedge.exe"),
            ],
            "firefox": [
                os.path.join(os.environ.get("PROGRAMFILES", ""), "Mozilla Firefox\\firefox.exe"),
                os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Mozilla Firefox\\firefox.exe"),
            ],
            "brave": [
                os.path.join(os.environ.get("PROGRAMFILES", ""), "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
                os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
            ],
            "opera": [
                os.path.join(os.environ.get("PROGRAMFILES", ""), "Opera\\launcher.exe"),
                os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Opera\\launcher.exe"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs\\Opera\\launcher.exe"),
            ],
        }
        
        # Get list of possible paths for this browser
        possible_paths = browser_paths.get(browser_name, [])
        
        # Check each path and return first that exists
        for path in possible_paths:
            if os.path.isfile(path):
                return path
        
        return None
    
    def is_known_app_or_browser(self, app_name: str) -> bool:
        """
        Check if target is a known application or browser
        Used to prioritize app launch over file search
        """
        app_name_lower = app_name.lower().strip()
        app_name_lower = self.CANONICAL_APP_ALIASES.get(app_name_lower, app_name_lower)
        
        # Check builtins first
        if self._resolve_builtin(app_name_lower):
            return True
        
        # Browser name mappings for detection
        browser_keywords = {
            "chrome": ["chrome", "google chrome"],
            "edge": ["edge", "microsoft edge", "ms edge", "browser"],
            "firefox": ["firefox", "mozilla firefox"],
            "brave": ["brave", "brave browser"],
            "opera": ["opera"],
        }
        
        # Check if input matches any browser keyword
        for browser_name, keywords in browser_keywords.items():
            if app_name_lower in keywords:
                return True
        
        # Check UWP apps (dynamically discovered)
        uwp_index = self._get_uwp_index()
        matched_uwp = self._fuzzy_match(app_name_lower, list(uwp_index.keys()))
        if matched_uwp:
            return True
        
        # Check app index (Start Menu + Install dirs)
        app_index = self._get_app_index()
        matched_app = self._fuzzy_match(app_name_lower, list(app_index.keys()))
        if matched_app:
            return True
        
        # Common application keywords that should trigger app search
        known_apps = [
            "vscode", "visual studio code", "code",
            "sublime", "sublime text",
            "atom",
            "discord",
            "slack",
            "teams", "microsoft teams",
            "zoom",
            "spotify",
            "steam",
        ]
        
        for known in known_apps:
            if app_name_lower == known or known in app_name_lower:
                return True
        
        return False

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
                        file_name_no_ext = file[:-4].lower().strip()
                        # Exclude sensitive admin tools from partial matching
                        if file_name_no_ext in self.SENSITIVE_ADMIN_APPS and app_name != file_name_no_ext:
                            continue
                        if app_name == file_name_no_ext:
                            return os.path.join(root, file)
                        # Whole-word token match (only for non-generic multi-token queries)
                        if app_name not in self.GENERIC_AMBIGUOUS_TERMS:
                            q_tokens = app_name.split()
                            f_tokens = file_name_no_ext.split()
                            if len(q_tokens) > 1 and all(qt in f_tokens for qt in q_tokens):
                                return os.path.join(root, file)
        
        return None
    
    def _resolve_program_files(self, app_name: str) -> Optional[str]:
        """Search Program Files directories"""
        if app_name in self.GENERIC_AMBIGUOUS_TERMS:
            return None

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
                item_lower = item.lower().strip()
                if app_name == item_lower:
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
