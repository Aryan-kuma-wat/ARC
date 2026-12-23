"""
ARC file command grammar - Milestone M11

Reads "create a folder called X in Y", "move X from Y to Z", "copy X to Z" and "rename X to Y" into an Intent.
Names keep the letter case the user typed. Anything that does not fit returns None, so the rest of IntentParser
handles it as before. Text that could be read two ways is taken literally: file_access then fails to find it,
rather than ARC guessing. Double quotes always mean "exactly this name".
"""

import re
from typing import Dict, Optional

from models import Intent

FILE_GOALS = frozenset({"CREATE_FOLDER", "MOVE_FILE", "COPY_FILE", "RENAME_FILE"})

_TEXT = r'(?:"[^"]+"|[^"]+?)'
_IN = r"(?:in|inside|under|on)"


def _pattern(text: str) -> "re.Pattern[str]":
    return re.compile(r"(?:please\s+)?" + text, re.IGNORECASE)


_CREATE = (
    _pattern(rf"(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+(?:(?:called|named)\s+)?"
             rf"(?P<name>{_TEXT})(?:\s+{_IN}\s+(?P<place>{_TEXT}))?"),
    _pattern(rf"(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?P<name>{_TEXT})\s+(?:folder|directory)"
             rf"\s+{_IN}\s+(?P<place>{_TEXT})"),
)
_MOVE_OR_COPY = _pattern(rf"(?P<verb>move|copy)\s+(?P<item>{_TEXT})(?:\s+(?:from|in)\s+(?P<place>{_TEXT}))?"
                         rf"\s+(?:to|into)\s+(?P<to>{_TEXT})")
_PUT = _pattern(rf"(?P<verb>put)\s+(?P<item>{_TEXT})(?:\s+from\s+(?P<place>{_TEXT}))?"
                rf"\s+(?:into|in)\s+(?P<to>{_TEXT})")
_RENAME = _pattern(rf"(?:rename|change\s+the\s+name\s+of)\s+(?P<item>{_TEXT})(?:\s+(?:from|in)\s+(?P<place>{_TEXT}))?"
                   rf"\s+(?:to|as)\s+(?P<name>{_TEXT})")

_ITEM_NOUN = re.compile(r"(?:the\s+)?(?:file|folder)\s+(?:(?:called|named)\s+)?(.+)", re.IGNORECASE)
_FOLDER_IN = re.compile(rf"the\s+(.+?)\s+folder\s+{_IN}\s+(.+)", re.IGNORECASE)
_THE_FOLDER = re.compile(r"the\s+(.+?)\s+folder", re.IGNORECASE)
_MY_KNOWN_FOLDER = re.compile(r"(?:my|the)\s+(documents|downloads|desktop|pictures|music|videos)(?:\s+folder)?",
                              re.IGNORECASE)
_SCREEN_POSITION = re.compile(r"-?\d+[\s,]+-?\d+")


def _is_quoted(text: str) -> bool:
    return len(text) > 2 and text[0] == text[-1] == '"'


def _place(text: str) -> str:
    """A folder as typed: "my Downloads", "the Reports folder in Documents", "Documents/Reports"."""
    text = text.strip()
    if _is_quoted(text):
        return text[1:-1]
    known = _MY_KNOWN_FOLDER.fullmatch(text)
    if known:
        return known.group(1)
    nested = _FOLDER_IN.fullmatch(text)
    if nested:
        return f"{_place(nested.group(2))}/{nested.group(1)}"
    named = _THE_FOLDER.fullmatch(text)
    return named.group(1) if named else text


def _item(text: str) -> str:
    text = text.strip()
    if _is_quoted(text):
        return text[1:-1]
    noun = _ITEM_NOUN.fullmatch(text)
    return _item(noun.group(1)) if noun else _place(text)


def _joined(place: Optional[str], item: str) -> str:
    return f"{_place(place)}/{_item(item)}" if place else _item(item)


def _names_a_file(item: str, place: Optional[str]) -> bool:
    """Tells "move report.docx to Documents" from "move notepad to the left"."""
    return bool(place or _is_quoted(item) or _ITEM_NOUN.fullmatch(item) or _THE_FOLDER.fullmatch(item)
                or re.search(r"[\\/]|\.\w{1,10}$", item))


def parse_file_command(command: str) -> Optional[Intent]:
    text = command.strip().rstrip(".,;!? \t")

    def intent(goal: str, entities: Dict[str, str], action: str) -> Intent:
        return Intent(goal=goal, entities=entities, required_actions=[action], raw_command=command)

    for pattern in _CREATE:
        m = pattern.fullmatch(text)
        if m:
            name = m["name"].strip()
            name = name[1:-1] if _is_quoted(name) else name
            path = f"{_place(m['place'])}/{name}" if m["place"] else name
            return intent("CREATE_FOLDER", {"path": path}, "folder_create")

    m = _MOVE_OR_COPY.fullmatch(text) or _PUT.fullmatch(text)
    if m:
        item, place = m["item"].strip(), m["place"]
        if _SCREEN_POSITION.fullmatch(m["to"].strip()) or not _names_a_file(item, place):
            return None
        entities = {"source": _joined(place, item), "destination_folder": _place(m["to"])}
        if m["verb"].lower() == "copy":
            return intent("COPY_FILE", entities, "file_copy")
        return intent("MOVE_FILE", entities, "file_move")

    m = _RENAME.fullmatch(text)
    if m:
        name = m["name"].strip()
        return intent("RENAME_FILE", {"source": _joined(m["place"], m["item"]),
                                      "new_name": name[1:-1] if _is_quoted(name) else name}, "file_rename")
    return None
