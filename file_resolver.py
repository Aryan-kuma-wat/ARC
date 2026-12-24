"""
File and Folder Resolver for ARC Desktop Chatbot
Resolves file and folder references to actual paths
"""

import os
import re
from pathlib import Path
from typing import List, Optional, Set, Tuple

from file_access import user_folders


class FileResolver:
    """Resolve file and folder references to actual paths"""
    
    # An optional article, the directory name, and an optional word for "folder" on either side.
    _COMMON_DIR_REF = re.compile(
        r"(?:(?:the|my)\s+)?(?:(?:folder|directory)\s+)?(\w+)(?:\s+(?:folder|directory|dir))?"
    )

    def __init__(self, user_home: Optional[str] = None, search_roots: Optional[List[str]] = None):
        self.user_home = os.path.abspath(user_home) if user_home else str(Path.home())
        
        # Common directory mappings. For the real user, ask Windows: OneDrive can keep these folders elsewhere.
        names = ("Desktop", "Downloads", "Documents", "Pictures", "Videos", "Music")
        found = {} if user_home else user_folders()
        self.common_dirs = {name.lower(): found.get(name) or os.path.join(self.user_home, name) for name in names}
        self.common_dirs["home"] = self.user_home

        if search_roots is not None:
            configured_roots = [
                os.path.abspath(str(r))
                for r in search_roots
                if isinstance(r, str) and r.strip() and not self._is_filesystem_root(r)
            ]
            self.search_roots = configured_roots
        else:
            self.search_roots = (
                [self.user_home]
                if not self._is_filesystem_root(self.user_home)
                else []
            )

    @staticmethod
    def _is_filesystem_root(path_str: str) -> bool:
        """Return True if path_str points to a bare drive/filesystem root (e.g., C:\\ or /)."""
        norm = os.path.normpath(os.path.abspath(path_str))
        return os.path.dirname(norm) == norm
    
    def resolve(self, path_ref: str) -> Optional[str]:
        """
        Resolve a file or folder reference to an actual path
        
        Args:
            path_ref: User's reference to a file or folder
            
        Returns:
            Resolved absolute path, or None if not found/invalid
        """
        path_ref = path_ref.strip()
        
        # Try resolution strategies
        strategies = [
            self._resolve_common_dir,
            self._resolve_absolute,
            self._resolve_inside_common_dir,
            self._resolve_relative_to_home,
            self._resolve_relative_to_cwd,
            self._resolve_env_vars,
        ]
        
        for strategy in strategies:
            result = strategy(path_ref)
            if result and os.path.exists(result):
                return result
        
        return None
    
    def _resolve_common_dir(self, path_ref: str) -> Optional[str]:
        """
        Resolve a reference that names a common directory and nothing else: "documents", "my downloads",
        "the pictures folder". A longer reference that merely contains such a name ("Documents/resume.pdf",
        "homework.docx", "create a folder in documents") is about something else, so it is left to the
        other strategies instead of opening the whole directory.
        """
        match = self._COMMON_DIR_REF.fullmatch(path_ref.strip().lower())
        return self.common_dirs.get(match.group(1)) if match else None
    
    def _resolve_absolute(self, path_ref: str) -> Optional[str]:
        """Resolve absolute paths"""
        # Normalize path separators
        path_ref = path_ref.replace("/", "\\")
        
        # Check if it looks like an absolute path
        if os.path.isabs(path_ref):
            return path_ref
        
        # Check for drive letter patterns
        if len(path_ref) >= 2 and path_ref[1] == ":":
            return path_ref
        
        return None
    
    def _resolve_inside_common_dir(self, path_ref: str) -> Optional[str]:
        """Resolve "Documents/resume.pdf" and "~/Documents/resume.pdf" from where that folder really is"""
        match = re.fullmatch(r"(?:~[\\/])?(\w+)[\\/]([^:]+)", path_ref)
        folder = self.common_dirs.get(match.group(1).lower()) if match else None
        if folder is None or match.group(1).lower() == "home":
            return None
        return os.path.join(folder, match.group(2).lstrip("\\/"))

    def _resolve_relative_to_home(self, path_ref: str) -> Optional[str]:
        """Resolve paths relative to user home"""
        # Handle ~ notation
        if path_ref.startswith("~"):
            path_ref = path_ref.replace("~", self.user_home, 1)
            return path_ref
        
        # Try joining with home directory
        potential_path = os.path.join(self.user_home, path_ref)
        if os.path.exists(potential_path):
            return potential_path
        
        return None
    
    def _resolve_relative_to_cwd(self, path_ref: str) -> Optional[str]:
        """Resolve paths relative to current working directory"""
        cwd = os.getcwd()
        potential_path = os.path.join(cwd, path_ref)
        
        if os.path.exists(potential_path):
            return potential_path
        
        return None
    
    def _resolve_env_vars(self, path_ref: str) -> Optional[str]:
        """Resolve environment variable references"""
        # Expand environment variables
        expanded = os.path.expandvars(path_ref)
        
        if expanded != path_ref and os.path.exists(expanded):
            return expanded
        
        return None
    
    def is_directory(self, path: str) -> bool:
        """Check if resolved path is a directory"""
        return os.path.isdir(path)
    
    def is_file(self, path: str) -> bool:
        """Check if resolved path is a file"""
        return os.path.isfile(path)
    
    def search_by_name(self, name: str, max_depth: int = 10, timeout: int = 15) -> List[Tuple[str, bool, bool]]:
        """
        Recursively search for files/folders by name in portable user directories.
        
        Args:
            name: Name to search for (case-insensitive)
            max_depth: Maximum directory depth to search
            timeout: Maximum time in seconds to search
            
        Returns:
            List of tuples: (path, is_exact_match, is_folder)
        """
        import time

        if not name or not isinstance(name, str) or not name.strip():
            return []
        
        results: List[Tuple[str, bool, bool]] = []
        seen_paths: Set[str] = set()
        visited_dirs: Set[str] = set()
        search_name_lower = name.lower().strip()
        start_time = time.time()
        
        # Directories to skip (performance optimization)
        skip_dirs = {
            'appdata', 'programdata', 'windows', 'program files', 'program files (x86)',
            '$recycle.bin', 'system volume information', 'perflogs',
            'node_modules', '.git', '__pycache__', '.vscode', '.idea',
            'anaconda3', 'miniconda3', 'virtualenv', 'venv', 'env'
        }
        
        # Priority search locations within user home (search these first)
        priority_dirs = [self.common_dirs[name] for name in ("desktop", "documents", "downloads", "pictures", "videos")]
        
        def should_skip_dir(dir_name: str) -> bool:
            """Check if directory should be skipped"""
            dir_lower = dir_name.lower()
            if dir_lower in skip_dirs:
                return True
            # Skip hidden directories
            if dir_name.startswith('.'):
                return True
            return False
        
        def search_directory(root_path: str, current_depth: int = 0) -> None:
            """Recursively search a directory"""
            if time.time() - start_time > timeout:
                return
            if current_depth > max_depth:
                return

            norm_dir = os.path.normcase(os.path.realpath(root_path))
            if norm_dir in visited_dirs:
                return
            visited_dirs.add(norm_dir)
            
            try:
                items = os.listdir(root_path)
            except (PermissionError, OSError):
                return
            
            for item in items:
                if time.time() - start_time > timeout:
                    return
                
                item_path = os.path.join(root_path, item)
                item_lower = item.lower()
                
                is_exact = (item_lower == search_name_lower)
                is_partial = (search_name_lower in item_lower)
                
                if is_exact or is_partial:
                    norm_item = os.path.normcase(os.path.abspath(item_path))
                    if norm_item not in seen_paths:
                        seen_paths.add(norm_item)
                        is_folder = os.path.isdir(item_path)
                        results.append((item_path, is_exact, is_folder))
                
                if os.path.isdir(item_path):
                    if not should_skip_dir(item):
                        search_directory(item_path, current_depth + 1)
        
        # Search priority user-home subdirectories first
        for priority_dir in priority_dirs:
            if os.path.exists(priority_dir):
                search_directory(priority_dir, current_depth=0)
        
        # Then search remaining configured portable roots (without descending into drive roots)
        for search_root in self.search_roots:
            if search_root and not self._is_filesystem_root(search_root) and os.path.exists(search_root):
                search_directory(search_root, current_depth=0)
        
        # Sort deterministically: exact matches first, folders before files, then path
        results.sort(key=lambda x: (not x[1], not x[2], x[0].lower()))
        
        return results
