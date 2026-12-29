"""
Application Resolver for ARC Desktop Chatbot
Dynamically locates installed applications on Windows
"""

import os
import glob
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional, Dict, List, Sequence, Set, Tuple

from app_closer import AppCloser
from executor import (
    _has_control_chars,
    _has_ntfs_ads,
    _has_path_traversal,
    _is_unc_or_device_path,
    is_valid_uwp_app_id,
    read_shortcut_target_path,
    validate_trusted_executable_path,
    windows_program,
)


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

    BROWSER_NAMES: Dict[str, str] = {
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

    def __init__(
        self,
        trusted_roots: Optional[Sequence[str]] = None,
        *,
        app_index: Optional[Dict[str, str]] = None,
        start_menu_roots: Optional[Sequence[str]] = None,
        install_roots: Optional[Sequence[str]] = None,
        path_dirs: Optional[Sequence[str]] = None,
        uwp_index: Optional[Dict[str, str]] = None,
        enable_execution_alias: bool = True,
    ):
        self.app_cache: Dict[str, str] = {}
        self._trusted_roots: Optional[Tuple[str, ...]] = (
            tuple(trusted_roots) if trusted_roots is not None else None
        )
        self._injected_app_index: Optional[Dict[str, str]] = (
            dict(app_index) if app_index is not None else None
        )
        self._start_menu_roots: Optional[Tuple[str, ...]] = (
            tuple(start_menu_roots) if start_menu_roots is not None else None
        )
        self._install_roots: Optional[Tuple[str, ...]] = (
            tuple(install_roots) if install_roots is not None else None
        )
        self._path_dirs: Optional[Tuple[str, ...]] = (
            tuple(path_dirs) if path_dirs is not None else None
        )
        self._injected_uwp_index: Optional[Dict[str, str]] = (
            dict(uwp_index) if uwp_index is not None else None
        )
        self._enable_execution_alias: bool = bool(enable_execution_alias)

        # App discovery index and caching
        self._app_index: Optional[Dict[str, str]] = (
            dict(app_index) if app_index is not None else None
        )
        self._ambiguous_index_keys: Set[str] = set()
        self._ambiguous_start_menu_keys: Set[str] = set()
        self._ambiguous_install_keys: Set[str] = set()
        self._ambiguous_path_keys: Set[str] = set()
        self._index_timestamp: float = 0
        self._index_ttl: int = 300  # 5 minutes cache

    def _is_unsafe_query(self, raw_query: str) -> bool:
        """Reject path traversal, UNC/device syntax, NTFS ADS, control chars, or raw filesystem paths."""
        if not raw_query or not isinstance(raw_query, str) or not raw_query.strip():
            return True
        if _has_control_chars(raw_query):
            return True
        stripped = raw_query.strip()
        if _is_unc_or_device_path(stripped) or _has_path_traversal(stripped) or _has_ntfs_ads(stripped):
            return True
        if "\\" in stripped or "/" in stripped or bool(os.path.splitdrive(stripped)[0]):
            return True
        return False

    def _finalize_resolved_path(self, candidate: Optional[str]) -> Optional[str]:
        """Canonicalize and validate any resolved application path against trusted roots."""
        if not candidate or not isinstance(candidate, str) or not candidate.strip():
            return None
        stripped = candidate.strip()
        if stripped.lower().startswith("uwp:"):
            app_id = stripped[4:].strip()
            if not is_valid_uwp_app_id(app_id):
                return None
            return f"uwp:{app_id}"
        if (
            _has_control_chars(stripped)
            or _is_unc_or_device_path(stripped)
            or _has_path_traversal(stripped)
            or _has_ntfs_ads(stripped)
        ):
            return None
        has_dir_sep = ("\\" in stripped) or ("/" in stripped) or bool(os.path.splitdrive(stripped)[0])
        if not has_dir_sep:
            resolved_bare = shutil.which(stripped)
            if not resolved_bare:
                return None
            ok_bare, real_bare, _ = validate_trusted_executable_path(resolved_bare, trusted_roots=self._trusted_roots)
            return real_bare if ok_bare else None
        ok, real_path, _ = validate_trusted_executable_path(stripped, trusted_roots=self._trusted_roots)
        return real_path if ok else None
    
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
            Full canonical path to executable, .lnk file, or uwp: prefix, or None if not found/unsafe
        """
        if self._is_unsafe_query(app_name):
            return None

        app_name_lower = app_name.lower().strip()
        app_name_lower = self.CANONICAL_APP_ALIASES.get(app_name_lower, app_name_lower)
        
        # PRIORITY 0: Check cache first (fastest)
        if app_name_lower in self.app_cache:
            cached = self._finalize_resolved_path(self.app_cache[app_name_lower])
            if cached:
                return cached
            self.app_cache.pop(app_name_lower, None)
        
        # PRIORITY 1: App Execution Alias (modern Windows apps)
        # Examples: code (VS Code), python, node, etc.
        alias_path = self._check_execution_alias(app_name_lower)
        if not alias_path and app_name_lower == "visual studio code":
            alias_path = self._check_execution_alias("code") or self._vs_code_of_its_script()
        final_alias = self._finalize_resolved_path(alias_path)
        if final_alias:
            self.app_cache[app_name_lower] = final_alias
            return final_alias
        
        # PRIORITY 2: Browsers (hardcoded paths for reliability)
        browser_map = self.BROWSER_NAMES
        
        if app_name_lower in browser_map:
            browser_name = browser_map[app_name_lower]
            browser_path = self._finalize_resolved_path(self._find_browser(browser_name))
            if browser_path:
                self.app_cache[app_name_lower] = browser_path
                return browser_path
        
        # PRIORITY 3: UWP/Store apps (hardcoded AppIDs)
        uwp_result = self._finalize_resolved_path(self._find_uwp_app(app_name_lower))
        # Windows lists desktop apps here too, by an id without "!" ("Microsoft.VisualStudioCode"). That id does not
        # show which program starts, so AppLaunchAction rejects it for a known app. Look for the program instead.
        only_an_id = uwp_result is not None and "!" not in uwp_result
        if uwp_result and not (only_an_id and app_name_lower in AppCloser.DEFAULT_PROCESS_NAME_MAP):
            self.app_cache[app_name_lower] = uwp_result
            return uwp_result
        
        # PRIORITY 4: Built-in Windows commands (notepad, calc, etc.)
        builtin = self._finalize_resolved_path(self._resolve_builtin(app_name_lower))
        if builtin:
            self.app_cache[app_name_lower] = builtin
            return builtin
        
        # Check if query is a generic ambiguous term
        if app_name_lower in self.GENERIC_AMBIGUOUS_TERMS:
            # Only exact builtin or alias is allowed; do not fall through to fuzzy or legacy substring matching
            builtin = self._finalize_resolved_path(self._resolve_builtin(app_name_lower))
            if builtin:
                self.app_cache[app_name_lower] = builtin
                return builtin
            return None

        # PRIORITY 5: App Index (Start Menu + Install dirs [+ injected PATH]) with single matcher
        # Every discovery source feeds candidates into _fuzzy_match; 0 or >1 matches fail closed.
        app_index = self._get_app_index()

        matched_name = self._fuzzy_match(app_name_lower, list(app_index.keys()))
        if matched_name is None and app_name_lower == "visual studio code":
            matched_name = self._vs_code_without_a_shortcut(app_index)
        if matched_name:
            if matched_name in self._ambiguous_index_keys:
                return None
            result = self._finalize_resolved_path(app_index[matched_name])
            if result:
                self.app_cache[app_name_lower] = result
                return result

        return None
    
    @staticmethod
    def _vs_code_without_a_shortcut(app_index: Dict[str, str]) -> Optional[str]:
        """
        The index entry of Code.exe in VS Code's own install folder, or None. Never if several entries have a name like
        VS Code's: that was ambiguous, and stays so.
        """
        if any({"visual", "studio", "code"} <= set(name.lower().split()) for name in app_index):
            return None
        folder, program = os.path.split(app_index.get("code", "").replace("\\", "/"))
        fits = program.lower() == "code.exe" and os.path.basename(folder).lower() == "microsoft vs code"
        return "code" if fits else None

    def _check_execution_alias(self, app_name: str) -> Optional[str]:
        """
        Check if app is accessible via Windows App Execution Alias
        Examples: python, code (VS Code), discord, spotify
        """
        if not self._enable_execution_alias or self._is_unsafe_query(app_name):
            return None
        for path in self._where(app_name):
            # Filter out Windows Store execution aliases (they don't work directly), and scripts: VS Code puts
            # its command line scripts "code" and "code.cmd" on PATH, and ARC starts only programs.
            if path.lower().endswith(".exe") and 'WindowsApps' not in path:
                finalized = self._finalize_resolved_path(path)
                if finalized:
                    return finalized
        return None

    def _vs_code_of_its_script(self) -> Optional[str]:
        """
        Code.exe of the VS Code whose script "code" is first on PATH (M49), or None. The script lies in the folder "bin"
        of the install folder. It is never started or read: it only says which install the name "code" means on this PC.
        """
        if not self._enable_execution_alias:
            return None
        for path in self._where("code"):
            parts = path.replace("/", "\\").split("\\")
            if len(parts) < 4 or [part.lower() for part in parts[-3:-1]] != ["microsoft vs code", "bin"] \
                    or parts[-1].lower() not in ("code", "code.cmd"):
                continue
            program = os.path.join(os.path.dirname(os.path.dirname(path)), "Code.exe")
            finalized = self._finalize_resolved_path(program) if os.path.isfile(program) else None
            if finalized:
                return finalized
        return None

    @staticmethod
    def _where(name: str) -> List[str]:
        """What Windows finds for ``name`` on PATH, first match first."""
        if any(ch in name for ch in "*?$"):  # "where" would take these as a pattern and list other programs
            return []
        try:
            result = subprocess.run(
                [windows_program("where.exe"), name],
                capture_output=True,
                text=True,
                timeout=2,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            if result.returncode == 0:
                return [line.strip() for line in result.stdout.split("\n") if line.strip()]
        except Exception:
            pass
        return []

    def _scan_start_menu(self) -> Dict[str, str]:
        """
        Scan Start Menu shortcuts and collect app references.
        Returns: {app_name_lower: lnk_file_path}
        """
        apps: Dict[str, str] = {}
        self._ambiguous_start_menu_keys = set()
        if self._start_menu_roots is not None:
            start_menu_paths = [p for p in self._start_menu_roots if p]
        else:
            start_menu_paths = [
                os.path.join(os.environ.get("APPDATA", ""), "Microsoft\\Windows\\Start Menu\\Programs"),
                os.path.join(os.environ.get("PROGRAMDATA", ""), "Microsoft\\Windows\\Start Menu\\Programs"),
            ]

        for start_path in start_menu_paths:
            if not start_path or not os.path.exists(start_path):
                continue

            try:
                # Recursively find all .lnk files
                for root, dirs, files in os.walk(start_path):
                    for file in files:
                        if file.lower().endswith('.lnk'):
                            lnk_path = os.path.join(root, file)
                            app_name = os.path.splitext(file)[0].lower()
                            if app_name in apps:
                                prev_real = os.path.normcase(os.path.realpath(apps[app_name]))
                                cur_real = os.path.normcase(os.path.realpath(lnk_path))
                                if prev_real != cur_real and not self._same_program(apps[app_name], lnk_path):
                                    self._ambiguous_start_menu_keys.add(app_name)
                            else:
                                apps[app_name] = lnk_path
            except Exception:
                continue

        return apps

    @staticmethod
    def _same_program(shortcut: str, other: str) -> bool:
        """
        True if two shortcuts start the same program file, such as one for this user and one for everyone. ARC starts
        that file without the shortcut's arguments. A target that can't be read is never the same.
        """
        one, two = read_shortcut_target_path(shortcut), read_shortcut_target_path(other)
        return bool(one and two) and os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(two))

    def _scan_install_dirs(self) -> Dict[str, str]:
        """
        Scan common install directories for .exe files.
        Returns: {exe_name_lower: exe_full_path}
        """
        apps: Dict[str, str] = {}
        self._ambiguous_install_keys = set()
        if self._install_roots is not None:
            search_roots = [p for p in self._install_roots if p]
        else:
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
                            if exe_name in apps:
                                prev_real = os.path.normcase(os.path.realpath(apps[exe_name]))
                                cur_real = os.path.normcase(os.path.realpath(exe_path))
                                if prev_real != cur_real:
                                    self._ambiguous_install_keys.add(exe_name)
                            else:
                                apps[exe_name] = exe_path
            except Exception:
                continue

        return apps

    def _scan_path_dirs(self) -> Dict[str, str]:
        """Scan explicitly injected PATH directories for .exe candidates."""
        apps: Dict[str, str] = {}
        self._ambiguous_path_keys = set()
        if not self._path_dirs:
            return apps
        for path_dir in self._path_dirs:
            if not path_dir or not os.path.isdir(path_dir) or "windowsapps" in path_dir.lower():
                continue
            try:
                for file in os.listdir(path_dir):
                    if file.lower().endswith(".exe"):
                        exe_path = os.path.join(path_dir, file)
                        if os.path.isfile(exe_path):
                            exe_name = os.path.splitext(file)[0].lower()
                            if exe_name in apps:
                                prev_real = os.path.normcase(os.path.realpath(apps[exe_name]))
                                cur_real = os.path.normcase(os.path.realpath(exe_path))
                                if prev_real != cur_real:
                                    self._ambiguous_path_keys.add(exe_name)
                            else:
                                apps[exe_name] = exe_path
            except Exception:
                continue
        return apps

    def _fuzzy_match(self, query: str, app_names: List[str]) -> Optional[str]:
        """
        Single authoritative name-matching implementation for discovered apps.
        Enforces:
        1. Exact match priority (requires unambiguous match).
        2. Exclusion of sensitive administrative tools from partial/fuzzy matching.
        3. Exclusion of generic ambiguous terms from matching compound names.
        4. Whole-word token matching requiring unique unambiguous resolution.
        Returns: matched app name or None (0 or >1 matches fail closed).
        """
        query_lower = query.lower().strip()
        if not query_lower:
            return None

        # 1. Exact match (case-insensitive and stripping .lnk if present)
        exact_matches = []
        for name in app_names:
            clean_name = name.lower().strip()
            if clean_name.endswith('.lnk'):
                clean_name = clean_name[:-4].strip()
            if query_lower == clean_name or query_lower == name.lower().strip():
                exact_matches.append(name)
        if len(exact_matches) == 1:
            return exact_matches[0]
        if len(exact_matches) > 1:
            return None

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
        Get cached app index or rebuild if stale.
        Returns: {app_name_lower: path_or_lnk}
        """
        if self._injected_app_index is not None:
            return dict(self._injected_app_index)

        now = time.time()

        # Check if index needs rebuild
        if self._app_index is None or (now - self._index_timestamp) > self._index_ttl:
            self._app_index = self._build_app_index()
            self._index_timestamp = now

        return self._app_index

    def _build_app_index(self) -> Dict[str, str]:
        """
        Build complete app index from all discovery sources.
        Returns: {app_name_lower: path_or_lnk}
        """
        if self._injected_app_index is not None:
            return dict(self._injected_app_index)

        index: Dict[str, str] = {}
        ambiguous: Set[str] = set()

        # Scan Start Menu (higher priority - user-installed apps)
        start_apps = self._scan_start_menu()
        index.update(start_apps)
        ambiguous.update(self._ambiguous_start_menu_keys)

        # Scan install directories (lower priority - may include system files)
        install_apps = self._scan_install_dirs()
        for name, path in install_apps.items():
            # Only add if not already in index (Start Menu takes precedence)
            if name not in index:
                index[name] = path
                if name in self._ambiguous_install_keys:
                    ambiguous.add(name)

        # Scan explicitly injected PATH dirs if configured
        if self._path_dirs is not None:
            path_apps = self._scan_path_dirs()
            for name, path in path_apps.items():
                if name not in index:
                    index[name] = path
                    if name in self._ambiguous_path_keys:
                        ambiguous.add(name)

        self._ambiguous_index_keys = ambiguous
        return index
    
    _BUILTIN_APP_EXECUTABLES: Dict[str, str] = {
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

    def _resolve_builtin(self, app_name: str) -> Optional[str]:
        """Resolve built-in Windows applications"""
        if app_name in self._BUILTIN_APP_EXECUTABLES:
            exe_name = self._BUILTIN_APP_EXECUTABLES[app_name]
            windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
            if exe_name == "calc.exe":
                # Windows Server: calc.exe only starts this program and exits, so its launch cannot be confirmed.
                classic = self._finalize_resolved_path(os.path.join(windir, "System32", "win32calc.exe"))
                if classic:
                    return classic
            resolved_exe = shutil.which(exe_name)
            if resolved_exe and "windowsapps" not in resolved_exe.lower():
                final = self._finalize_resolved_path(resolved_exe)
                if final:
                    return final
            for subdir in ("System32", "SysWOW64", ""):
                candidate = os.path.join(windir, subdir, exe_name) if subdir else os.path.join(windir, exe_name)
                if os.path.isfile(candidate):
                    final = self._finalize_resolved_path(candidate)
                    if final:
                        return final
        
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
        if self._injected_uwp_index is not None:
            return dict(self._injected_uwp_index)

        # Check if UWP index exists (built once per session)
        if not hasattr(self, '_uwp_index') or self._uwp_index is None:
            self._uwp_index = self._discover_uwp_apps()
        
        return self._uwp_index
    
    def _discover_uwp_apps(self) -> Dict[str, str]:
        """
        Dynamically discover installed UWP/Store apps using PowerShell with explicit UTF-8 encoding.
        Returns: {app_name_lower: AppUserModelID}
        """
        uwp_apps: Dict[str, str] = {}
        ps_command = (
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
            "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
            "Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }"
        )

        try:
            # Force explicit UTF-8 decoding with replacement so malformed host bytes never crash _readerthread
            result = subprocess.run(
                [windows_program("powershell.exe"), "-NoProfile", "-Command", ps_command],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError, subprocess.SubprocessError, OSError):
            # PowerShell unavailable, timed out, or failed to launch
            return self._get_fallback_uwp_apps()

        if result.returncode != 0:
            return self._get_fallback_uwp_apps()

        raw_stdout = result.stdout
        if isinstance(raw_stdout, (bytes, bytearray)):
            stdout_text = bytes(raw_stdout).decode("utf-8", errors="replace")
        elif isinstance(raw_stdout, str):
            stdout_text = raw_stdout
        else:
            stdout_text = ""

        if stdout_text.strip():
            # Parse output: "Display Name|AppUserModelID"
            for line in stdout_text.splitlines():
                if '|' in line:
                    display_name, app_id = line.split('|', 1)
                    display_name = display_name.lstrip("\ufeff").strip()
                    app_id = app_id.strip()
                    if display_name and app_id:
                        uwp_apps[display_name.lower()] = app_id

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

    @staticmethod
    def parse_uwp_app_id(uwp_ref: Optional[str]) -> Optional[Dict[str, Optional[str]]]:
        """
        Parse structured package identity metadata from a UWP AppUserModelID without
        inventing executable filenames from display names.
        """
        if not uwp_ref or not isinstance(uwp_ref, str):
            return None
        cleaned = uwp_ref.strip()
        if cleaned.lower().startswith("uwp:"):
            cleaned = cleaned[4:].strip()
        if not cleaned:
            return None

        if "!" in cleaned:
            package_family, app_entry = cleaned.split("!", 1)
        else:
            package_family, app_entry = cleaned, None

        package_name = package_family.split("_", 1)[0] if "_" in package_family else package_family
        return {
            "app_id": cleaned,
            "package_family": package_family.strip() or None,
            "package_name": package_name.strip() or None,
            "app_entry": app_entry.strip() if app_entry else None,
        }

    def get_uwp_display_name(self, uwp_ref: Optional[str]) -> Optional[str]:
        """
        Look up cached UWP display name for an AUMID without triggering a new PowerShell scan.
        """
        parsed = self.parse_uwp_app_id(uwp_ref)
        if not parsed or not parsed.get("app_id"):
            return None
        target_id = parsed["app_id"].lower()
        cached_index = getattr(self, "_uwp_index", None)
        if isinstance(cached_index, dict):
            for disp_name, mapped_id in cached_index.items():
                if isinstance(mapped_id, str) and mapped_id.strip().lower() == target_id:
                    return disp_name
        return None
    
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
    
    def is_exact_app_name(self, app_name: str) -> bool:
        """True only when the whole text is an app's name or alias. No partial or whole-word matching, so
        "help" is not "Get Help" and "notepad closed" is not Notepad. Used where the user's wording gives
        only a weak hint that an app is meant (phrase_normalizer)."""
        if self._is_unsafe_query(app_name):
            return False
        name = " ".join(app_name.lower().split())
        if name in self.CANONICAL_APP_ALIASES or name in self._BUILTIN_APP_EXECUTABLES or name in self.BROWSER_NAMES:
            return True
        return any(
            name == key.lower().strip().removesuffix(".lnk").strip()
            for index in (self._get_app_index(), self._get_uwp_index()) for key in index
        )

    def known_app_names(self) -> Set[str]:
        """
        The app names that ARC can tell without looking for apps, which can take many seconds: its own, and the
        installed ones if an earlier command listed them. Only for asking "Did you mean ...?".
        """
        names = {*self.CANONICAL_APP_ALIASES, *self._BUILTIN_APP_EXECUTABLES, *self.BROWSER_NAMES}
        for index in (self._injected_app_index, getattr(self, "_app_index", None),
                      self._injected_uwp_index, getattr(self, "_uwp_index", None)):
            names.update(key.lower().strip().removesuffix(".lnk").strip() for key in index or ())
        return names

    def resolves_exactly(self, app_name: str) -> bool:
        """
        True only when resolve() finds the very app that ``app_name`` names, so opening it needs no question
        (permission.is_exact_open). It judges what resolve() returned, because resolve() can also return the only
        app whose name contains the words ("slack" for "Slack Helper"). "browser" is refused: ARC picks which one.

        Only apps whose program is known are accepted: the ones ARC has a program name for (AppLaunchAction checks
        that program) and Store packages. A Start Menu or install-folder entry can be anything ("Uninstall",
        "Readme"), so it is refused even when its name is exact.
        """
        name = " ".join(app_name.lower().split())
        if name == "browser" or name in self.GENERIC_AMBIGUOUS_TERMS:
            return False
        resolved = self.resolve(app_name)
        if not resolved:
            return False
        canonical = self.CANONICAL_APP_ALIASES.get(name, name)
        if resolved.lower().startswith("uwp:"):
            # Without "!" the id is not a Store package: Windows lists every Start Menu shortcut that way too.
            return "!" in resolved and any(
                key.lower().strip() in (name, canonical) and f"uwp:{app_id}".lower() == resolved.lower()
                for key, app_id in self._get_uwp_index().items()
            )
        if canonical not in AppCloser.DEFAULT_PROCESS_NAME_MAP:
            return False
        # A program, or its Start Menu shortcut, whose file name is the app's name.
        programs = [self._BUILTIN_APP_EXECUTABLES.get(name), AppCloser.DEFAULT_PROCESS_NAME_MAP[canonical]]
        expected = {name, canonical} | {os.path.splitext(p)[0].lower() for p in programs if p}
        if "calc" in expected:
            expected.add("win32calc")  # the classic Calculator, see _resolve_builtin
        return os.path.splitext(resolved.replace("\\", "/").rsplit("/", 1)[-1])[0].lower() in expected

    def is_known_app_or_browser(self, app_name: str) -> bool:
        """
        Check if target is a known application or browser
        Used to prioritize app launch over file search
        """
        if self._is_unsafe_query(app_name):
            return False
        app_name_lower = app_name.lower().strip()
        app_name_lower = self.CANONICAL_APP_ALIASES.get(app_name_lower, app_name_lower)
        
        # Check builtins first (recognize known built-in app names even when PATH/env is minimal)
        if app_name_lower in self._BUILTIN_APP_EXECUTABLES or self._resolve_builtin(app_name_lower):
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
