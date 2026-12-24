"""
ARC file and folder actions - Milestone M11

Create a folder, move, rename and copy, inside approved folders only. Path rules and the operating system calls
are in file_access.py; design and threat model in docs/FILE_ACTIONS_DESIGN.md.

Each action works out its paths and the identity of what is there when it is validated, seals them, and works
them out again immediately before acting. Any difference stops it. The two steps are not atomic (see the design).
"""

import contextlib
import os
import shutil
from abc import abstractmethod
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

import file_access
from actions import Action, FileOpenAction, _compute_validation_seal, _verify_validation_seal
from executor import SUPPORTED_FILE_EXTENSIONS
from file_access import ApprovedFolders, FileAccessError, Identity, identity, is_inside, new_path, split_path
from models import ExpectedState, RiskLevel

# The action ExecutionEngine is running after the user's approval. execute() refuses without it, so a stray
# direct call changes nothing. A guard against mistakes, not isolation from code in this process.
_APPROVED_DISPATCH: ContextVar[Optional[Any]] = ContextVar("arc_file_dispatch", default=None)


@contextlib.contextmanager
def file_dispatch(action: Any) -> Iterator[None]:
    """Used by ExecutionEngine around the execute() of one approved action."""
    token = _APPROVED_DISPATCH.set(action)
    try:
        yield
    finally:
        _APPROVED_DISPATCH.reset(token)


# (source path, source identity, destination path, identity of the folder the destination is in)
_Change = Tuple[Optional[str], Optional[Identity], str, Identity]


class BaseFileAction(Action):
    """Shared binding of parameters, paths and identities. Subclasses say what changes and how."""

    kind = ""  # "create", "move" or "copy": which evidence proves the outcome

    def __init__(self, name: str, parameters: Dict[str, Any], approved_folders: Optional[ApprovedFolders]):
        super().__init__(name=name, parameters=parameters, risk_level=RiskLevel.MEDIUM)
        self.approved_folders = approved_folders if approved_folders is not None else ApprovedFolders()
        self._constructed_params = tuple(sorted(parameters.items()))
        self.source_path: Optional[str] = None
        self.destination_path: Optional[str] = None
        self._source_identity: Optional[Identity] = None
        self._parent_identity: Optional[Identity] = None
        self._validation_seal: Optional[str] = None

    @abstractmethod
    def _work_out(self) -> _Change:
        """Read the paths and check every rule. Raises FileAccessError."""

    @abstractmethod
    def _apply(self) -> str:
        """Make the change with the sealed paths and return what was done."""

    def _bound(self) -> _Change:
        return self.source_path, self._source_identity, self.destination_path, self._parent_identity

    def _seal_values(self) -> Tuple[Any, ...]:
        return (self._constructed_params, self._bound(), id(self.approved_folders), self.approved_folders.folders)

    def parameters_unchanged(self) -> bool:
        return isinstance(self.parameters, dict) and tuple(sorted(self.parameters.items())) == self._constructed_params

    def validate(self) -> Tuple[bool, str]:
        if not self.parameters_unchanged():
            return False, f"{self.name} parameters were modified after construction."
        already_bound = self._bound() != (None, None, None, None)
        if already_bound and not _verify_validation_seal(self, self._seal_values()):
            return False, f"{self.name} paths were set or modified outside validation."
        try:
            self.approved_folders.check_still_saved()
            change = self._work_out()
        except FileAccessError as exc:
            return False, str(exc)
        except OSError as exc:
            return False, f"{self.name} could not check the path ({exc})."
        if already_bound and change != self._bound():
            return False, "The file or folder changed after it was checked, so nothing was done."
        self.source_path, self._source_identity, self.destination_path, self._parent_identity = change
        self._validation_seal = _compute_validation_seal(self, self._seal_values())
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        if _APPROVED_DISPATCH.get() is not self:
            return False, f"{self.name} can only run through ExecutionEngine, after you approve it.", {}
        if self.destination_path is None:
            return False, f"{self.name} was not validated.", {}
        valid, message = self.validate()
        if not valid:
            return False, message, {}
        data = {"source": self.source_path, "destination": self.destination_path}
        try:
            return True, self._apply(), data
        except (OSError, FileAccessError) as exc:
            reason = file_access.explain(exc)
            return False, f"{self.name} did not complete: {reason}", {**data, "diagnostic": reason}

    def get_expected_state(self) -> ExpectedState:
        return ExpectedState(
            action_kind="file_change",
            file_change={"kind": self.kind, "source": self.source_path, "destination": self.destination_path,
                         "source_identity": self._source_identity},
            description=f"{self.name} result read back from disk.",
        )

    def observe(self) -> Tuple[bool, str]:
        exists = self.destination_path is not None and os.path.lexists(self.destination_path)
        return exists, f"Destination {'exists' if exists else 'does not exist'}."

    def rollback(self) -> Tuple[bool, str]:
        return False, "ARC does not undo file actions."


class FolderCreateAction(BaseFileAction):
    """Create one new folder in an existing approved folder."""

    kind = "create"

    def __init__(self, path: str, approved_folders: Optional[ApprovedFolders] = None):
        super().__init__("FolderCreate", {"path": path}, approved_folders)

    def _work_out(self) -> _Change:
        base, names = split_path(self.parameters["path"])
        if len(names) < 2:
            raise FileAccessError("Say where to create the folder, for example 'create a folder called Reports in "
                                  "Documents'.")
        parent = self.approved_folders.find_folder(base + os.sep.join(names[:-1]))
        return None, None, new_path(parent, names[-1]), identity(parent)

    def _apply(self) -> str:
        file_access.create_folder(self.destination_path)
        return f"Created folder '{self.destination_path}'."


