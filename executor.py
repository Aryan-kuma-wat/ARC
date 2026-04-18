"""
Action Executor for ARC Desktop Chatbot
Executes system actions (launch apps, open files, open websites)
"""

import os
import subprocess
from typing import Tuple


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
        Open a file or folder
        
        Args:
            file_path: Path to file or folder
            
        Returns:
            Tuple of (success, message)
        """
        try:
            # Check if target is a folder BEFORE opening
            if os.path.isdir(file_path):
                # For folders: use explorer.exe to bring window to foreground
                # This ensures File Explorer opens visibly, not in background
                subprocess.Popen(["explorer", file_path], shell=False)
                return True, f"Opened folder"
            else:
                # For files: use os.startfile (opens with default application)
                os.startfile(file_path)
                return True, f"Opened file"
        except Exception as e:
            return False, f"Failed to open: {str(e)}"
    
    def execute_website(self, url: str, browser_path: str) -> Tuple[bool, str]:
        """
        Open a website in specified browser
        
        Args:
            url: URL to open
            browser_path: Path to browser executable
            
        Returns:
            Tuple of (success, message)
        """
        try:
            # Use --new-window flag to force browser to open URL directly
            # This prevents the browser from delegating to the system default browser
            subprocess.Popen([browser_path, "--new-window", url])
            return True, f"Opened in browser"
        except Exception as e:
            return False, f"Failed to open website: {str(e)}"
