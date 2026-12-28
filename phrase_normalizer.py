"""
ARC Phrase Normalizer - Milestone M10.1

Rewrites a closed set of everyday phrasings into commands ARC already accepts ("I need notepad" becomes
"open notepad"), before the malformed-command checks and the parser. Design: docs/PLANNER_DESIGN.md section 11.

Rules:
  - Every word is accounted for. Outside the target only the request words listed here may appear, and the
    target must be the user's own words and name something real: an app, a known site, or an existing file or
    folder. Otherwise the text is returned unchanged and gets the answer it always got.
  - Only opening something, or a window command other than closing, is ever produced. Closes are
    not rewritten, except "close it again" after an earlier step, which means "close it".
  - No model is involved. The rewritten command passes every later check like a typed one.
  - suggest() only words the "Did you mean" line of a refusal. What it returns is never run (section 12).

Limits: English only. The target checks read the disk and app list now; the actions check them again later.
"""

import os
import re
from typing import Callable, Iterable, List, Optional, Tuple

from app_resolver import AppResolver
from chain_parser import ChainParser
from file_resolver import FileResolver
from intent_parser import IntentParser
from web_command_parser import NOT_A_FIND_QUERY, parse_search_command
from web_resolver import WebResolver

MAX_COMMAND_CHARS = 500
MAX_LIST_ITEMS = 5  # same bound as a model plan (gemini_reasoner.MAX_PLAN_LENGTH)

# Syntax that needs the parser's own handling, or that the rewritten command could not carry safely.
_UNSUPPORTED = re.compile(r'[^\S ]|[;|<>{}\[\]()"\\`%$]|&&')


def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.IGNORECASE)


_POLITE_START = _rx(
    r"^(?:(?:hey|hi|hello|ok|okay|please|kindly)\b,?\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:(?:i\s+(?:want|need|would\s+like)|i['’]d\s+like)\s+(?:you\s+)?to\s+)?"
    r"(?:(?:please|kindly|just)\s+)*"
)
# "arc, open notepad". Without one of these words after it, "arc" can be a name.
_TO_ARC = _rx(
    r"^(?:(?:hey|hi|hello|ok|okay)\b,?\s+)?arc\b,?\s+"
    r"(?=(?:please|can|could|open|launch|start|run|show|go|bring|put|focus|switch|minimi[sz]e|maximi[sz]e|restore|"
    r"move|resize|search|google|look|find)\s)"
)
_POLITE_END = _rx(r"(?:,?\s+(?:please|right\s+now|now|for\s+me|thanks|thank\s+you))+$")
_LABEL = _rx(
    r"^(?:(?:start|begin|do|open)\s+)?(?:(?:my|the)\s+)?(?:work|dev|workspace)\s+set\s?up(?:\s+please)?\s*:\s*"
)

_SEPARATOR = r"(?:and\s+then|after\s+that|and|then)"
_ALSO = _rx(r"\s+(?:&|\+|and\s+also|plus)\s+")
_LIST_COMMA = _rx(rf",\s*(?!{_SEPARATOR}\s)")
_LIST_SPLIT = _rx(rf"\s*,\s*{_SEPARATOR}\s+|\s*,\s*|\s+{_SEPARATOR}\s+")
_LAST_SEPARATOR = _rx(rf"(?:,\s*|\s){_SEPARATOR}\s+[^,]+$")

