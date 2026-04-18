"""
Intent Parser for ARC Desktop Chatbot
Handles natural language understanding and command classification
"""

import re
from typing import Dict, Tuple, Optional


class IntentParser:
    """Parse user commands and extract intent with entities"""
    
    # Intent types
    INTENT_ACTIVATE = "ACTIVATE"
    INTENT_EXIT = "EXIT"
    INTENT_OPEN_TARGET = "OPEN_TARGET"  # Ambiguous target - could be file/folder/app
    INTENT_OPEN_APP = "OPEN_APP"
    INTENT_OPEN_FILE = "OPEN_FILE"
    INTENT_OPEN_WEBSITE = "OPEN_WEBSITE"
    
    # Contextual intents (for command chaining)
    INTENT_CREATE_NEW_FILE = "CREATE_NEW_FILE"
    INTENT_NEW_TAB = "NEW_TAB"
    INTENT_CLOSE = "CLOSE"  # Close active window (Alt+F4)
    INTENT_CLOSE_APP = "CLOSE_APP"  # Close specific application by name
    
    # Additional terminal action intents
    INTENT_SAVE_FILE = "SAVE_FILE"
    INTENT_MINIMIZE = "MINIMIZE"
    INTENT_MAXIMIZE = "MAXIMIZE"
    INTENT_COPY = "COPY"
    INTENT_PASTE = "PASTE"
    INTENT_UNDO = "UNDO"
    INTENT_REDO = "REDO"
    INTENT_CLOSE_TAB = "CLOSE_TAB"
    
    # Direct browser specification (e.g., "open youtube in edge")
    INTENT_OPEN_IN_BROWSER = "OPEN_IN_BROWSER"
    
    INTENT_UNKNOWN = "UNKNOWN"
    
    def __init__(self):
        # Activation keywords
        self.activate_keywords = ["start", "activate", "begin", "wake", "online"]
        
        # Exit keywords
        self.exit_keywords = ["exit", "quit", "shutdown", "stop", "close", "bye", "goodbye"]
        
        # Action keywords
        self.action_keywords = ["open", "launch", "start", "run", "execute", "show", "goto", "go to", "visit"]
        
        # Common file extensions
        self.file_extensions = [
            ".txt", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
            ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".mp4", ".mp3", ".avi",
            ".zip", ".rar", ".exe", ".py", ".js", ".html", ".css", ".json"
        ]
        
        # Common directory keywords
        self.directory_keywords = [
            "desktop", "downloads", "documents", "pictures", "videos", "music",
            "folder", "directory", "dir"
        ]
        
        # URL patterns
        self.url_pattern = re.compile(
            r'(https?://|www\.|[a-zA-Z0-9-]+\.(com|org|net|edu|gov|io|co|ai|dev))'
        )
    
    def parse(self, command: str) -> Tuple[str, Optional[str]]:
        """
        Parse a command and return (intent, entity)
        
        Args:
            command: User input string
            
        Returns:
            Tuple of (intent_type, extracted_entity)
        """
        if not command or not command.strip():
            return self.INTENT_UNKNOWN, None
        
        command = command.strip().lower()
        
        # CRITICAL: Check for action keywords (like "open", "launch") FIRST
        # This prevents terminal action patterns from incorrectly matching
        # commands like "open new file in word"
        
        # First, check if command starts with an action keyword
        starts_with_action = False
        for action in self.action_keywords:
            if command.startswith(action + " "):
                starts_with_action = True
                break
        
        # Only check for terminal actions if command does NOT start with "open/launch/etc"
        # OR if this is being called during chain processing (where each segment is standalone)
        if not starts_with_action:
            # Check for contextual actions (for command chaining)
            # These are standalone terminal actions
            
            # New file / Create document
            if "create new file" in command or "new file" in command:
                return self.INTENT_CREATE_NEW_FILE, None
            
            if "new document" in command:
                return self.INTENT_CREATE_NEW_FILE, None
            
            # Save file
            if "save file" in command or "save document" in command:
                return self.INTENT_SAVE_FILE, None
            
            if command == "save" or command == "save it":
                return self.INTENT_SAVE_FILE, None
            
            # Window management
            if "minimize" in command:
                return self.INTENT_MINIMIZE, None
            
            if "maximize" in command or "fullscreen" in command:
                return self.INTENT_MAXIMIZE, None
            
            if command == "close" or command == "close it" or command == "close window":
                return self.INTENT_CLOSE, None
            
            # Clipboard operations
            if command == "copy" or command == "copy this":
                return self.INTENT_COPY, None
            
            if command == "paste" or command == "paste here":
                return self.INTENT_PASTE, None
            
            # Edit operations
            if command == "undo":
                return self.INTENT_UNDO, None
            
            if command == "redo":
                return self.INTENT_REDO, None
            
            # Tab operations
            if "new tab" in command:
                return self.INTENT_NEW_TAB, None
            
            if "close tab" in command:
                return self.INTENT_CLOSE_TAB, None
        
        # Check for "close <app_name>" pattern (e.g., "close chrome", "close word")
        # Must come BEFORE exit keywords check to avoid conflict with "close"
        if command.startswith("close "):
            app_name = command[6:].strip()  # Extract everything after "close "
            if app_name:  # Make sure there's an app name
                return self.INTENT_CLOSE_APP, app_name
        
        # Check for activation
        if command in self.activate_keywords:
            return self.INTENT_ACTIVATE, None
        
        # Check for exit
        if command in self.exit_keywords:
            return self.INTENT_EXIT, None
        
        # Check for action commands
        for action in self.action_keywords:
            if command.startswith(action + " ") or command == action:
                # Extract target (everything after the action keyword)
                target = command[len(action):].strip()
                
                if not target:
                    return self.INTENT_UNKNOWN, None
                
                # Check for "open X in Y" pattern (e.g., "open youtube in edge")
                # This allows direct browser specification without chaining
                if " in " in target:
                    parts = target.split(" in ", 1)
                    if len(parts) == 2:
                        website = parts[0].strip()
                        browser = parts[1].strip()
                        # Return both as a tuple string "website|browser"
                        return self.INTENT_OPEN_IN_BROWSER, f"{website}|{browser}"
                
                # Determine type of target
                return self._classify_target(target)
        
        # If no action keyword but looks like a target, try to classify
        return self._classify_target(command)
    
    def _classify_target(self, target: str) -> Tuple[str, str]:
        """
        Classify what type of target the user wants to access
        
        Args:
            target: The extracted target (app name, path, URL, etc.)
            
        Returns:
            Tuple of (intent_type, target)
        """
        # Check if it's a URL or website
        if self._is_website(target):
            return self.INTENT_OPEN_WEBSITE, target
        
        # Check if it's a file path (contains extension or path separators)
        if self._is_file_path(target):
            return self.INTENT_OPEN_FILE, target
        
        # Check if it's a common directory keyword
        if any(keyword in target for keyword in self.directory_keywords):
            return self.INTENT_OPEN_FILE, target
        
        # Check if it looks like a path (contains \ or /)
        if "\\" in target or "/" in target or ":" in target:
            return self.INTENT_OPEN_FILE, target
        
        # Default to OPEN_TARGET (ambiguous - could be file/folder/app)
        # Let the engine try multiple resolution strategies
        return self.INTENT_OPEN_TARGET, target
    
    def _is_website(self, target: str) -> bool:
        """Check if target looks like a website/URL"""
        # Direct URL patterns
        if self.url_pattern.search(target):
            return True
        
        # Common website keywords
        website_keywords = [
            "youtube", "google", "facebook", "twitter", "instagram", "github",
            "reddit", "amazon", "netflix", "spotify", "linkedin", "wikipedia"
        ]
        
        for keyword in website_keywords:
            if keyword in target and "." not in target:
                # e.g., "youtube" without extension = website
                return True
        
        return False
    
    def _is_file_path(self, target: str) -> bool:
        """Check if target looks like a file path"""
        # Check for file extensions
        for ext in self.file_extensions:
            if target.endswith(ext):
                return True
        
        # Check for path-like structures
        if any(char in target for char in ["\\", "/", ":"]):
            return True
        
        return False
