"""
ARC execution memory - Milestones M14 (history) and M15 (routines)

What ARC did, kept on this computer between sessions: the command, each step the user approved, and how each step
ended. It is off until the user types "history on". It changes only through the "history" command in arc.py and
through ``record``, which arc.py calls after a command has finished.

A routine is a name for a command, so that "run morning setup" types that command. It changes only through the
"routines" command in arc.py. It gives no permission: the command takes the usual path, and arc.py makes ARC ask
even where a typed command would not need a question.

Design rules:
  - A record is evidence, never permission. Nothing here is read by the parser, the planner, the engine or the
    permission prompt. No record is sent to a language model. With --live, a routine's command can be, like any
    command the user types.
  - Outcomes come from the execution trace. SUCCESS is stored only if ARC verified every step. Anything that does not
    add up is stored as UNKNOWN.
  - Little is kept. A command is stored only if at least one step ran, so refused, denied and misunderstood lines are
    never written. Of a web address only the site is kept, because the rest can carry passwords and tokens. Records leave after 90 days,
    or earlier once there are 2000 newer ones. Old ones are deleted whenever ARC opens the file.
  - A damaged file is reported, and never repaired, replaced or ignored.

Limits: the file is not encrypted. Any program running as the same user can read or change it, so a record is not
proof against tampering. File names, window titles and search texts are stored as they are. "history clear" overwrites
the records in the file, but backups, disk snapshots and wear levelling may still hold old copies.
"""

import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from activity_report import step_rows
from file_access import settings_dir
from models import ExecutionStatus, ExecutionTrace
from permission import PermissionRequest
from saved_sites import normal_name

SCHEMA_VERSION = 1
KEEP_DAYS = 90
KEEP_COMMANDS = 2000
MAX_TEXT = 2000
MAX_ROUTINES = 100
MAX_ROUTINE_CHARS = 500
_BUSY_SECONDS = 2.0  # another ARC window may be writing
_LATEST_TIME = 32503680000.0  # the year 3000

NOT_RUN, UNKNOWN = "NOT_RUN", "UNKNOWN"
OUTCOMES = frozenset({status.name for status in ExecutionStatus} | {NOT_RUN, UNKNOWN})

_SCHEMA = (
    "CREATE TABLE setting (id INTEGER PRIMARY KEY CHECK (id = 1), keeping INTEGER NOT NULL)",
    "CREATE TABLE command (id INTEGER PRIMARY KEY, started REAL NOT NULL, typed TEXT NOT NULL,"
    " shortened INTEGER NOT NULL, outcome TEXT NOT NULL, steps TEXT NOT NULL)",
    "CREATE TABLE routine (name TEXT PRIMARY KEY, command TEXT NOT NULL)",
    "INSERT INTO setting VALUES (1, 0)",
    f"PRAGMA user_version = {SCHEMA_VERSION}",
)

_ROUTINE_NAME = re.compile(r"[^\W_][\w \-]{0,39}")
_NOT_A_NAME = frozenset({"it", "this", "that", "them", "these", "those", "again"})

HIDDEN = "[hidden]"
# show_text writes a quote inside a step as the six characters \u0022.
_WORD = re.compile(r"(?P<open>(?:\\u0022|[\"'(<])*)(?P<text>\S+?)(?P<close>(?:\\u0022|\")*)(?=\s|$)")
_SITE_NAME = re.compile(r"(?:[\w\-]+\.)+[^\W\d_][\w\-]+(?::\d+)?|[\w.\-]+:\d+|localhost", re.IGNORECASE)


class MemoryStoreError(ValueError):
    """The history cannot be read or changed. The message is written for the user."""


@dataclass(frozen=True)
class StepRecord:
    what: str
    outcome: str


@dataclass(frozen=True)
class CommandRecord:
    started: float
    typed: str
    shortened: bool  # part of the text was left out, so ``typed`` is not what the user typed
    outcome: str
    steps: Tuple[StepRecord, ...]

    @property
    def worked(self) -> bool:
        """ARC verified every step."""
        return {self.outcome, *(step.outcome for step in self.steps)} == {"SUCCESS"}

    @property
    def partly_confirmed(self) -> bool:
        """
        Every step ran and nothing was seen to go wrong, but ARC could not verify all of it. A website cannot do
        better. ``outcome`` alone cannot tell: a chain that stopped halfway is PARTIAL too.
        """
        return not self.worked and {self.outcome, *(s.outcome for s in self.steps)} <= {"SUCCESS", "PARTIAL"}


