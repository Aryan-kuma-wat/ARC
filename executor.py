"""
Action Executor for ARC Desktop Chatbot
Executes system actions (launch apps, open files, open websites)
"""

import os
import subprocess
import urllib.parse
from typing import Tuple, Set

# Explicit conservative allowlist of supported document, data, and media extensions
SUPPORTED_FILE_EXTENSIONS: Set[str] = {
    # Documents and text files
    ".txt",
    ".md",
    ".rtf",
    ".pdf",
    ".doc",
    ".docx",
    # Tabular and spreadsheets
    ".xls",
    ".xlsx",
    ".csv",
    # Presentations
    ".ppt",
    ".pptx",
    # Structured data and text configuration
    ".json",
    ".xml",
    ".log",
    # Raster image media (SVG excluded due to script-execution risk)
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".webp",
    # Audio and video media
    ".mp3",
    ".wav",
    ".mp4",
    ".avi",
}


class Executor:
    """Execute system actions"""
    
    def execute_app(self, app_path: str) -> Tuple[bool, str]:
        """
        Launch an application
        
        Args:
            app_path: Path to application executable or shortcut, or UWP app ID
            
        Returns:
            Tuple of (success, message)
        """
        try:
            # Check if this is a UWP app (marked with "uwp:" prefix)
            if app_path.startswith("uwp:"):
                # Extract UWP app ID
                app_id = app_path[4:]  # Remove "uwp:" prefix
                
                # Launch UWP app via Windows shell:AppsFolder
                # This is the Windows-correct way to launch Store/UWP apps
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
                return True, "Launched UWP application"
            
            # Classic app launching
            if app_path.endswith(".lnk"):
                # Use os.startfile for shortcuts
                os.startfile(app_path)
            elif app_path.endswith(".exe"):
                # Use subprocess for executables
                subprocess.Popen([app_path], shell=True)
            else:
                # Try os.startfile for built-in commands
                subprocess.Popen(app_path, shell=True)
            
            return True, f"Launched application"
        except Exception as e:
            return False, f"Failed to launch application: {str(e)}"
    
    def execute_file(self, file_path: str) -> Tuple[bool, str]:
        """
        Open a file or folder with execution-boundary safety checks
        
        Args:
            file_path: Path to file or folder
            
        Returns:
            Tuple of (success, message)
        """
        try:
            if not file_path or not isinstance(file_path, str):
                return False, "Invalid file path."

            # Check if target is a folder BEFORE opening
            if os.path.isdir(file_path):
                # For folders: use explorer.exe to bring window to foreground
                # This ensures File Explorer opens visibly, not in background
                subprocess.Popen(["explorer", file_path], shell=False)
                return True, f"Opened folder"

            # Second-stage defense: assert supported file extension before os.startfile
            ext = os.path.splitext(file_path)[1].lower()
            if not ext or ext not in SUPPORTED_FILE_EXTENSIONS:
                return False, f"Execution blocked: opening files with extension '{ext}' is not supported for security reasons."

            # For files: use os.startfile (opens with default application)
            os.startfile(file_path)
            return True, f"Opened file"
        except Exception as e:
            return False, f"Failed to open: {str(e)}"
    
    def execute_website(self, url: str, browser_path: str) -> Tuple[bool, str]:
        """
        Open a website in specified browser with execution-boundary safety checks
        
        Args:
            url: URL to open
            browser_path: Path to browser executable
            
        Returns:
            Tuple of (success, message)
        """
        try:
            if not url or not isinstance(url, str):
                return False, "Invalid URL provided."

            url_clean = url.strip()
            if url_clean.startswith("-") or url_clean.startswith("/"):
                return False, "Execution blocked: destination cannot be a command-line flag."

            parsed = urllib.parse.urlparse(url_clean)
            if parsed.scheme.lower() not in ("http", "https"):
                return False, f"Execution blocked: unauthorized URL scheme '{parsed.scheme}'."

            if not parsed.netloc or not parsed.hostname:
                return False, "Execution blocked: URL missing valid hostname."

            if parsed.hostname.startswith("-"):
                return False, "Execution blocked: hostname cannot start with '-'."

            try:
                if parsed.port is not None:
                    if not (1 <= parsed.port <= 65535):
                        return False, "Execution blocked: invalid port number in URL."
            except ValueError:
                return False, "Execution blocked: malformed port in URL."

            if any(ord(c) < 32 or ord(c) == 127 for c in url_clean):
                return False, "Execution blocked: URL contains control characters."

            # Use --new-window flag to force browser to open URL directly
            # Pass argument list with shell=False (default) to prevent shell execution
            subprocess.Popen([browser_path, "--new-window", url_clean])
            return True, f"Opened in browser"
        except Exception as e:
            return False, f"Failed to open website: {str(e)}"