_OPEN_STATE = r"(?:open|opened|up|running|started|launched)"
# The user plainly asks to open something.
_OPEN_VERB = _rx(
    r"^(?:open(?:\s+up)?|launch|start(?:\s+up)?|run|show(?:\s+me)?|go\s+to|take\s+me\s+to|visit|fire\s+up|"
    r"pull\s+up|load\s+up|pop\s+open)\s+(?P<x>.+)$"
)
# Weaker hints: the target must be an exact app name ("I need help" must not launch "Get Help").
_OPEN_HINTS = (
    _rx(rf"^(?:i\s+(?:need|want|would\s+like)|i['’]d\s+like|give\s+me)\s+(?P<x>.+?)(?:\s+{_OPEN_STATE})?$"),
    _rx(rf"^(?:get|have)\s+(?:me\s+)?(?P<x>.+?)\s+{_OPEN_STATE}$"),
)
# A later item of something being opened: "... and the calculator open", "... and github.com".
_CONTINUATION = _rx(rf"^(?P<x>.+?)(?:\s+{_OPEN_STATE})?$")
_TO_FRONT = _rx(
    r"^(?:bring\s+(?P<a>.+?)\s+(?:to\s+(?:the\s+)?(?:front|foreground|top)|forward)|"
    r"put\s+(?P<b>.+?)\s+(?:in|on|to)\s+(?:the\s+)?(?:front|foreground|top))$"
)
_WINDOW_VERB = _rx(  # already ARC commands. "restore <something else>" may be about a workspace or a file.
    r"^(?:(?:focus(?:\s+on)?|switch\s+to|minimize|maximize)\s+.+|restore\s+it|"
    r"move\s+.+\s+to\s+-?\d+\s+-?\d+|resize\s+.+\s+to\s+\d+\s*(?:x|by|\s)\s*\d+)$"
)
_IT_BACK = _rx(r"^bring\s+(?:it|that|that\s+window)\s+(?:back|forward|(?:back\s+)?to\s+(?:the\s+)?(?:front|foreground|top))$")
_VERB_THAT_WINDOW = _rx(r"^(minimize|maximize|restore|focus|switch\s+to)\s+that\s+window$")  # not "the window": it may be ARC's
_UNMAXIMIZE = _rx(r"^un-?(?:maximi[sz]e|minimi[sz]e)\s+(?P<x>.+)$")
# "move notepad to 40, 50" and "40x50": one position, not two steps.
_POSITION = _rx(
    r"((?:^|\b(?:and|then)\s+|\bplease\s+|\byou\s+)move\s+[^,]+?\s+to\s+-?\d+)\s*(?:,|x)\s*(-?\d+)"
    r"(?=\s*(?:[.!?]?$|,?\s+(?:and|then|please)\b))"
)
_CLOSE_IT_AGAIN = _rx(r"^(close\s+it)\s+again$")

_ARTICLE = _rx(r"^(?:the|my)\s+")
_SITE_NOUN = _rx(r"\s+(?:website|web\s+site|site|web\s?page|home\s?page|bookmark)$")
_APP_NOUN = _rx(r"\s+(?:app|application|program)$")
_FOLDER_NOUN = _rx(r"\s+(?:folder|directory)$")
_FILE_NOUN = _rx(r"\s+file$")
_PROGRAM = _rx(r"^(?P<app>[^\s/\\:]+)\.exe$")
_BARE_SITE = _rx(r"^(?:https?://|www\.)?(?:[a-z0-9-]+\.)+(?:com|org|net|edu|gov|io|co|ai|dev)(?:/\S*)?$")
_ITS_IN = r"(?:(?:it|that)(?:['’]s|\s+is)|its|which\s+is)\s+"
_COMMA_ITS_IN = _rx(rf",\s+{_ITS_IN}")
# Pronouns and placeholders name nothing. ARC's own context handling deals with them.
_NOT_A_NAME = _rx(
    r"^(?:(?:it|this|that|them|these|those|something|anything|everything|all|one|another)\b.*|"
    r"(?:file|folder|document|app|application|window|website|site|page|bookmarks?|editor|browser|directory))$"
)


# "put notepad on the left half of the screen", "put chrome and notepad side by side"
_TO_SIDE = _rx(
    r"^(?:put|move|place|snap|dock)\s+(?P<x>.+?)\s+(?:(?:to|on|onto|at|in)\s+)?(?:the\s+)?(?P<side>left|right)"
    r"(?:[\s-]+(?:side|half))?(?:\s+of\s+(?:(?:the|my)\s+)?(?:screen|desktop))?$"
)
_SIDE_BY_SIDE = _rx(r"^(?:put|place|snap|arrange)\s+(?P<a>.+?)\s+and\s+(?P<b>.+?)\s+side[\s-]by[\s-]side$")
MIN_WORK_AREA = (640, 480)  # half of a smaller screen, or of a wrong answer, is no place for a window
# suggest(): verbs worth correcting, and wordings that ARC does not take as a command because they can mean more.
_VERBS = ("open", "launch", "start", "close", "minimize", "maximize", "restore", "focus", "move", "resize")
_SEARCH_WHAT = _rx(r"^search\s+(?:for\s+)?(?P<x>.+)$")  # on this computer or on the web?
_HIDE = _rx(r"^hide\s+(?P<x>.+)$")
_FULL_SCREEN = _rx(r"^(?:make\s+(?P<a>.+?)\s+(?:full\s?screen|bigger)|full\s?screen\s+(?P<b>.+))$")
_TARGET_AND_NUMBERS = _rx(r"^(?P<x>.+?)\s*(?:to)?\s+(?P<n>-?\d+)\s*(?:,|x|by|\s)\s*(?P<m>-?\d+)$")


