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
    INTENT_CLOSE = "CLOSE"
    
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
        
        # Check for contextual actions (for command chaining)
        # These are actions that typically follow an "open" command
        if "create new file" in command or "new file" in command:
            return self.INTENT_CREATE_NEW_FILE, None
        
        if "new document" in command:
            return self.INTENT_CREATE_NEW_FILE, None
        
        if "new tab" in command:
            return self.INTENT_NEW_TAB, None
        
        if command == "close" or command == "close it":
            return self.INTENT_CLOSE, None
        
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
