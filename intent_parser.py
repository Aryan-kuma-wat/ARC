"""
Intent Parser for ARC Desktop Chatbot - Milestone 1A
Handles natural language understanding and structured Intent extraction.
"""

import re
from typing import Dict, Tuple, Optional
from models import Intent
from file_command_parser import parse_file_command
from web_command_parser import parse_search_command
from web_resolver import ends_with_web_address
from actions import (
    is_positional_or_relational_window_target,
    is_raw_numeric_window_target,
    is_tab_close_command,
    is_tab_reference_text,
)

_OPEN_IN_EDITOR = re.compile(
    r'open\s+(?:(?:the|my)\s+)?(?:folder\s+)?(?:"(?P<quoted>[^"]+)"|(?P<plain>[^"]+?))\s+(?:folder\s+)?in\s+'
    r'(?P<app>vs\s?code|visual\s+studio\s+code)', re.IGNORECASE)
_OPEN_QUOTED_PATH = re.compile(r'open\s+"((?:[a-z]:[\\/]|/)[^"]+)"', re.IGNORECASE)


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
    
    # Gate 5D / M6.3 desktop window management intents (require explicit target)
    INTENT_FOCUS_WINDOW = "FOCUS_WINDOW"
    INTENT_MINIMIZE_WINDOW = "MINIMIZE_WINDOW"
    INTENT_MAXIMIZE_WINDOW = "MAXIMIZE_WINDOW"
    INTENT_RESTORE_WINDOW = "RESTORE_WINDOW"
    INTENT_CLOSE_WINDOW = "CLOSE_WINDOW"
    INTENT_MOVE_WINDOW = "MOVE_WINDOW"
    INTENT_RESIZE_WINDOW = "RESIZE_WINDOW"

    # M11 file and folder intents (grammar in file_command_parser)
    INTENT_CREATE_FOLDER = "CREATE_FOLDER"
    INTENT_MOVE_FILE = "MOVE_FILE"
    INTENT_COPY_FILE = "COPY_FILE"
    INTENT_RENAME_FILE = "RENAME_FILE"

    # M12 web search intent (grammar in web_command_parser)
    INTENT_WEB_SEARCH = "WEB_SEARCH"

    # Direct browser specification (e.g., "open youtube in edge")
    INTENT_OPEN_IN_BROWSER = "OPEN_IN_BROWSER"
    
    # Unsupported negated command intent
    INTENT_NEGATED = "NEGATED"

    INTENT_UNKNOWN = "UNKNOWN"

    ALL_RECOGNIZED_INTENTS = (
        INTENT_ACTIVATE,
        INTENT_EXIT,
        INTENT_OPEN_TARGET,
        INTENT_OPEN_APP,
        INTENT_OPEN_FILE,
        INTENT_OPEN_WEBSITE,
        INTENT_OPEN_IN_BROWSER,
        INTENT_CREATE_NEW_FILE,
        INTENT_CLOSE,
        INTENT_CLOSE_APP,
        INTENT_CLOSE_TAB,
        INTENT_FOCUS_WINDOW,
        INTENT_MINIMIZE_WINDOW,
        INTENT_MAXIMIZE_WINDOW,
        INTENT_RESTORE_WINDOW,
        INTENT_CLOSE_WINDOW,
        INTENT_MOVE_WINDOW,
        INTENT_RESIZE_WINDOW,
        INTENT_CREATE_FOLDER,
        INTENT_MOVE_FILE,
        INTENT_COPY_FILE,
        INTENT_RENAME_FILE,
        INTENT_WEB_SEARCH,
        INTENT_NEW_TAB,
        INTENT_SAVE_FILE,
        INTENT_MINIMIZE,
        INTENT_MAXIMIZE,
        INTENT_COPY,
        INTENT_PASTE,
        INTENT_UNDO,
        INTENT_REDO,
        INTENT_NEGATED,
        INTENT_UNKNOWN,
    )

    @classmethod
    def get_all_intent_goals(cls) -> Tuple[str, ...]:
        """Return every intent goal constant emitted by IntentParser."""
        return cls.ALL_RECOGNIZED_INTENTS

    # Site names this parser reads as a website by itself
    SITE_NAMES = (
        "youtube", "google", "facebook", "twitter", "instagram", "github",
        "reddit", "amazon", "netflix", "spotify", "linkedin", "wikipedia",
    )

    def __init__(self):
        # Unsupported negation detection pattern (direct and indirect)
        self.negation_pattern = re.compile(
            r'^(?:please\s+)?(?:do\s+not|don[\'’]?t|never|cannot|can[\'’]?t|avoid|refrain\s+from|no|not)\b|'
            r'\b(?:do\s+not|don[\'’]?t|never|cannot|can[\'’]?t|wouldn[\'’]?t|shouldn[\'’]?t|doesn[\'’]?t|does\s+not|did\s+not|didn[\'’]?t)\s+(?:want|need|wish|like|prefer|think|ask|asked|tell|told|request|requested|order|ordered|instruct|instructed)\b|'
            r'\b(?:do\s+not|don[\'’]?t|never|cannot|can[\'’]?t|wouldn[\'’]?t|shouldn[\'’]?t|doesn[\'’]?t|does\s+not|did\s+not|didn[\'’]?t)\s+(?:open|launch|start|run|show|close|stop|terminate|kill|quit|exit|shut\s*down)\b|'
            r'\b(?:would\s+rather|prefer)\s+(?:you\s+|that\s+you\s+)?not\b|'
            r'\b(?:should|must|ought\s+to|would|could)\s+not\b|'
            r'\b(?:shouldn[\'’]?t|mustn[\'’]?t|wouldn[\'’]?t|couldn[\'’]?t)\b|'
            r'\b(?:is\s+not|isn[\'’]?t|are\s+not|aren[\'’]?t|was\s+not|wasn[\'’]?t|were\s+not|weren[\'’]?t)\s+(?:supposed|meant|expected|intended)\s+to\b|'
            r'\b(?:not\s+supposed\s+to|not\s+meant\s+to|not\s+expected\s+to|not\s+intended\s+to)\b|'
            r'\b(?:not\s+to\s+|to\s+not\s+)(?:open|launch|start|run|show|close|stop|terminate|kill|quit|exit|shut\s*down)\b|'
            r'\bnot\s+(?:to\s+)?(?:open|launch|start|run|show|close|stop|terminate|kill|quit|exit|shut\s*down|be\s+opened|be\s+closed)\b|'
            r'\bnot\s+[a-zA-Z0-9_.\- ]+\s+(?:opened|launched|started|running|closed|stopped|terminated|killed)\b|'
            r'\b(?:avoid|refrain\s+from)\s+(?:launching|opening|starting|running|closing|stopping)\b|'
            r'\b(?:prevent|keep)\s+[a-zA-Z0-9_.\- ]+\s+from\s+(?:opening|launching|starting|running|closing)\b|'
            r'\bkeep\s+[a-zA-Z0-9_.\- ]+\s+(?:closed|stopped)\b|'
            r'\b(?:remain|stay)\s+(?:closed|stopped|shut)\b|'
            r'\b(?:must|should|ought\s+to|needs?\s+to|has\s+to|have\s+to)\s+(?:remain|stay|be\s+kept)\s+(?:closed|stopped|shut|terminated)\b|'
            r'\b(?:must|should|ought\s+to|would|could|can)\s+not\s+be\s+(?:opened|launched|started|run)\b|'
            r'\b(?:is|are|was|were)\s+(?:[a-zA-Z]+\s+)?(?:not\s+(?:[a-zA-Z]+\s+)?(?:allowed|permitted|acceptable)|forbidden|prohibited|disallowed)\b|'
            r'\b(?:strictly|completely|totally|entirely|expressly|explicitly)\s+(?:forbidden|prohibited|disallowed|not\s+allowed)\b|'
            r'\b(?:forbid|forbids|prohibit|prohibits|disallow|disallows)\b|'
            r'\bstop\s+(?:yourself\s+from\s+|from\s+)(?:opening|launching|starting|running)\b|'
            r'\b(?:make\s+sure|ensure)\s+[a-zA-Z0-9_.\- ]+\s+(?:does\s+not|doesn[\'’]?t|is\s+not|isn[\'’]?t)\s+(?:open|launch|start|run|close|opened|launched|started|running|closed)\b',
            re.IGNORECASE
        )

        # Activation keywords
        self.activate_keywords = ["start", "activate", "begin", "wake", "online"]

        # Exit keywords
        self.exit_keywords = ["exit", "quit", "shutdown", "stop", "close", "bye", "goodbye"]

        # Action keywords (Open family)
        self.action_keywords = ["open", "launch", "start", "run", "execute", "show", "goto", "go to", "visit"]

        # Close action keywords (Close family)
        self.close_action_keywords = ["shut down", "shutdown", "close", "stop", "terminate", "kill", "quit", "exit"]
        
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
        s = raw_cmd.strip()
        if not s:
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject punctuation-only commands deterministically
        if not any(c.isalnum() for c in s):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        normalized = s.rstrip(".,;!? \t").lower()

        # "open C:\\projects\\arc in vs code" (M46)
        in_editor = _OPEN_IN_EDITOR.fullmatch(s.rstrip(".! \t"))
        if in_editor:
            return Intent(goal=self.INTENT_OPEN_APP,
                          entities={"target_app": in_editor["app"].lower(), "folder": in_editor["quoted"] or in_editor["plain"]},
                          required_actions=["app_open"], raw_command=raw_cmd)

        # An exact path in quotes names one file or folder, whatever words are in it (M45)
        quoted_path = _OPEN_QUOTED_PATH.fullmatch(s)
        if quoted_path:
            path = quoted_path.group(1)
            return Intent(goal=self.INTENT_OPEN_FILE, entities={"target": path, "path_ref": path},
                          constraints={"browser_target": False}, required_actions=["file_open"], raw_command=raw_cmd)

        # 1. Deterministic unsupported negation detection (Fail-closed)
        if self.negation_pattern.search(normalized):
            return Intent(
                goal=self.INTENT_NEGATED,
                entities={},
                constraints={},
                context={},
                confidence=1.0,
                required_actions=[],
                raw_command=raw_cmd
            )

        # Reject embedded newlines
        if re.search(r'[\r\n]', s):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject unbalanced delimiters
        if s.count('(') != s.count(')'):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        if s.count('[') != s.count(']'):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        if s.count('{') != s.count('}'):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        if s.count('"') % 2 != 0:
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        is_single_tab_close = (
            self._is_tab_close_phrase(normalized) or is_tab_close_command(normalized)
        )

        # Reject ambiguous comma-spliced action clauses
        if not is_single_tab_close and re.search(r',\s*(?:open|launch|start|run|close|stop|terminate|kill|quit|exit|show|goto|go\s+to|visit|create|save|minimize|maximize|copy|paste|undo|redo)\b', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject commas not followed by a recognized connector
        if not is_single_tab_close and re.search(r',\s*(?!(?:and|then|after\s+that|followed\s+by)\b)[^\s,]', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject connector followed by comma
        if re.search(r'\b(?:and|then|after\s+that|followed\s+by)\s*,', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject quoted trailing targets without connector
        if re.search(r'\b(?:open|launch|start|run|close|stop|terminate|kill)\s+(?!in\b|with\b|as\b)[a-zA-Z0-9_-]+\s+[\'"][a-zA-Z0-9_\-\. ]+[\'"]', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        if re.search(r'[\'"][a-zA-Z0-9_\-\. ]+[\'"]\s+[\'"][a-zA-Z0-9_\-\. ]+[\'"]', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject malformed trailing delimiters, operators, or punctuation
        if re.search(r'[^a-zA-Z0-9.\?!\"\'\s]$', s) and not ends_with_web_address(s):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        if re.search(r'(\.\.\.+|\?\?+|!!+)$', s):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject internal unsupported delimiters (e.g. ';', '|', '&&', '>', '<')
        if re.search(r'[;|><]|\&\&', s):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Reject leading, trailing, or repeated connectors
        if re.match(r'^(?:and|then|after\s+that|followed\s+by)\b', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        if re.search(r'\b(?:and|then|after\s+that|followed\s+by)$', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        if re.search(r'\b(?:and\s+and|then\s+then|and\s+then|then\s+and|(?:and|then|after\s+that|followed\s+by)\s+(?:and|then|followed\s+by))\b', normalized):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # M11: create folder, move, copy and rename. Before the looser "new file" checks below.
        file_intent = parse_file_command(raw_cmd)
        if file_intent is not None:
            return file_intent

        # M12: web search. Before the site keywords below, which would read "google rust" as a site name.
        search_intent = parse_search_command(raw_cmd)
        if search_intent is not None:
            return search_intent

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

            if self._is_tab_close_phrase(normalized) or is_tab_close_command(normalized):
                return Intent(goal=self.INTENT_CLOSE_TAB, raw_command=raw_cmd)

            # Targeted Window Management Grammars (M6.3 / M6.3.2 / M6.3.20): preserve bare/targetless rejections
            raw_clean = s.rstrip(".,;!? \t")
            window_intent = self._parse_window_intent(normalized, raw_cmd, raw_clean=raw_clean)
            if window_intent is not None:
                return window_intent

            contextual_close_window_targets = {
                "close this window": "this window",
                "close that window": "that window",
                "close active window": "active window",
                "close the active window": "active window",
                "close current window": "current window",
                "close the current window": "current window",
                "close last opened window": "last opened window",
                "close the last opened window": "last opened window",
            }
            if normalized in contextual_close_window_targets:
                return Intent(
                    goal=self.INTENT_CLOSE_WINDOW,
                    entities={"target": contextual_close_window_targets[normalized]},
                    required_actions=["window_close"],
                    raw_command=raw_cmd,
                )

            if normalized in [
                "close", "close it", "close window", "close the window",
                "stop", "stop it", "terminate", "kill",
                "shut down", "shutdown", "shut it down", "shut that down", "shut this down", "shut down it"
            ]:
                if "it" in normalized or "shut" in normalized:
                    target_str = "it"
                elif "window" in normalized:
                    target_str = "window"
                else:
                    target_str = None
                if normalized in ["shut down", "shutdown"]:
                    target_str = None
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

        # Fail closed on indefinite placeholder close without concrete target
        if normalized == "close a window":
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # Window close patterns with explicit window target (e.g. "close window notepad", "close notepad window", "close Window 10", 'close the window titled "..."')
        if normalized not in ("close window", "close the window", "close that window", "close this window", "close a window"):
            raw_clean = s.rstrip(".,;!? \t")
            m_close_explicit_title = re.match(
                r"^close\s+((?:the\s+)?window\s+(?:titled|named)\s+.+)$",
                re.sub(r"\s+", " ", raw_clean).strip(),
                re.IGNORECASE,
            )
            if m_close_explicit_title:
                matched_titled, explicit_title = self._extract_explicit_titled_target(m_close_explicit_title.group(1))
                if matched_titled:
                    if not explicit_title:
                        return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                    return Intent(
                        goal=self.INTENT_CLOSE_WINDOW,
                        entities={"target": explicit_title},
                        required_actions=["window_close"],
                        raw_command=raw_cmd,
                        match_mode="title",
                    )

            collapsed = re.sub(r"\s+", " ", normalized).strip()
            m_close_prefix = re.match(r"^close\s+(window\s+.+)$", collapsed)
            m_close_the_prefix = re.match(r"^close\s+the\s+(window\s+.+)$", collapsed)
            m_close_suffix = re.match(r"^close\s+(.+?\s+window)$", collapsed)
            raw_close_target = None
            if m_close_prefix:
                raw_close_target = m_close_prefix.group(1)
            elif m_close_the_prefix:
                raw_close_target = m_close_the_prefix.group(1)
            elif m_close_suffix:
                raw_close_target = m_close_suffix.group(1)
            if raw_close_target is not None:
                if is_raw_numeric_window_target(raw_close_target):
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                if is_tab_reference_text(raw_close_target):
                    return Intent(goal=self.INTENT_CLOSE_TAB, raw_command=raw_cmd)
                win_target, win_mode = self._clean_window_target_with_mode(raw_close_target)
                if not win_target:
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                if win_target != "it":
                    return Intent(
                        goal=self.INTENT_CLOSE_WINDOW,
                        entities={"target": win_target},
                        required_actions=["window_close"],
                        raw_command=raw_cmd,
                        match_mode=win_mode,
                    )

        # Check for split particle close pattern (e.g. "shut it down", "shut calculator down")
        collapsed_norm = re.sub(r"\s+", " ", normalized).strip()
        shut_down_match = re.match(r"^shut\s+(.+?)\s+down$", collapsed_norm)
        if shut_down_match:
            app_name = shut_down_match.group(1).strip()
            if (
                self._is_tab_reference(app_name)
                or is_tab_reference_text(app_name)
                or (" - " not in app_name and re.search(r"\btabs?\b", app_name.lower()))
            ):
                return Intent(goal=self.INTENT_CLOSE_TAB, raw_command=raw_cmd)
            if app_name in ["", "it", "that", "this", "window", "the window", "this window", "that window", "the app"]:
                target_str = "it" if "it" in app_name else (app_name if app_name in ("this window", "that window") else ("that" if "that" in app_name else "window"))
                return Intent(
                    goal=self.INTENT_CLOSE,
                    entities={"target": target_str},
                    required_actions=["window_close"],
                    raw_command=raw_cmd
                )
            if app_name:
                if (
                    app_name.strip().isdigit()
                    or is_raw_numeric_window_target(app_name)
                    or is_positional_or_relational_window_target(app_name)
                ):
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                return Intent(
                    goal=self.INTENT_CLOSE_APP,
                    entities={"target_app": app_name, "target": app_name},
                    required_actions=["app_close"],
                    raw_command=raw_cmd
                )

        # Check for close application patterns (e.g. "close chrome", "stop notepad", "terminate calc", "kill word", "shut down calculator")
        for c_verb in self.close_action_keywords:
            if collapsed_norm.startswith(c_verb + " "):
                app_name = collapsed_norm[len(c_verb):].strip()
                if (
                    self._is_tab_reference(app_name)
                    or is_tab_reference_text(app_name)
                    or (" - " not in app_name and re.search(r"\btabs?\b", app_name.lower()))
                ):
                    return Intent(goal=self.INTENT_CLOSE_TAB, raw_command=raw_cmd)
                if app_name in ["", "it", "that", "this", "window", "the window", "this window", "that window", "the app"]:
                    if "it" in app_name:
                        target_str = "it"
                    elif app_name in ("this window", "that window", "this", "that"):
                        target_str = app_name
                    else:
                        target_str = "window"
                    return Intent(
                        goal=self.INTENT_CLOSE,
                        entities={"target": target_str},
                        required_actions=["window_close"],
                        raw_command=raw_cmd
                    )
                if app_name:
                    if (
                        app_name.strip().isdigit()
                        or is_raw_numeric_window_target(app_name)
                        or is_positional_or_relational_window_target(app_name)
                    ):
                        return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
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
                target = normalized[len(action):].strip().rstrip(",;!?")
                if not target:
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                
                # Handle "open X in Y" pattern with strict semantic browser check
                if " in " in target:
                    parts = target.split(" in ", 1)
                    left_part = parts[0].strip()
                    right_part = parts[1].strip()
                    
                    # SEMANTIC PARSER FIX: Check if right_part is a known browser
                    if right_part in self.known_browsers:
                        left_part = self._address_as_typed(left_part, raw_cmd)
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
                    if any(term in left_part for term in ["new file", "new document", "create file"]):
                        # Right part is an application, e.g. "open new file in word"
                        return Intent(
                            goal=self.INTENT_CREATE_NEW_FILE,
                            entities={
                                "item": left_part,
                                "target_app": right_part,
                                "target": right_part
                            },
                            constraints={"browser_target": False},
                            context={"app": right_part},
                            required_actions=["create_file_prepare"],
                            raw_command=raw_cmd
                        )
                    # M9.2.1: ARC cannot open a file inside a named folder or app yet. Keep the whole
                    # phrase as the target so it is rejected, never open only Y and drop X.
                
                return self._classify_target_intent(target, raw_cmd)

        # Safeguard: Shutdown expressions must never be interpreted as app-opening commands
        if normalized.startswith(("shut ", "shutdown")):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        return self._classify_target_intent(normalized, raw_cmd)

    _NL_BROWSER_NOUNS = (
        r"(?:google\s+chrome|chrome|microsoft\s+edge|ms\s+edge|edge|"
        r"mozilla\s+firefox|firefox|brave\s+browser|brave|opera|safari|vivaldi|"
        r"arc\s+browser|arc|comet\s+browser|browser|"
        r"(?:(?:this|that|the|my|active|current|focused|foreground|same)\s+)?windows?)"
    )
    _NL_TAB_CLAUSE_RE = re.compile(
        r"^(?:(?:please|kindly)\s+)?"
        r"(?:(?:in|on|from|inside|of|for|within)\s+(?:the\s+|my\s+)?"
        r"(?:google\s+chrome|chrome|microsoft\s+edge|ms\s+edge|edge|mozilla\s+firefox|firefox|brave\s+browser|brave|opera|safari|vivaldi|arc\s+browser|arc|browser|(?:(?:this|that|the|active|current)\s+)?windows?),?\s+)?"
        r"(?:close|shut\s+down|shutdown|shut|stop|terminate|kill|quit)\s+(.+)$"
    )
    _NL_TAB_OWNER_WORDS = frozenset({
        "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
        "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
        "window", "windows", "tab", "tabs", "one",
    })
    _NL_TAB_VOCAB = frozenset({
        "tab", "tabs", "the", "a", "an", "this", "that", "my", "our", "your",
        "all", "every", "each", "any", "another", "other", "both", "these",
        "those", "one", "ones", "it", "me", "here", "there", "currently",
        "presently", "still",
        "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
        "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
        "window", "windows",
        "current", "active", "present", "focused", "foreground", "previous", "prev",
        "last", "open", "opened", "new", "next", "pinned", "unpinned", "duplicate",
        "duplicated", "selected", "highlighted", "remaining", "corresponding",
        "matching", "cloned", "main", "primary", "inactive", "background",
        "incognito", "private", "blank", "empty", "recent", "muted", "audible",
        "left", "right", "leftmost", "rightmost", "middle", "center", "centre",
        "front", "back", "end", "far", "immediate", "immediately", "direct",
        "directly", "just", "very", "hand", "side", "adjacent", "neighboring",
        "neighbouring", "beside", "near", "by", "around", "to", "on", "at", "from",
        "of", "in", "for", "within", "inside", "before", "after", "relative",
        "first", "second", "third", "fourth", "fifth", "sixth", "seventh",
        "eighth", "ninth", "tenth", "penultimate",
    })

    @classmethod
    def _is_tab_reference(cls, text: str) -> bool:
        """Independent IntentParser semantic recognizer for tab noun phrases (defense-in-depth)."""
        if not isinstance(text, str):
            return False
        s = re.sub(r"\s+", " ", text.strip()).rstrip(".,;!? \t").lower().replace("\u2019", "'")
        if not s or " - " in s or not re.search(r"\btabs?\b", s):
            return False
        prev = None
        while s != prev:
            prev = s
            s = re.sub(r"(?:,\s*|\s+)(?:right\s+now|now|please|immediately|quickly|already|pls|plz)$", "", s).strip(" ,.;!?\t")
            s = re.sub(
                r"\s+(?:(?:that|which)\s+(?:is|are|was|were)(?:\s+(?:currently|now|still|presently))?\s+"
                r"(?:open|active|focused|selected|current|running|showing|visible|pinned|duplicated)|"
                r"(?:that's|which's)\s+(?:(?:currently|now)\s+)?(?:open|active|focused|selected|current|running|showing|visible|pinned|duplicated)|"
                r"(?:currently|presently)\s+(?:open|active|focused|selected))\b",
                "",
                s,
            ).strip(" ,.;!?\t")
            s = re.sub(
                rf"^(?:in|on|of|from|inside|for|within)\s+(?:the\s+|my\s+)?{cls._NL_BROWSER_NOUNS},?\s+(.+)$",
                r"\1",
                s,
            ).strip()
        s = re.sub(
            r"\b([a-z0-9]+)(?:'s|s')\b",
            lambda m: m.group(1) if m.group(1) in cls._NL_TAB_OWNER_WORDS else m.group(0),
            s,
        )
        s = re.sub(r"[,.;!?-]", " ", s)
        tokens = [t for t in s.split() if t]
        if not tokens or ("tab" not in tokens and "tabs" not in tokens):
            return False
        return all(t in cls._NL_TAB_VOCAB or bool(re.match(r"^(?:#?\d+|\d+(?:st|nd|rd|th))$", t)) for t in tokens)

    @classmethod
    def _is_tab_close_phrase(cls, normalized: str) -> bool:
        """Independent IntentParser grammar check for tab-close phrases before generic close rules."""
        s = re.sub(r"\s+", " ", normalized.strip()).rstrip(".,;!? \t").lower().replace("\u2019", "'")
        if not s:
            return False
        s = re.sub(r"(?:,\s*|\s+)(?:right\s+now|now|please|immediately|quickly|already|pls|plz)$", "", s).strip(" ,")
        m_shut = re.match(r"^(?:(?:please|kindly)\s+)?shut\s+(.+?)\s+down$", s)
        if m_shut:
            cand = re.sub(
                rf"^(?:in|on|of|from|inside|for|within)\s+(?:the\s+|my\s+)?{cls._NL_BROWSER_NOUNS},?\s+",
                "",
                m_shut.group(1).strip(),
            ).strip(" ,")
            if cls._is_tab_reference(cand):
                return True
        m_cmd = cls._NL_TAB_CLAUSE_RE.match(s)
        if m_cmd:
            cand = re.sub(
                rf"^(?:in|on|of|from|inside|for|within)\s+(?:the\s+|my\s+)?{cls._NL_BROWSER_NOUNS},?\s+",
                "",
                m_cmd.group(1).strip(),
            ).strip(" ,")
            if cls._is_tab_reference(cand):
                return True
        return False

    @classmethod
    def _extract_explicit_titled_target(cls, raw_clause: str) -> Tuple[bool, str]:
        """
        Recognize explicit `(the )?window (titled|named) <title>` syntax.
        Returns (matched_explicit_grammar, cleaned_title_or_empty_if_rejected).
        """
        if not isinstance(raw_clause, str):
            return False, ""
        clause = re.sub(r"\s+", " ", raw_clause.strip())
        m = re.match(r"^(?:the\s+)?window\s+(?:titled|named)\s+(.+)$", clause, re.IGNORECASE)
        if not m:
            return False, ""
        inner = m.group(1).strip()
        if len(inner) >= 2 and ((inner[0] == '"' and inner[-1] == '"') or (inner[0] == "'" and inner[-1] == "'")):
            inner = inner[1:-1].strip()
        inner = re.sub(r"\s+", " ", inner).strip()
        generic_placeholders = {
            "", "window", "a window", "an window", "the window",
            "this window", "that window",
            "a", "an", "the", "this", "that",
        }
        if (
            not inner
            or inner.lower() in generic_placeholders
            or is_positional_or_relational_window_target(inner)
            or inner.isdigit()
            or is_raw_numeric_window_target(inner)
            or is_tab_reference_text(inner)
            or cls._is_tab_reference(inner)
        ):
            return True, ""
        return True, inner

    @classmethod
    def _clean_window_target_with_mode(cls, raw_target: str, raw_original: Optional[str] = None) -> Tuple[str, str]:
        """Normalize a window target and return (target, match_mode) where match_mode is 'process' or 'title'."""
        if raw_original is not None:
            matched_titled, explicit_title = cls._extract_explicit_titled_target(raw_original)
            if matched_titled:
                return explicit_title, "title"
        matched_titled, explicit_title = cls._extract_explicit_titled_target(raw_target)
        if matched_titled:
            return explicit_title, "title"

        t = cls._clean_window_target(raw_target)
        if not t:
            return "", "process"
        if re.match(r"^window\s+#?\d+(?:\s+-\s+.+)?$", t, re.IGNORECASE):
            return t, "title"
        return t, "process"

    @staticmethod
    def _clean_window_target(raw_target: str) -> str:
        """Normalize an extracted window target phrase and reject generic placeholders before stripping."""
        t = re.sub(r"\s+", " ", (raw_target or "").strip())
        t_low = t.lower()
        generic_placeholders = {
            "", "window", "a window", "an window", "the window",
            "this window", "that window",
            "a", "an", "the", "this", "that",
        }
        if t_low in generic_placeholders or is_positional_or_relational_window_target(t):
            return ""

        if t.lower().startswith("the "):
            t = t[4:].strip()
            if t.lower() in generic_placeholders or is_positional_or_relational_window_target(t):
                return ""

        # Preserve contextual qualifiers like "active window", "last opened window"
        contextual_window_prefixes = {
            "active", "current", "last",
            "last opened", "previously opened", "just opened",
        }
        if t.lower().endswith(" window"):
            stem = t[:-7].strip()
            if stem.lower() in generic_placeholders or is_positional_or_relational_window_target(stem):
                return ""
            if stem.lower() not in contextual_window_prefixes:
                t = stem

        # Strip leading "window " ONLY when not introducing a numbered window title (e.g. "Window 10", "Window 2 - Notepad")
        if t.lower().startswith("window "):
            rest = t[7:].strip()
            if not rest or rest.lower() in generic_placeholders or is_positional_or_relational_window_target(rest):
                return ""
            if not re.match(r"^(?:#?\d+\b)", rest):
                t = rest

        # Reject unverified bare numeric HWND strings, positional/relational words, and tab references from public NL target inputs
        if (
            t.lower() in generic_placeholders
            or is_positional_or_relational_window_target(t)
            or t.isdigit()
            or is_raw_numeric_window_target(t)
            or is_tab_reference_text(t)
            or IntentParser._is_tab_reference(t)
        ):
            return ""
        return t

    def _parse_window_intent(self, normalized: str, raw_cmd: str, raw_clean: Optional[str] = None) -> Optional[Intent]:
        """Parse strict natural-language window commands with explicit targets and bounded types."""
        raw_src = raw_clean if raw_clean is not None else normalized
        abstract_restore_targets = {
            "workspace", "my workspace", "dev environment", "development environment",
            "environment", "system", "session", "project", "everything", "all",
        }
        conflicting_window_modifiers = re.compile(r"\b(?:fullscreen|full\s+screen|minimize|maximize)\b")

        # 1. MINIMIZE (explicit prefix only; bare/placeholder stays targetless INTENT_MINIMIZE)
        if normalized in ("minimize", "minimize window", "minimize the window", "minimize a window"):
            return Intent(goal=self.INTENT_MINIMIZE, raw_command=raw_cmd)
        if normalized.startswith("minimize "):
            m_min = re.match(r"^minimize\s+(.+?)$", normalized)
            m_min_raw = re.match(r"^minimize\s+(.+?)$", raw_src, re.IGNORECASE)
            if m_min:
                raw_min_arg = m_min.group(1).strip()
                raw_min_orig = m_min_raw.group(1).strip() if m_min_raw else raw_min_arg
                matched_titled, explicit_title = self._extract_explicit_titled_target(raw_min_orig)
                if matched_titled:
                    if not explicit_title:
                        return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                    return Intent(
                        goal=self.INTENT_MINIMIZE_WINDOW,
                        entities={"target": explicit_title},
                        required_actions=["window_minimize"],
                        raw_command=raw_cmd,
                        match_mode="title",
                    )
                if raw_min_arg.isdigit() or is_positional_or_relational_window_target(raw_min_arg):
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                target, win_mode = self._clean_window_target_with_mode(raw_min_arg)
                if not target:
                    return Intent(goal=self.INTENT_MINIMIZE, raw_command=raw_cmd)
                if re.search(r"\b(?:fullscreen|full\s+screen|maximize)\b", raw_min_arg):
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                return Intent(
                    goal=self.INTENT_MINIMIZE_WINDOW,
                    entities={"target": target},
                    required_actions=["window_minimize"],
                    raw_command=raw_cmd,
                    match_mode=win_mode,
                )

        # 2. MAXIMIZE (explicit prefix or bare fullscreen only; never hijack other verbs)
        if normalized in ("maximize", "fullscreen", "full screen", "maximize window", "maximize the window", "maximize a window"):
            return Intent(goal=self.INTENT_MAXIMIZE, raw_command=raw_cmd)
        if normalized.startswith("maximize "):
            m_max = re.match(r"^maximize\s+(.+?)$", normalized)
            m_max_raw = re.match(r"^maximize\s+(.+?)$", raw_src, re.IGNORECASE)
            if m_max:
                raw_max_arg = m_max.group(1).strip()
                raw_max_orig = m_max_raw.group(1).strip() if m_max_raw else raw_max_arg
                matched_titled, explicit_title = self._extract_explicit_titled_target(raw_max_orig)
                if matched_titled:
                    if not explicit_title:
                        return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                    return Intent(
                        goal=self.INTENT_MAXIMIZE_WINDOW,
                        entities={"target": explicit_title},
                        required_actions=["window_maximize"],
                        raw_command=raw_cmd,
                        match_mode="title",
                    )
                if raw_max_arg.isdigit() or is_positional_or_relational_window_target(raw_max_arg):
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                target, win_mode = self._clean_window_target_with_mode(raw_max_arg)
                if not target:
                    return Intent(goal=self.INTENT_MAXIMIZE, raw_command=raw_cmd)
                if re.search(r"\b(?:minimize)\b", raw_max_arg):
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                return Intent(
                    goal=self.INTENT_MAXIMIZE_WINDOW,
                    entities={"target": target},
                    required_actions=["window_maximize"],
                    raw_command=raw_cmd,
                    match_mode=win_mode,
                )

        # 3. FOCUS / SWITCH TO / ACTIVATE WINDOW (preserve bare 'activate')
        if normalized in (
            "focus", "focus window", "focus the window", "focus a window",
            "focus this window", "focus that window",
            "switch to", "switch to window",
            "activate window", "activate the window", "activate a window",
        ):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        m_focus = (
            re.match(r"^focus\s+(?:on\s+)?(.+?)$", normalized)
            or re.match(r"^switch\s+to\s+(.+?)$", normalized)
            or re.match(r"^activate\s+(?:the\s+)?(window\s+.+?)$", normalized)
        )
        if m_focus:
            m_focus_raw = (
                re.match(r"^focus\s+(?:on\s+)?(.+?)$", raw_src, re.IGNORECASE)
                or re.match(r"^switch\s+to\s+(.+?)$", raw_src, re.IGNORECASE)
                or re.match(r"^activate\s+(?:the\s+)?(window\s+.+?)$", raw_src, re.IGNORECASE)
            )
            raw_focus_orig = m_focus_raw.group(1) if m_focus_raw else m_focus.group(1)
            matched_titled, explicit_title = self._extract_explicit_titled_target(raw_focus_orig)
            if matched_titled:
                if not explicit_title:
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                return Intent(
                    goal=self.INTENT_FOCUS_WINDOW,
                    entities={"target": explicit_title},
                    required_actions=["window_focus"],
                    raw_command=raw_cmd,
                    match_mode="title",
                )
            if conflicting_window_modifiers.search(m_focus.group(1)):
                return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
            target, win_mode = self._clean_window_target_with_mode(m_focus.group(1))
            if not target:
                return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
            return Intent(
                goal=self.INTENT_FOCUS_WINDOW,
                entities={"target": target},
                required_actions=["window_focus"],
                raw_command=raw_cmd,
                match_mode=win_mode,
            )

        # 4. RESTORE WINDOW (keep abstract 'restore workspace/dev environment' for Reasoner)
        if normalized in ("restore", "restore window", "restore the window", "restore a window", "restore this window", "restore that window"):
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
        m_restore = re.match(r"^restore\s+(.+?)$", normalized)
        if m_restore:
            raw_arg = m_restore.group(1).strip()
            m_restore_raw = re.match(r"^restore\s+(.+?)$", raw_src, re.IGNORECASE)
            raw_arg_orig = m_restore_raw.group(1).strip() if m_restore_raw else raw_arg
            matched_titled, explicit_title = self._extract_explicit_titled_target(raw_arg_orig)
            if matched_titled:
                if not explicit_title:
                    return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
                return Intent(
                    goal=self.INTENT_RESTORE_WINDOW,
                    entities={"target": explicit_title},
                    required_actions=["window_restore"],
                    raw_command=raw_cmd,
                    match_mode="title",
                )
            if raw_arg in abstract_restore_targets:
                return None
            if conflicting_window_modifiers.search(raw_arg):
                return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
            target, win_mode = self._clean_window_target_with_mode(raw_arg)
            if target in abstract_restore_targets:
                return None
            if not target:
                return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)
            return Intent(
                goal=self.INTENT_RESTORE_WINDOW,
                entities={"target": target},
                required_actions=["window_restore"],
                raw_command=raw_cmd,
                match_mode=win_mode,
            )

        # 5. MOVE WINDOW (requires explicit bounded integer x, y)
        if normalized == "move" or normalized.startswith("move "):
            m_move = re.match(
                r"^move\s+(.+?)\s+to\s+(-?\d+)\s+(-?\d+)$",
                normalized,
            )
            if m_move:
                m_move_raw = re.match(r"^move\s+(.+?)\s+to\s+(-?\d+)\s+(-?\d+)$", raw_src, re.IGNORECASE)
                raw_move_orig = m_move_raw.group(1) if m_move_raw else m_move.group(1)
                x_val, y_val = int(m_move.group(2)), int(m_move.group(3))
                target, win_mode = self._clean_window_target_with_mode(m_move.group(1), raw_original=raw_move_orig)
                if target and abs(x_val) <= 100_000 and abs(y_val) <= 100_000:
                    return Intent(
                        goal=self.INTENT_MOVE_WINDOW,
                        entities={
                            "target": target,
                            "x": x_val,
                            "y": y_val,
                        },
                        required_actions=["window_move"],
                        raw_command=raw_cmd,
                        match_mode=win_mode,
                    )
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        # 6. RESIZE WINDOW (requires explicit positive bounded integer width, height)
        if normalized == "resize" or normalized.startswith("resize "):
            m_resize = re.match(
                r"^resize\s+(.+?)\s+to\s+(-?\d+)\s*(?:x|by|\s+)\s*(-?\d+)$",
                normalized,
            )
            if m_resize:
                m_resize_raw = re.match(
                    r"^resize\s+(.+?)\s+to\s+(-?\d+)\s*(?:x|by|\s+)\s*(-?\d+)$",
                    raw_src,
                    re.IGNORECASE,
                )
                raw_resize_orig = m_resize_raw.group(1) if m_resize_raw else m_resize.group(1)
                w_val, h_val = int(m_resize.group(2)), int(m_resize.group(3))
                target, win_mode = self._clean_window_target_with_mode(m_resize.group(1), raw_original=raw_resize_orig)
                if target and 1 <= w_val <= 50_000 and 1 <= h_val <= 50_000:
                    return Intent(
                        goal=self.INTENT_RESIZE_WINDOW,
                        entities={
                            "target": target,
                            "width": w_val,
                            "height": h_val,
                        },
                        required_actions=["window_resize"],
                        raw_command=raw_cmd,
                        match_mode=win_mode,
                    )
            return Intent(goal=self.INTENT_UNKNOWN, raw_command=raw_cmd)

        return None

    def _classify_target_intent(self, target: str, raw_cmd: str) -> Intent:
        """Classify target string into a structured Intent object"""
        if self._is_website(target):
            target = self._address_as_typed(target, raw_cmd)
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

    @staticmethod
    def _address_as_typed(target: str, raw_cmd: str) -> str:
        """
        The parser works on lower-cased text, but upper and lower case differ after the host of an address
        (https://youtu.be/dQw4w9WgXcQ). Take such an address from the command as it was typed.
        """
        if not re.search(r"[/?#]", target):
            return target
        start = raw_cmd.lower().find(target)
        typed = raw_cmd[start:start + len(target)] if start >= 0 else ""
        return typed if typed.lower() == target else target

    def _is_website(self, target: str) -> bool:
        """Check if target looks like a website or URL"""
        if target in self.known_browsers:
            return False  # "google chrome" is a browser, although it contains the name of a site
        if self.url_pattern.search(target):
            return True
        
        for keyword in self.SITE_NAMES:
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
