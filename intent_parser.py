"""
Intent Parser for ARC Desktop Chatbot - Milestone 1A
Handles natural language understanding and structured Intent extraction.
"""

import re
from typing import Dict, Tuple, Optional
from models import Intent


class IntentParser:
    """Parse user commands and extract structured Intent objects"""
    
    # Intent types (String constants preserved for backward compatibility)
    INTENT_ACTIVATE = "ACTIVATE"
    INTENT_EXIT = "EXIT"
    INTENT_OPEN_TARGET = "OPEN_TARGET"  # Ambiguous target - could be file/folder/app
    INTENT_OPEN_APP = "OPEN_APP"
    INTENT_OPEN_FILE = "OPEN_FILE"
    INTENT_OPEN_WEBSITE = "OPEN_WEBSITE"
    
    # Contextual intents
    INTENT_CREATE_NEW_FILE = "CREATE_NEW_FILE"
    INTENT_NEW_TAB = "NEW_TAB"
    INTENT_CLOSE = "CLOSE"
    INTENT_CLOSE_APP = "CLOSE_APP"
    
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
        
        # Known web browsers for "in <browser>" classification
        self.known_browsers = [
            "chrome", "google chrome", "edge", "microsoft edge", "firefox", 
            "mozilla firefox", "brave", "brave browser", "opera", "browser"
        ]
        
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

    def parse(self, command: str) -> Intent:
        """
        Parse a command and return a structured Intent object.
        
        Args:
            command: Raw user input string
            
        Returns:
            Structured Intent instance
        """
        raw_cmd = command or ""
        if not raw_cmd.strip():
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        
        normalized = raw_cmd.strip().lower()
        
        # Check if command starts with an action keyword ("open", "launch", etc.)
        starts_with_action = any(normalized.startswith(action + " ") for action in self.action_keywords)
        
        # Terminal / contextual actions (only checked if not starting with action keyword)
        if not starts_with_action:
            if "create new file" in normalized or "new file" in normalized or "new document" in normalized:
                return Intent(
                    goal=self.INTENT_CREATE_NEW_FILE,
                    entities={"item": "new file"},
                    required_actions=["create_file_prepare"],
                    raw_command=raw_cmd
                )
            
            if "save file" in normalized or "save document" in normalized or normalized in ["save", "save it"]:
                return Intent(
                    goal=self.INTENT_SAVE_FILE,
                    entities={"item": "file"},
                    required_actions=["shortcut"],
                    raw_command=raw_cmd
                )
            
            if "minimize" in normalized:
                return Intent(goal=self.INTENT_MINIMIZE, raw_command=raw_cmd)
            if "maximize" in normalized or "fullscreen" in normalized:
                return Intent(goal=self.INTENT_MAXIMIZE, raw_command=raw_cmd)
            if normalized in ["close", "close it", "close window"]:
                target_str = "it" if "it" in normalized else ("window" if "window" in normalized else None)
                entities_dict = {"target": target_str} if target_str else {}
                return Intent(goal=self.INTENT_CLOSE, entities=entities_dict, raw_command=raw_cmd)
            if normalized in ["copy", "copy this"]:
                return Intent(goal=self.INTENT_COPY, raw_command=raw_cmd)
            if normalized in ["paste", "paste here"]:
                return Intent(goal=self.INTENT_PASTE, raw_command=raw_cmd)
            if normalized == "undo":
                return Intent(goal=self.INTENT_UNDO, raw_command=raw_cmd)
            if normalized == "redo":
                return Intent(goal=self.INTENT_REDO, raw_command=raw_cmd)
            if "new tab" in normalized:
                return Intent(goal=self.INTENT_NEW_TAB, raw_command=raw_cmd)
            if "close tab" in normalized:
                return Intent(goal=self.INTENT_CLOSE_TAB, raw_command=raw_cmd)

        # Check for "close <app_name>" pattern (e.g. "close chrome", "close word")
        if normalized.startswith("close "):
            app_name = normalized[6:].strip()
            if app_name:
                return Intent(
                    goal=self.INTENT_CLOSE_APP,
                    entities={"target_app": app_name, "target": app_name},
                    required_actions=["app_close"],
                    raw_command=raw_cmd
                )

        # Check for activation
        if normalized in self.activate_keywords:
            return Intent(goal=self.INTENT_ACTIVATE, raw_command=raw_cmd)
        
        # Check for exit
        if normalized in self.exit_keywords:
            return Intent(goal=self.INTENT_EXIT, raw_command=raw_cmd)

        # Check for action commands ("open X", "launch Y")
        for action in self.action_keywords:
            if normalized.startswith(action + " ") or normalized == action:
                target = normalized[len(action):].strip()
                if not target:
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                
                # Handle "open X in Y" pattern with strict semantic browser check
                if " in " in target:
                    parts = target.split(" in ", 1)
                    left_part = parts[0].strip()
                    right_part = parts[1].strip()
                    
                    # SEMANTIC PARSER FIX: Check if right_part is a known browser
                    if right_part in self.known_browsers:
                        return Intent(
                            goal=self.INTENT_OPEN_IN_BROWSER,
                            entities={
                                "website": left_part,
                                "browser": right_part,
                                "target": f"{left_part}|{right_part}"
                            },
                            constraints={"browser_target": True},
                            required_actions=["web_open"],
                            raw_command=raw_cmd
                        )
                    else:
                        # Right part is an application (e.g. "word", "notepad")
                        # E.g., "open new file in word"
                        is_creation = any(term in left_part for term in ["new file", "new document", "create file"])
                        goal_type = self.INTENT_CREATE_NEW_FILE if is_creation else self.INTENT_OPEN_TARGET
                        
                        return Intent(
                            goal=goal_type,
                            entities={
                                "item": left_part,
                                "target_app": right_part,
                                "target": right_part
                            },
                            constraints={"browser_target": False},
                            context={"app": right_part},
                            required_actions=["create_file_prepare"] if is_creation else ["app_launch"],
                            raw_command=raw_cmd
                        )
                
                return self._classify_target_intent(target, raw_cmd)

        return self._classify_target_intent(normalized, raw_cmd)

    def _classify_target_intent(self, target: str, raw_cmd: str) -> Intent:
        """Classify target string into a structured Intent object"""
        if self._is_website(target):
            return Intent(
                goal=self.INTENT_OPEN_WEBSITE,
                entities={"target": target, "website": target},
                constraints={"browser_target": True},
                required_actions=["web_open"],
                raw_command=raw_cmd
            )
        
        if self._is_file_path(target) or any(k in target for k in self.directory_keywords) or any(c in target for c in ["\\", "/", ":"]):
            return Intent(
                goal=self.INTENT_OPEN_FILE,
                entities={"target": target, "path_ref": target},
                constraints={"browser_target": False},
                required_actions=["file_open"],
                raw_command=raw_cmd
            )
        
        # Default to OPEN_TARGET (ambiguous: file/folder/app)
        return Intent(
            goal=self.INTENT_OPEN_TARGET,
            entities={"target": target},
            constraints={"browser_target": False},
            required_actions=["open_target_resolution"],
            raw_command=raw_cmd
        )

    def _is_website(self, target: str) -> bool:
        """Check if target looks like a website or URL"""
        if self.url_pattern.search(target):
            return True
        
        website_keywords = [
            "youtube", "google", "facebook", "twitter", "instagram", "github",
            "reddit", "amazon", "netflix", "spotify", "linkedin", "wikipedia"
        ]
        
        for keyword in website_keywords:
            if keyword in target and "." not in target:
                return True
        return False

    def _is_file_path(self, target: str) -> bool:
        """Check if target looks like a file path"""
        for ext in self.file_extensions:
            if target.endswith(ext):
                return True
        if any(char in target for char in ["\\", "/", ":"]):
            return True
        return False