def typing_distance(a: str, b: str) -> int:
    """How many letters to add, drop, change or swap with the next one to get from ``a`` to ``b``."""
    before, last = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            cost = min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, before[j - 2] + 1)
            row.append(cost)
        before, last = last, row
    return last[-1]


def closest(word: str, names: Iterable[str]) -> Optional[str]:
    """The one name that ``word`` is a small typing mistake of: one letter, or two in a long name. None for a tie."""
    near = sorted((typing_distance(word, name), name) for name in set(names)
                  if len(name) >= 4 and abs(len(name) - len(word)) <= 2)
    near = [(d, name) for d, name in near if d <= (2 if len(name) >= 8 else 1)]
    if not near or (len(near) > 1 and near[0][0] == near[1][0]):
        return None
    return near[0][1]


class PhraseNormalizer:
    """Rewrites one typed command. The resolvers decide what counts as something real."""

    def __init__(self, app_resolver: AppResolver, file_resolver: FileResolver, web_resolver: WebResolver,
                 is_negated: Callable[[str], bool], is_malformed: Callable[[str], bool],
                 work_area: Callable[[str], Optional[Tuple[int, int, int, int]]] = lambda _target: None):
        self._work_area = work_area  # (left, top, width, height) of the screen that a window ("it" or an app) is on
        self._apps = app_resolver
        self._files = file_resolver
        self._web = web_resolver
        self._is_negated = is_negated
        self._is_malformed = is_malformed
        folders = "|".join(re.escape(name) for name in file_resolver.common_dirs if name != "home")
        self._in_folder = _rx(
            rf"^(?P<x>.+?)(?:,\s+{_ITS_IN}|\s+(?:{_ITS_IN})?)(?:in|from|inside)\s+(?:(?:the|my)\s+)?"
            rf"(?P<folder>{folders})(?:\s+(?:folder|directory))?$"
        )

    def normalize(self, command: str) -> str:
        """The equivalent command ARC already accepts, or ``command`` itself when nothing here applies."""
        if not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS or _UNSUPPORTED.search(command):
            return command
        if self._is_negated(command):
            return command

        return self._normalize_words(_POSITION.sub(r"\1 \2", command))

    def _normalize_words(self, command: str) -> str:
        typed = re.sub(r"[.!?]$", "", command.strip())
        text = _POLITE_START.sub("", _TO_ARC.sub("", typed, count=1), count=1)
        polite_start = text != typed
        # "now" or "for me" at the end of a web search may be part of the search text: its own grammar decides.
        ends_in_search = any(map(parse_search_command, ChainParser.parse_chain(text)[-1:]))
        typed, text = text, text if ends_in_search else _POLITE_END.sub("", text)
        polite_end = text != typed
        typed, text = text, _LABEL.sub("", text, count=1)
        labelled = text != typed

        both = _SIDE_BY_SIDE.match(text)
        if both:
            left = self._half_screen(both.group("a"), "left")
            right = self._half_screen(both.group("b"), "right", screen_of=both.group("a"))
            return f"{left} then {right}" if left and right else command

        # "resume.pdf, it's in Documents": the comma belongs to the file, not to a list.
        if not ChainParser.is_chained_command(text) and _COMMA_ITS_IN.search(text):
            return self._rewrite_step(text, after_open=labelled) or command
        listed = _ALSO.sub(" and ", text)
        if _LIST_COMMA.search(text) or listed != text:
            return self._rewrite_list(listed, labelled) or command
        if self._is_malformed(text):
            return command

        steps = [s.strip().rstrip(",").strip() for s in ChainParser.parse_chain(text)]
        if self._folder_may_belong_to_file(steps):
            return command
        result: List[str] = []
        after_open = labelled
        for index, step in enumerate(steps):
            again = _CLOSE_IT_AGAIN.match(step) if index else None
            new = again.group(1) if again else self._rewrite_step(step, after_open)
            # Words may only be dropped around a step that is fully understood, so a polite close stays as typed.
            words_dropped = labelled or (polite_start and index == 0) or (polite_end and index == len(steps) - 1)
            if new is None and words_dropped:
                return command
            after_open = new is not None and new.startswith("open ")
            # A plain step ("Open Notepad", or "Calculator" after it) already means this, so keep it as typed.
            same = new is None or new.lower() in (step.lower(), f"open {step}".lower())
            result.append(step if same else new)
        if not result or (result == steps and not (labelled or polite_start or polite_end)):
            return command
        return " then ".join(result)

    def _rewrite_list(self, text: str, labelled: bool, without_and: bool = False) -> Optional[str]:
        """"open A, B and C": all or nothing, and every item must be something to open."""
        if not (without_and or _LAST_SEPARATOR.search(text)):
            return None
        items = _LIST_SPLIT.split(text)
        if len(items) > MAX_LIST_ITEMS or self._folder_may_belong_to_file(items):
            return None
        result = []
        for index, item in enumerate(items):
            new = self._rewrite_step(item.strip(), after_open=labelled or index > 0)
            if new is None or not new.startswith("open "):
                return None
            result.append(new)
        return " then ".join(result)

    def _folder_may_belong_to_file(self, steps: List[str]) -> bool:
        """"resume.pdf in Documents and Downloads": a second place to look, or a folder to open? Not guessed."""
        return any(
            self._in_folder.match(before) and self._files._resolve_common_dir(step)
            for before, step in zip(steps, steps[1:])
        )

    def _rewrite_step(self, step: str, after_open: bool) -> Optional[str]:
        """The ARC command for one step, or None when it is not fully understood."""
        if parse_search_command(step):
            return step
        step = _POLITE_START.sub("", step, count=1)
        that_window = _VERB_THAT_WINDOW.match(step)
        if that_window:
            return f"{that_window.group(1)} it"
        if _WINDOW_VERB.match(step):
            return step
        if _IT_BACK.match(step):
            return "focus it"
        place = _TO_SIDE.match(step)
        if place:
            return self._half_screen(place.group("x"), place.group("side").lower())
        undo = _UNMAXIMIZE.match(step)
        if undo:
            target = self._one_window(undo.group("x"))
            return f"restore {target}" if target else None
        front = _TO_FRONT.match(step)
        if front:
            target = front.group("a") or front.group("b")
            return None if _NOT_A_NAME.match(target) else f"focus {target}"
        match = _OPEN_VERB.match(step)
        if match:
            return self._open(match.group("x"), exact_app=False)
        if _PROGRAM.match(step):
            return self._open(step, exact_app=True)
        for pattern in _OPEN_HINTS + ((_CONTINUATION,) if after_open else ()):
            match = pattern.match(step)
            if match:
                return self._open(match.group("x"), exact_app=True)
        return None

    def _one_window(self, phrase: str) -> Optional[str]:
        """"it", or the exact name of an app."""
        if phrase.lower() in ("it", "that", "that window"):
            return "it"
        name = _ARTICLE.sub("", phrase)
        return next((n for n in (phrase, name) if self._apps.is_exact_app_name(n)), None)

    def _half_screen(self, phrase: str, side: str, screen_of: Optional[str] = None) -> Optional[str]:
        """The steps that put one window on half of the screen. Each is a command that ARC has, with exact numbers."""
        target, on = self._one_window(phrase), self._one_window(screen_of or phrase)
        if not target or not on:
            return None
        try:
            area = self._work_area(on)
        except Exception:  # an unknown screen, so the command stays as typed and is refused
            area = None
        if not area or area[2] < MIN_WORK_AREA[0] or area[3] < MIN_WORK_AREA[1]:
            return None
        x, y, width, height = area
        half = width // 2
        x += half if side == "right" else 0
        return f"restore {target} then move {target} to {x} {y} then resize {target} to {half}x{height}"

    def suggest(self, command: str) -> Optional[str]:
        """
        What the user may have meant by a command that ARC refused, or None. For showing only: ARC never runs a guess,
        the user types it. Every step must become something to do with "it" or a known app.
        """
        if not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS or _UNSUPPORTED.search(command) \
                or self._is_negated(command):
            return None
        text = re.sub(r"[.!?]$", "", command.strip())
        text = _POLITE_END.sub("", _POLITE_START.sub("", re.sub(r"^arc,?\s+", "", text, flags=re.IGNORECASE), count=1))
        if _LIST_COMMA.search(text):  # "open notepad, calculator"
            return self._rewrite_list(text, labelled=False, without_and=True)
        search = None if ChainParser.is_chained_command(text) else _SEARCH_WHAT.match(text)
        if search:
            online = f"search the web for {search.group('x')}"
            return None if NOT_A_FIND_QUERY.fullmatch(search.group("x")) or not parse_search_command(online) else online
        steps = [" ".join(step.split()).rstrip(",") for step in ChainParser.parse_chain(text)]
        meant = [self._meant(step) for step in steps]
        if not meant or None in meant:
            return None
        suggestion = " then ".join(meant)
        typed = " then ".join(" ".join(step.split()) for step in ChainParser.parse_chain(command.strip()))
        # A command that was understood failed for another reason, so there is nothing to suggest.
        return None if suggestion.lower() in (typed.lower(), self.normalize(command).lower()) else suggestion

    def _meant(self, step: str) -> Optional[str]:
        hidden, large = _HIDE.match(step), _FULL_SCREEN.match(step)
        if hidden:
            step = f"minimize {hidden.group('x')}"
        elif large:
            step = f"maximize {large.group('a') or large.group('b')}"
        verb, _, rest = step.partition(" ")
        verb = verb.lower() if verb.lower() in _VERBS else closest(verb.lower(), _VERBS)
        if not verb or not rest:
            return None
        numbers = _TARGET_AND_NUMBERS.match(rest) if verb in ("move", "resize") else None
        if verb in ("move", "resize") and not numbers:
            return None
        target = numbers.group("x") if numbers else rest
        name = _ARTICLE.sub("", target).lower()
        if name in ("it", "that", "that window"):
            name = "it"
        else:
            names = self._apps.known_app_names()
            name = name if name in names else closest(name, names)
        if not name:
            return None
        return f"{verb} {name}" + (f" to {numbers.group('n')} {numbers.group('m')}" if numbers else "")

    def _open(self, phrase: str, exact_app: bool) -> Optional[str]:
        """"open <target>" when ``phrase`` names something real."""
        phrase = phrase.strip()
        if self._apps.is_exact_app_name(phrase):
            return f"open {phrase}"  # before anything is stripped: some apps are called "My ..." or "The ..."

        in_folder = self._in_folder.match(phrase)
        if in_folder:
            path = self._child(in_folder.group("x"), in_folder.group("folder").capitalize())
            return f"open {path}" if path else None

        name = _ARTICLE.sub("", phrase)
        if not name or _NOT_A_NAME.match(name) or _NOT_A_NAME.match(phrase):
            return None
        if _SITE_NOUN.search(name):
            url = self._web._resolve_url(_SITE_NOUN.sub("", name))
            return f"open {url}" if url else None
        if _FOLDER_NOUN.search(name):
            stem = _FOLDER_NOUN.sub("", name)
            if stem.lower() in self._files.common_dirs:
                return f"open {stem} folder"
            path = self._child(phrase, None)
            return f"open {path}" if path else None

        site, _, browser = name.rpartition(" in ")
        if browser.lower() in self._apps.BROWSER_NAMES and self._is_site(site):
            return f"open {self._readable_site(site)} in {browser}"
        program = _PROGRAM.match(name)
        app = program.group("app") if program else _APP_NOUN.sub("", name)
        if self._apps.is_exact_app_name(app):
            return f"open {app}"
        if self._is_site(name):
            return f"open {self._readable_site(name)}"
        if exact_app or app != name or _BARE_SITE.match(name):
            return None
        if name.lower() in self._files.common_dirs:
            return f"open {name}"
        # "~/" keeps the parser from reading a file such as "notes.com.txt" as a web address.
        path = name if "/" in name and self._files.resolve(name) else self._child(phrase, None)
        if path:
            return f"open {path}"
        return f"open {name}" if self._apps.resolve(name) else None

    def _is_site(self, name: str) -> bool:
        """A known or saved site, or a full address. "logo.ai" is neither when a file of that name exists."""
        if self._web.known_site(name):
            return True
        return bool(_BARE_SITE.match(name)) and not self._files.resolve(name)

    def _readable_site(self, name: str) -> str:
        """The name itself when the parser knows it is a site, otherwise its address ("gmail", saved sites)."""
        return name if name.lower() in IntentParser.SITE_NAMES else self._web.known_site(name) or name

    def _child(self, phrase: str, folder: Optional[str]) -> Optional[str]:
        """
        "~/<folder>/<name>" for an item directly inside a common folder (or the home folder), spelled as the
        user typed it. None when it does not exist, when the name is really a path, or when the words fit two
        different items ("the list.txt" and "list.txt").
        """
        names = {phrase, _ARTICLE.sub("", phrase)}
        for noun, is_right_kind in ((_FOLDER_NOUN, os.path.isdir), (_FILE_NOUN, os.path.isfile)):
            stripped = {noun.sub("", n) for n in names}
            if stripped != names:
                names, kind = stripped, is_right_kind
                break
        else:
            kind = os.path.exists
        found = []
        for name in sorted(names):
            if not re.fullmatch(r"[^/:~*?,]+", name) or name.strip(". ") == "" or name[-1] in ". ":
                continue
            ref = "/".join(part for part in ("~", folder, name) if part)
            resolved = self._files.resolve(ref)
            if resolved and kind(resolved):
                found.append(ref)
        return found[0] if len(found) == 1 else None
