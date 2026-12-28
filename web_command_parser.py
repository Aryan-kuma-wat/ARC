"""
ARC web search grammar - Milestone M12

Reads "search the web for X", "look up X online", "find X on the internet", "search X on YouTube", "google X" and close
variants into an Intent. The search text keeps the letter case the user typed. Anything that does not fit returns None, so IntentParser handles it as before.
"search for X" alone does not fit: it could mean the user's own files, and those words must not go to a website.
Double quotes around the whole search text keep words such as "and" in it (see ChainParser).
"""

import re
from typing import Optional

from models import Intent

SEARCH_GOALS = frozenset({"WEB_SEARCH"})

_ENGINE = r"(?:google|bing|duck\s?duck\s?go|you\s?tube)"
_ON_ENGINE = rf"(?:on|with|using)\s+(?P<engine>{_ENGINE})"
_ON_WEB = r"(?:online|on\s+(?:the\s+)?(?:web|internet))"


def _pattern(text: str) -> "re.Pattern[str]":
    return re.compile(r"(?:(?:please|just|(?:can|could|would|will)\s+you)\s+)*" + text, re.IGNORECASE)


_FIND = _pattern(rf"find\s+(?:(?:me|out\s+about)\s+)?(?P<text>.+?)\s+(?:{_ON_WEB}|{_ON_ENGINE})")
_PATTERNS = (
    _pattern(rf"(?:search\s+(?:(?:the\s+)?(?:web|internet)|online)|(?:do\s+a\s+)?web\s+search)\s+for\s+(?P<text>.+?)"
             rf"(?:\s+{_ON_ENGINE})?"),
    _pattern(rf"search\s+(?:on\s+)?(?P<engine>{_ENGINE})\s+for\s+(?P<text>.+)"),
    _pattern(rf"(?:search(?:\s+for)?|look\s+up)\s+(?P<text>.+?)\s+(?:{_ON_WEB}|{_ON_ENGINE})"),
    _FIND,
    _pattern(r"(?P<engine>google)\s+(?P<text>.+)"),
)
_POLITE_END = re.compile(r"(?:,?\s+(?:please|thanks|thank\s+you|for\s+me))+$", re.IGNORECASE)
# "Google Chrome" and "Google Maps" are names, not searches.
_GOOGLE_PRODUCT = re.compile(
    r"(?:chrome|maps?|drive|docs|sheets|slides|forms|calendar|photos|translate|play(?:\s+(?:store|games|music))?|meet|"
    r"chat|earth(?:\s+pro)?|news|keep|home|classroom|cloud|pay|wallet|lens|gemini|account|search|scholar)"
    r"(?:\s+(?:app|website|site|window))?", re.IGNORECASE)
# These point at something else, so searching for the word itself would be a guess.
_NOT_A_QUERY = re.compile(
    r"(?:it|them|something|anything|(?:this|that|these|those)(?:\s+(?:files?|documents?|folders?|websites?|sites?|"
    r"pages?|apps?|windows?|one|ones|thing))?)", re.IGNORECASE)

# "Find" is also how people ask for their own things, so a search needs text that is plainly about something else.
NOT_A_FIND_QUERY = re.compile(
    r"(?:my|our|me|us|you|him|her|out|where|if|whether)(?:\s.*)?|(?:(?:a|the|this|that)\s+)?(?:files?|folders?|documents?)(?:\s.*)?|"
    r".*\.\w{1,10}|.*\s(?:is|are|was|were)", re.IGNORECASE)


def parse_search_command(command: str) -> Optional[Intent]:
    text = _POLITE_END.sub("", re.sub(r"[.!?\s]+$", "", command.strip()))
    for pattern in _PATTERNS:
        m = pattern.fullmatch(text)
        if not m:
            continue
        query, engine = m["text"].strip(), m.groupdict().get("engine")
        if query[0] == query[-1] == '"' and query.count('"') == 2:
            query = query[1:-1].strip()
        elif pattern is _PATTERNS[-1] and _GOOGLE_PRODUCT.fullmatch(query):
            return None
        elif _NOT_A_QUERY.fullmatch(query) or (pattern is _FIND and NOT_A_FIND_QUERY.fullmatch(query)):
            return None
        if not query:
            return None
        entities = {"query": query}
        if engine:
            entities["engine"] = re.sub(r"\s", "", engine).lower()
        return Intent(goal="WEB_SEARCH", entities=entities, required_actions=["web_search"], raw_command=command)
    return None
