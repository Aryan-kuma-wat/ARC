"""
ARC file command grammar - Milestone M11

Reads "create a folder called X in Y", "move X from Y to Z", "copy X to Z" and "rename X to Y" into an Intent, and
since M9.2.2 "in Y, create a folder called X" and "X should be called Y".
Names keep the letter case the user typed. Anything that does not fit returns None, so the rest of IntentParser
handles it as before. Text that could be read two ways is taken literally: file_access then fails to find it,
rather than ARC guessing. Double quotes always mean "exactly this name".
"""

import re
from typing import Dict, Optional

from chain_parser import ChainParser
from models import Intent

FILE_GOALS = frozenset({"CREATE_FOLDER", "MOVE_FILE", "COPY_FILE", "RENAME_FILE"})

_TEXT = r'(?:"[^"]+"|[^"]+?)'
_IN = r"(?:in|inside|under|on)"


def _pattern(text: str) -> "re.Pattern[str]":
    return re.compile(r"(?:please\s+)?" + text, re.IGNORECASE)


_CREATE = (
    _pattern(rf"(?:create|make|add)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+{_IN}\s+(?P<place>{_TEXT})"
             rf"\s+(?:called|named)\s+(?P<name>{_TEXT})"),
    _pattern(rf"(?:(?:create|make)\s+(?:a\s+)?(?:new\s+)?|new\s+)(?:folder|directory)\s+(?:(?:called|named)\s+)?"
             rf"(?P<name>{_TEXT})(?:\s+{_IN}\s+(?P<place>{_TEXT}))?"),
    _pattern(rf"(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?P<name>{_TEXT})\s+(?:folder|directory)"
             rf"\s+{_IN}\s+(?P<place>{_TEXT})"),
)
# Used with match(): whatever follows it is read by _CREATE_HERE.
_PLACE_FIRST = _pattern(rf"(?:in|inside|under|within)\s+(?P<place>\"[^\",]+\"|[^\",]+?)(?P<comma>\s*,)?"
                        rf"(?=\s+(?:please\s+)?(?:create|make|add)\s)")
_CREATE_HERE = (
    _pattern(rf"(?:create|make|add)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+(?:called|named)\s+(?P<name>{_TEXT})"),
    _pattern(rf"(?:create|make|add)\s+(?:a\s+)?(?:new\s+)?"
             rf"(?P<name>(?!(?:a|an|the|new|another)\b){_TEXT})\s+(?:folder|directory)"),
)
# A second place or a trailing courtesy is not part of a name the user would want.
_NOT_JUST_A_NAME = re.compile(
    r".*\s(?:in|inside|under|within|on)\s.*|"
    r".*\s(?:please|thanks|thank\s+you|for\s+me|now|instead)", re.IGNORECASE)
_MOVE_OR_COPY = _pattern(rf"(?P<verb>move|copy)\s+(?P<item>{_TEXT})(?:\s+(?:from|in)\s+(?P<place>{_TEXT}))?"
                         rf"\s+(?:to|into)\s+(?P<to>{_TEXT})")
_PUT = _pattern(rf"(?P<verb>put)\s+(?P<item>{_TEXT})(?:\s+from\s+(?P<place>{_TEXT}))?"
                rf"\s+(?:into|in)\s+(?P<to>{_TEXT})")
_RENAME = _pattern(rf"(?:rename|change\s+the\s+name\s+of)\s+(?P<item>{_TEXT})(?:\s+(?:from|in)\s+(?P<place>{_TEXT}))?"
                   rf"\s+(?:to|as)\s+(?P<name>{_TEXT})")

_SHOULD_BE_CALLED = _pattern(
    rf"(?P<item>{_TEXT})(?:\s+(?:from|in)\s+(?P<place>{_TEXT}))?\s+(?:should|must|needs\s+to|has\s+to)\s+be\s+"
    rf"(?:called|named|renamed(?:\s+to)?)\s+(?P<name>\"[^\"]+\"|[^\"\s]+|[^\"]+\.\w{{1,10}})")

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


def without_place_comma(command: str) -> str:
    """
    "in Documents, create a folder called X" without its comma, which joins a place to one step. The checks that
    refuse commas between steps then stay as strict as they are. Any other command is returned unchanged.
    """
    m = _PLACE_FIRST.match(command.strip()) if isinstance(command, str) else None
    if not m or not m["comma"] or ChainParser.is_chained_command(command) or not parse_file_command(command):
        return command
    text = command.strip()
    return text[:m.start("comma")] + text[m.end("comma"):]


def _create_here(text: str) -> Optional[str]:
    """The folder path in "in Y, create a folder called X"."""
    m = _PLACE_FIRST.match(text)
    if not m:
        return None
    for pattern in _CREATE_HERE:
        rest = pattern.fullmatch(text[m.end():].strip())
        if rest:
            name = rest["name"].strip()
            if _is_quoted(name):
                name = name[1:-1]
            elif _NOT_JUST_A_NAME.fullmatch(name):
                return None
            return f"{_place(m['place'])}/{name}"
    return None


def parse_file_command(command: str) -> Optional[Intent]:
    text = command.strip().rstrip(".,;!? \t")

    def intent(goal: str, entities: Dict[str, str], action: str) -> Intent:
        return Intent(goal=goal, entities=entities, required_actions=[action], raw_command=command)

    for pattern in _CREATE:
        m = pattern.fullmatch(text)
        if m:
            name = m["name"].strip()
            if pattern is _CREATE[0] and not _is_quoted(name) and _NOT_JUST_A_NAME.fullmatch(name):
                return None
            name = name[1:-1] if _is_quoted(name) else name
            path = f"{_place(m['place'])}/{name}" if m["place"] else name
            return intent("CREATE_FOLDER", {"path": path}, "folder_create")

    path = _create_here(text)
    if path:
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
    if not m and not command.strip().endswith("?"):  # "should a.txt be called b.txt?" is a question, not a request
        m = _SHOULD_BE_CALLED.fullmatch(text)
        if m and not _names_a_file(m["item"].strip(), m["place"]):
            return None
    if m:
        name = m["name"].strip()
        return intent("RENAME_FILE", {"source": _joined(m["place"], m["item"]),
                                      "new_name": name[1:-1] if _is_quoted(name) else name}, "file_rename")
    return None
