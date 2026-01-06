from dataclasses import dataclass
from typing import Callable, List, Optional
import re

@dataclass
class Intent:
    name: str
    description: str
    patterns: List[str]  # Regex patterns
    func: Callable
    confirmation_required: bool = False

class CommandRegistry:
    _intents: List[Intent] = []
    
    @classmethod
    def register(cls, name: str, patterns: List[str], description: str = "", confirmation_required: bool = False):
        def decorator(func):
            intent = Intent(name, description, patterns, func, confirmation_required)
            cls._intents.append(intent)
            return func
        return decorator
    
    @classmethod
    def match_intent(cls, user_input: str) -> Optional[tuple[Intent, dict]]:
        """
        Finds the first matching intent and extracts parameters.
        Returns (Intent, params_dict) or None.
        """
        for intent in cls._intents:
            for pattern in intent.patterns:
                regex = re.compile(pattern, re.IGNORECASE)
                match = regex.search(user_input)
                if match:
                    return intent, match.groupdict()
        return None
