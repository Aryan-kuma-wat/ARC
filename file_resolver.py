"""
File and Folder Resolver for ARC Desktop Chatbot
Resolves file and folder references to actual paths
"""

import os
from pathlib import Path
from typing import Optional


class FileResolver:
    """Resolve file and folder references to actual paths"""
    
    def __init__(self):
        self.user_home = str(Path.home())
        
        # Common directory mappings
        self.common_dirs = {
            "desktop": os.path.join(self.user_home, "Desktop"),
            "downloads": os.path.join(self.user_home, "Downloads"),
            "documents": os.path.join(self.user_home, "Documents"),
            "pictures": os.path.join(self.user_home, "Pictures"),
            "videos": os.path.join(self.user_home, "Videos"),
            "music": os.path.join(self.user_home, "Music"),
            "home": self.user_home,
        }
    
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
        """Resolve common directory keywords"""
        path_lower = path_ref.lower()
        
        # Direct keyword match
        if path_lower in self.common_dirs:
            return self.common_dirs[path_lower]
        
        # Partial match (e.g., "the desktop", "my downloads")
        for keyword, dir_path in self.common_dirs.items():
            if keyword in path_lower:
                return dir_path
        
        return None
    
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
    
    def search_by_name(self, name: str, max_depth: int = 10, timeout: int = 15):
        """
        Recursively search for files/folders by name in user directories
        
        Args:
            name: Name to search for (case-insensitive)
            max_depth: Maximum directory depth to search
            timeout: Maximum time in seconds to search
            
        Returns:
            List of tuples: (path, is_exact_match, is_folder)
        """
        import time
        
        results = []
        search_name_lower = name.lower().strip()
        start_time = time.time()
        
        # Directories to skip (performance optimization)
        skip_dirs = {
            'appdata', 'programdata', 'windows', 'program files', 'program files (x86)',
            '$recycle.bin', 'system volume information', 'perflogs',
            'node_modules', '.git', '__pycache__', '.vscode', '.idea',
            'anaconda3', 'miniconda3', 'virtualenv', 'venv', 'env'
        }
        
        # MULTIPLE SEARCH ROOTS - search in all these locations
        search_roots = [
            self.user_home,  # C:\Users\<username>
            r"C:\ASHU BCUP",  # Custom user data directory
        ]
        
        # Priority search locations within user home (search these first)
        priority_dirs = [
            os.path.join(self.user_home, "Desktop"),
            os.path.join(self.user_home, "Documents"),
            os.path.join(self.user_home, "Downloads"),
            os.path.join(self.user_home, "Pictures"),
            os.path.join(self.user_home, "Videos"),
        ]
        
        def should_skip_dir(dir_name):
            """Check if directory should be skipped"""
            dir_lower = dir_name.lower()
            if dir_lower in skip_dirs:
                return True
            # Skip hidden directories
            if dir_name.startswith('.'):
                return True
            return False
        
        def search_directory(root_path, current_depth=0):
            """Recursively search a directory"""
            # Check timeout
            if time.time() - start_time > timeout:
                return
            
            # Check depth limit
            if current_depth > max_depth:
                return
            
            try:
                items = os.listdir(root_path)
            except (PermissionError, OSError):
                # Skip directories we can't access
                return
            
            for item in items:
                # Check timeout periodically
                if time.time() - start_time > timeout:
                    return
                
                item_path = os.path.join(root_path, item)
                item_lower = item.lower()
                
                # Check if this item matches our search
                is_exact = (item_lower == search_name_lower)
                is_partial = (search_name_lower in item_lower)
                
                if is_exact or is_partial:
                    is_folder = os.path.isdir(item_path)
                    results.append((item_path, is_exact, is_folder))
                    
                    # If exact match found, we can be less aggressive about continuing
                    # but still continue to find all exact matches for user selection
                
                # Recurse into subdirectories
                if os.path.isdir(item_path):
                    if not should_skip_dir(item):
                        search_directory(item_path, current_depth + 1)
        
        # Search priority directories first (within user home)
        for priority_dir in priority_dirs:
            if os.path.exists(priority_dir):
                search_directory(priority_dir, current_depth=0)
        
        # Then search ALL configured root directories
        for search_root in search_roots:
            if os.path.exists(search_root):
                # Skip if already searched (e.g., user home in priority dirs)
                already_searched = any(
                    priority_dir.startswith(search_root) 
                    for priority_dir in priority_dirs
                )
                if not already_searched or search_root != self.user_home:
                    search_directory(search_root, current_depth=0)
        
        # Sort results: exact matches first, folders before files
        results.sort(key=lambda x: (not x[1], not x[2]))
        
        return results