# ---- from a trace to a record --------------------------------------------------------------------------


def _only_the_site(word: "re.Match[str]") -> str:
    """The word itself, unless it holds a web address. Then everything after the site is cut."""
    text = word["text"]
    for scheme in ("", text[:text.find("://") + 3] if "://" in text else ""):
        place, rest = re.fullmatch(r"([^/?#;\\]*)(.*)", text[len(scheme):], re.DOTALL).groups()
        sign_in, at, site = place.rpartition("@")
        if scheme or (_SITE_NAME.fullmatch(site.rstrip(".,:)")) and not rest.startswith("\\")):
            cut = rest if rest in ("", "/") else "/" + HIDDEN
            return word["open"] + scheme + (HIDDEN if sign_in else "") + at + site + cut + word["close"]
    return word[0]


def without_secrets(text: str) -> str:
    """
    Keep only the site of every web address. Sign-in details, path, query and fragment can carry passwords and
    tokens, and nothing tells a token from a page name. A file path that starts like a site is cut too.
    """
    text = _WORD.sub(_only_the_site, text)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "..."


def _step_outcome(status: Any, dispatched: bool) -> str:
    if status is None and not dispatched:
        return NOT_RUN
    return status.name if isinstance(status, ExecutionStatus) else UNKNOWN


def make_record(command: str, traces: Sequence[ExecutionTrace], approved: Sequence[PermissionRequest],
                failed_midway: bool = False) -> Optional[CommandRecord]:
    """
    The record for one finished command, or None if no step ran. ``failed_midway`` says that the engine raised an
    error: its traces may then cover only a part of the command, so the outcome is unknown.
    """
    rows = step_rows(traces, approved)
    if rows is None:  # the traces do not add up to one command
        if not any(trace.action_traces for trace in traces):
            return None
        rows, failed_midway = [], True
    elif not any(dispatched for _what, _status, dispatched, _why in rows):
        return None
    steps = tuple(StepRecord(without_secrets(what), _step_outcome(status, dispatched))
                  for what, status, dispatched, _why in rows)
    whole = next((t for t in reversed(traces) if t.chain_steps is not None), traces[-1]).status
    outcome = whole.name if isinstance(whole, ExecutionStatus) else UNKNOWN
    outcomes = {step.outcome for step in steps}
    if failed_midway or UNKNOWN in outcomes or (outcome == "SUCCESS" and outcomes != {"SUCCESS"}):
        outcome = UNKNOWN
    typed = without_secrets(command)
    return CommandRecord(min(t.start_time for t in traces), typed, typed != command, outcome, steps)


def check_routine(name: Any, command: Any) -> Tuple[str, str]:
    """The name and command as ARC stores them. Raises MemoryStoreError if they cannot be used."""
    if not isinstance(name, str) or not isinstance(command, str):
        raise MemoryStoreError("a routine needs a name and a command.")
    name, command = normal_name(name), command.strip()
    if not _ROUTINE_NAME.fullmatch(name) or name in _NOT_A_NAME:
        raise MemoryStoreError("a routine's name can have up to 40 letters, digits, spaces and dashes.")
    if not command or len(command) > MAX_ROUTINE_CHARS or not command.isprintable():
        raise MemoryStoreError(f"a routine's command must be one line of up to {MAX_ROUTINE_CHARS} characters.")
    return name, command


# ---- the store -----------------------------------------------------------------------------------------


def _load(row: Tuple[Any, ...]) -> CommandRecord:
    """Check a stored row. Another program could have changed the file."""
    started, typed, shortened, outcome, steps_json = row
    steps = tuple(StepRecord(what, how) for what, how in json.loads(steps_json))
    texts = [typed, outcome, *(s.what for s in steps), *(s.outcome for s in steps)]
    if not isinstance(started, float) or not 0 <= started < _LATEST_TIME or not all(isinstance(t, str) for t in texts) \
            or not OUTCOMES.issuperset({outcome, *(s.outcome for s in steps)}):
        raise ValueError("a record has the wrong format")
    return CommandRecord(started, typed, bool(shortened), outcome, steps)