class FileMoveAction(BaseFileAction):
    """Move a file or folder into an existing folder on the same drive, keeping its name."""

    kind = "move"

    def __init__(self, source: str, destination_folder: str, approved_folders: Optional[ApprovedFolders] = None):
        super().__init__("FileMove", {"source": source, "destination_folder": destination_folder}, approved_folders)

    def _work_out(self) -> _Change:
        source = self.approved_folders.find_movable(self.parameters["source"])
        folder = self.approved_folders.find_folder(self.parameters["destination_folder"])
        if is_inside(folder, source):
            raise FileAccessError(f"'{source}' cannot be moved into itself.")
        source_id, folder_id = identity(source), identity(folder)
        if source_id[1] != folder_id[1]:
            raise FileAccessError("ARC does not move things to another drive, because that means deleting the "
                                  "original. Copy the file instead.")
        return source, source_id, new_path(folder, os.path.basename(source)), folder_id

    def _apply(self) -> str:
        file_access.rename_no_replace(self.source_path, self.destination_path)
        return f"Moved '{self.source_path}' to '{self.destination_path}'."


class FileRenameAction(BaseFileAction):
    """Give a file or folder a new name in the same folder."""

    kind = "move"

    def __init__(self, source: str, new_name: str, approved_folders: Optional[ApprovedFolders] = None):
        super().__init__("FileRename", {"source": source, "new_name": new_name}, approved_folders)

    def _work_out(self) -> _Change:
        source = self.approved_folders.find_movable(self.parameters["source"])
        source_id, parent = identity(source), os.path.dirname(source)
        destination = new_path(parent, self.parameters["new_name"])
        new_extension = file_access.extension(destination)
        if source_id[0] == "file" and self.changes_extension(source, destination) \
                and new_extension not in SUPPORTED_FILE_EXTENSIONS:
            raise FileAccessError(f"ARC does not change a file's type to '{new_extension or 'none'}'. "
                                  "Keep the ending of the name.")
        return source, source_id, destination, identity(parent)

    @staticmethod
    def changes_extension(source: str, destination: str) -> bool:
        return file_access.extension(source) != file_access.extension(destination)

    def _apply(self) -> str:
        file_access.rename_no_replace(self.source_path, self.destination_path)
        return f"Renamed '{self.source_path}' to '{os.path.basename(self.destination_path)}'."


class FileCopyAction(BaseFileAction):
    """Copy one file into an existing folder, keeping its name."""

    kind = "copy"

    def __init__(self, source: str, destination_folder: str, approved_folders: Optional[ApprovedFolders] = None):
        super().__init__("FileCopy", {"source": source, "destination_folder": destination_folder}, approved_folders)

    def _work_out(self) -> _Change:
        source = self.approved_folders.find(self.parameters["source"])
        source_id = identity(source)
        if source_id[0] != "file":
            raise FileAccessError(f"'{source}' is a folder. ARC can only copy single files.")
        folder = self.approved_folders.find_folder(self.parameters["destination_folder"])
        destination = new_path(folder, os.path.basename(source))
        if shutil.disk_usage(folder).free < source_id[3]:
            raise FileAccessError(f"There is not enough free space for a copy of '{source}'.")
        return source, source_id, destination, identity(folder)

    def _apply(self) -> str:
        file_access.copy_no_replace(self.source_path, self.destination_path)
        return f"Copied '{self.source_path}' to '{self.destination_path}'."


FILE_ACTION_TYPES = (FolderCreateAction, FileMoveAction, FileRenameAction, FileCopyAction)


def check_steps_fit_together(steps: Sequence[Tuple[int, Any]]) -> None:
    """
    Every step of a chain is checked against the disk as it is before the chain. Refuses a chain in which that is
    wrong for a later step, because an earlier step moves its item away or takes its new name. ``steps`` are (step
    number, validated action). Raises FileAccessError.
    """
    changes: List[Tuple[int, BaseFileAction]] = []
    for number, action in steps:
        if isinstance(action, BaseFileAction):
            used, created = [p for p in (action.source_path, action.destination_path) if p], action.destination_path
        elif isinstance(action, FileOpenAction):
            used, created = [p for p in (action.resolved_path,) if p], None
        else:
            continue
        for earlier, change in changes:
            if change.kind == "move" and any(is_inside(path, change.source_path) for path in used):
                raise FileAccessError(f"step {number} uses '{change.source_path}', which step {earlier} moves or "
                                      "renames. Give the steps as separate commands.")
            if created and is_inside(created, change.destination_path):
                raise FileAccessError(f"step {number} needs the name '{change.destination_path}', which step "
                                      f"{earlier} already uses. Give the steps as separate commands.")
            source = action.parameters.get("source")
            if source and action.approved_folders.could_mean(source, change.destination_path):
                raise FileAccessError(f"'{source}' in step {number} could also mean the item that step {earlier} "
                                      "makes. Say which folder it is in, or give the steps as separate commands.")
        if created:
            changes.append((number, action))