class ExecutionMemory:
    """The history file. Every call opens and closes it, so several ARC windows can share it."""

    def __init__(self, store_path: Optional[str] = None):
        self.store_path = store_path or os.path.join(settings_dir(), "history.db")

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        """One transaction on the existing file. It is undone if anything fails."""
        connection = None
        try:
            connection = sqlite3.connect(Path(self.store_path).absolute().as_uri() + "?mode=rw", uri=True,
                                         timeout=_BUSY_SECONDS, isolation_level=None)
            connection.execute("PRAGMA secure_delete = ON")
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and not connection.execute("SELECT 1 FROM sqlite_master").fetchone():
                for statement in _SCHEMA:
                    connection.execute(statement)
            elif version != SCHEMA_VERSION:
                raise ValueError("another version of ARC wrote it")
            self._drop_old(connection)
            yield connection
            connection.execute("COMMIT")
        except MemoryStoreError:  # the file is fine, but the change is not allowed
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError) as exc:
            raise MemoryStoreError(f"the history file {self.store_path} could not be used: {exc}") from exc
        finally:
            if connection is not None:
                connection.close()  # rolls back unless committed

    def _exists(self) -> bool:
        return os.path.lexists(self.store_path)

    @staticmethod
    def _keeping(connection: sqlite3.Connection) -> bool:
        return connection.execute("SELECT keeping FROM setting WHERE id = 1").fetchone() == (1,)

    @staticmethod
    def _drop_old(connection: sqlite3.Connection) -> None:
        connection.execute("DELETE FROM command WHERE started < ?", (time.time() - KEEP_DAYS * 86400,))
        connection.execute("DELETE FROM command WHERE id NOT IN (SELECT id FROM command ORDER BY id DESC LIMIT ?)",
                           (KEEP_COMMANDS,))

    @property
    def on(self) -> bool:
        if not self._exists():
            return False
        with self._open() as connection:
            return self._keeping(connection)

    def _create(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.store_path), exist_ok=True)
            os.close(os.open(self.store_path, os.O_CREAT | os.O_WRONLY, 0o600))
        except OSError as exc:
            raise MemoryStoreError(f"the history file could not be created ({exc}).") from exc

    def turn(self, on: bool) -> None:
        if not self._exists():
            if not on:
                return
            self._create()
        with self._open() as connection:
            connection.execute("UPDATE setting SET keeping = ? WHERE id = 1", (int(on is True),))

    def record(self, record: CommandRecord) -> bool:
        """Store one command. False if the history is off, also when another ARC window turned it off."""
        if not self._exists():
            return False
        with self._open() as connection:
            if not self._keeping(connection):
                return False
            connection.execute(
                "INSERT INTO command (started, typed, shortened, outcome, steps) VALUES (?, ?, ?, ?, ?)",
                (float(record.started), record.typed, int(record.shortened), record.outcome,
                 json.dumps([[step.what, step.outcome] for step in record.steps])))
            return True

    def recent(self, count: int) -> List[CommandRecord]:
        """The last ``count`` commands, oldest first."""
        if not self._exists():
            return []
        with self._open() as connection:
            rows = connection.execute("SELECT started, typed, shortened, outcome, steps FROM command"
                                      " ORDER BY id DESC LIMIT ?", (count,)).fetchall()
            return [_load(row) for row in reversed(rows)]

    def clear(self) -> int:
        """Delete every record. Returns how many there were."""
        if not self._exists():
            return 0
        with self._open() as connection:
            return connection.execute("DELETE FROM command").rowcount

    def runs_of(self, command: str) -> List[CommandRecord]:
        """The kept runs of exactly this command, oldest first."""
        return [r for r in self.recent(KEEP_COMMANDS) if r.typed == command and not r.shortened]

    # ---- routines ----

    def routines(self) -> Dict[str, str]:
        if not self._exists():
            return {}
        with self._open() as connection:
            return dict(check_routine(*row) for row in
                        connection.execute("SELECT name, command FROM routine ORDER BY name").fetchall())

    def add_routine(self, name: str, command: str) -> str:
        name, command = check_routine(name, command)
        if not self._exists():
            self._create()
        with self._open() as connection:
            if connection.execute("SELECT 1 FROM routine WHERE name = ?", (name,)).fetchone():
                raise MemoryStoreError(f"'{name}' is already a routine. Remove it first.")
            if connection.execute("SELECT count(*) FROM routine").fetchone()[0] >= MAX_ROUTINES:
                raise MemoryStoreError(f"there are already {MAX_ROUTINES} routines.")
            connection.execute("INSERT INTO routine VALUES (?, ?)", (name, command))
        return name

    def remove_routine(self, name: str) -> str:
        name = normal_name(name)
        if self._exists():
            with self._open() as connection:
                if connection.execute("DELETE FROM routine WHERE name = ?", (name,)).rowcount:
                    return name
        raise MemoryStoreError(f"'{name}' is not a routine.")
