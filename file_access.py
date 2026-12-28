"""
ARC approved folders and strict file paths - Milestone M11

Decides where ARC may change files, reads the paths a command names, and performs the four changes ARC can
make: create a folder, move, rename and copy. Design and threat model: docs/FILE_ACTIONS_DESIGN.md.

Rules kept here:
  - Only paths inside an approved folder, reached without any link, are ever returned.
  - Nothing in this module deletes or replaces a file. The operating system refuses an existing destination
    atomically; ARC's own earlier check only gives a better message.
  - The list of approved folders changes only through ``ApprovedFolders.add`` and ``remove``, which arc.py
    calls for the person at the terminal. No intent, action or model output reaches them.

Limits: checking a path and then using it are two steps, so a process running as the same user could swap a
folder in between. Python attributes are not isolation: code in this process can edit the list.
"""

import contextlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

IS_WINDOWS = os.name == "nt"
MAX_REF_CHARS = 1000

# ("folder", device, id) or ("file", device, id, size, modified time in ns)
Identity = Tuple[Any, ...]


class FileAccessError(ValueError):
    """A path ARC will not act on. The message is written for the user."""


# ---- names and links -----------------------------------------------------------------------------------

_FORBIDDEN_NAME_CHARS = frozenset('<>:"/\\|?*')
_RESERVED_NAME = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9\u00b9\u00b2\u00b3])", re.IGNORECASE)


def check_name(name: str) -> None:
    """One file or folder name, by Windows rules on every platform."""
    if name in ("", ".", ".."):
        raise FileAccessError("The path has an empty part or a '.' or '..' part, which ARC does not follow.")
    if any(ch in _FORBIDDEN_NAME_CHARS or ord(ch) < 32 or 0x7F <= ord(ch) < 0xA0 or 0xD800 <= ord(ch) < 0xE000
           for ch in name):
        raise FileAccessError(f"'{name}' contains a character that is not allowed in a file or folder name.")
    if name != name.strip() or name.endswith("."):
        raise FileAccessError(f"'{name}' starts or ends with a space, or ends with a dot, which Windows drops.")
    if len(name) > 255:
        raise FileAccessError("A file or folder name is longer than 255 characters.")
    if _RESERVED_NAME.fullmatch(name.split(".")[0].rstrip()):
        raise FileAccessError(f"'{name}' is a reserved device name on Windows.")


def extension(path: str) -> str:
    """
    The file type as Windows reads it: everything from the last dot, lower-cased. os.path.splitext is not used
    because it says that ".exe" and "..exe" have no extension, and Windows runs both as programs.
    """
    _, dot, ending = os.path.basename(path).rpartition(".")
    return (dot + ending).lower() if dot else ""


def split_path(ref: Any) -> Tuple[str, List[str]]:
    """Split typed text into (drive or root, names). The first item is empty for a relative path."""
    if not isinstance(ref, str) or not ref.strip():
        raise FileAccessError("No file or folder was named.")
    text = ref.strip()
    if len(text) > MAX_REF_CHARS:
        raise FileAccessError("The path is too long.")
    if re.match(r"[\\/]{2}|\\\?\?\\", text):
        raise FileAccessError("Network and device paths are not supported.")
    base = ""
    if IS_WINDOWS and re.match(r"[A-Za-z]:[\\/]", text):
        base, text = text[0].upper() + ":\\", text[3:]
    elif text[0] in "\\/":
        if IS_WINDOWS:
            raise FileAccessError("A full path must start with a drive letter, such as C:\\.")
        base, text = "/", text[1:]
    names = re.split(r"[\\/]", text)
    if len(names) > 1 and names[-1] == "":
        names.pop()  # one trailing separator
    if base and names == [""]:
        names = []
    for name in names:
        check_name(name)
    return base, names


def is_redirect(st: os.stat_result) -> bool:
    """True for anything that leads elsewhere: symlinks, junctions, and every reparse point except cloud files."""
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_file_attributes", 0) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
        # IO_REPARSE_TAG_CLOUD and CLOUD_1..F: OneDrive files. They stay at this path.
        return (getattr(st, "st_reparse_tag", 0) & 0xFFFF0FFF) != 0x9000001A
    return False


def identity(path: str) -> Identity:
    """What is at ``path`` right now, without following a link."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise FileAccessError(f"'{path}' could not be read ({exc.strerror or exc}).") from exc
    if is_redirect(st):
        raise FileAccessError(f"'{path}' is a link, and ARC does not follow links when it changes files.")
    if stat.S_ISDIR(st.st_mode):
        return ("folder", int(st.st_dev), int(st.st_ino))
    if stat.S_ISREG(st.st_mode):
        return ("file", int(st.st_dev), int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
    raise FileAccessError(f"'{path}' is not a regular file or folder.")


def same_path(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def is_inside(path: str, folder: str) -> bool:
    """``path`` is ``folder`` or below it. Both must already be canonical."""
    try:
        return same_path(os.path.commonpath([os.path.normcase(path), os.path.normcase(folder)]), folder)
    except ValueError:  # different drives
        return False


# ---- places ARC never changes ---------------------------------------------------------------------------


def settings_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") if IS_WINDOWS else None
    if base:
        return os.path.join(base, "ARC")
    return str(Path.home() / (os.path.join("AppData", "Local", "ARC") if IS_WINDOWS else ".config/arc"))


def default_protected_folders() -> Tuple[str, ...]:
    """Windows, installed programs, application data, and ARC's own code, settings and Python."""
    places = [settings_dir(), os.path.dirname(os.path.abspath(__file__)),
              sys.prefix, sys.base_prefix, sys.exec_prefix]
    if getattr(sys, "frozen", False):
        places.append(os.path.dirname(os.path.abspath(sys.executable)))
    if IS_WINDOWS:
        for variable, fallback in (
            ("SystemRoot", r"C:\Windows"), ("ProgramFiles", r"C:\Program Files"),
            ("ProgramFiles(x86)", r"C:\Program Files (x86)"), ("ProgramW6432", r"C:\Program Files"),
            ("ProgramData", r"C:\ProgramData"), ("APPDATA", ""), ("LOCALAPPDATA", ""),
        ):
            places += [os.environ.get(variable, ""), fallback]
        places.append(str(Path.home() / "AppData"))
    else:
        places += ["/bin", "/boot", "/dev", "/etc", "/lib", "/proc", "/sbin", "/sys", "/usr"]
    return tuple(places)


@contextlib.contextmanager
def settings_lock(store_path: str) -> Iterator[None]:
    """
    Held while one settings file is read, changed and written, so that two ARC windows cannot undo each other's
    changes. The system frees it if ARC ends. Raises OSError if another ARC window holds it for several seconds.
    """
    os.makedirs(os.path.dirname(store_path), exist_ok=True)
    with open(os.path.join(os.path.dirname(store_path), "settings.lock"), "ab") as fh:
        if IS_WINDOWS:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)  # tries for 10 seconds
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if IS_WINDOWS:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def write_settings(store_path: str, data: Dict[str, Any]) -> None:
    """Replace one of ARC's own settings files in one step. Raises OSError, leaving the old file as it was."""
    folder = os.path.dirname(store_path)
    os.makedirs(folder, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=os.path.basename(store_path) + ".", suffix=".tmp", dir=folder)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    for tries_left in range(20, -1, -1):
        try:
            os.replace(temporary, store_path)  # never a user file
            return
        except PermissionError:  # on Windows, also while another ARC window is reading it
            if not tries_left:
                raise
            time.sleep(0.05)


# ---- approved folders -----------------------------------------------------------------------------------


class ApprovedFolders:
    """
    The folders the user lets ARC change files in, and the only way to turn typed text into a path for a file
    action. Empty unless folders are given or loaded. ``_trusted_roots`` is the list itself; the engine's
    action snapshots read that attribute, so a plan is bound to the list it was validated against.
    """

    def __init__(self, folders: Sequence[str] = (), protected: Optional[Sequence[str]] = None,
                 store_path: Optional[str] = None):
        self._protected = tuple(os.path.realpath(p) for p in
                                (default_protected_folders() if protected is None else protected) if p)
        self.store_path = store_path
        self.load_error: Optional[str] = None
        self._trusted_roots: Tuple[str, ...] = ()
        self._unavailable: Tuple[str, ...] = ()  # saved, but not usable now (for example a missing drive)
        for folder in folders:
            self._trusted_roots += (self.check_new(folder),)

    @classmethod
    def load(cls, store_path: Optional[str] = None, protected: Optional[Sequence[str]] = None) -> "ApprovedFolders":
        """
        Read the saved list. A damaged file means no folder is approved. A folder that is missing, is now a
        link or would not be accepted today is left out and reported.
        """
        path = store_path or os.path.join(settings_dir(), "approved_folders.json")
        approved = cls(protected=protected, store_path=path)
        approved.refresh()
        return approved

    def _saved(self) -> List[str]:
        """The list as it is on disk now. Raises FileAccessError if it cannot be read."""
        if not os.path.lexists(self.store_path):
            return []
        try:
            with open(self.store_path, encoding="utf-8") as fh:
                folders = json.load(fh)["approved_folders"]
            if not isinstance(folders, list) or not all(isinstance(f, str) for f in folders):
                raise ValueError("the list has the wrong format")
            return folders
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise FileAccessError(f"No folder is approved, because {self.store_path} could not be used: {exc}") from exc

    def refresh(self) -> None:
        """
        Read the saved list again, because another ARC window may have changed it. arc.py calls this before each
        command. Not during a plan: a plan is bound to the list that it was checked against (see check_still_saved).
        """
        if self.store_path is None:
            return
        self._trusted_roots, self._unavailable, self.load_error = (), (), None
        try:
            saved = self._saved()
        except FileAccessError as exc:
            self.load_error = str(exc)
            return
        problems = []
        for folder in saved:
            try:
                real = self.check_new(folder)
                if not same_path(real, folder):
                    raise FileAccessError(f"'{folder}' now leads to '{real}'.")
                self._trusted_roots += (real,)
            except FileAccessError as exc:
                self._unavailable += (folder,)
                problems.append(str(exc))
        if problems:
            self.load_error = "Some approved folders cannot be used right now: " + " ".join(problems)

    def check_still_saved(self) -> None:
        """Raises FileAccessError if another ARC window has removed a folder since the list was read."""
        if self.store_path is None:
            return
        saved = self._saved()
        for folder in self._trusted_roots:
            if not any(same_path(folder, f) for f in saved):
                raise FileAccessError(f"'{folder}' is no longer an approved folder, so nothing was done.")

    @property
    def folders(self) -> Tuple[str, ...]:
        return self._trusted_roots

    @property
    def is_set_up(self) -> bool:
        """The user has answered the first-start question or edited the list."""
        return self.store_path is not None and os.path.lexists(self.store_path)

    def _protected_by(self, path: str) -> Optional[str]:
        return next((p for p in self._protected if is_inside(path, p)), None)

    def check_new(self, path: Any) -> str:
        """The real path of a folder that may be approved, or FileAccessError."""
        base, names = split_path(path)
        if not base:
            raise FileAccessError("Give the full path of the folder, such as C:\\Users\\you\\Documents.")
        try:
            real = os.path.realpath(os.path.join(base, *names), strict=True)
        except OSError as exc:
            raise FileAccessError(f"'{path}' could not be opened ({exc.strerror or exc}).") from exc
        split_path(real)  # a mapped drive resolves to a network path, which is refused here
        if identity(real)[0] != "folder":
            raise FileAccessError(f"'{real}' is not a folder.")
        if os.path.dirname(real) == real:
            raise FileAccessError("A whole drive cannot be approved. Choose a folder on it.")
        for place in self._protected:
            if is_inside(real, place) or is_inside(place, real):
                raise FileAccessError(f"'{real}' cannot be approved, because it is, contains or is inside the "
                                      f"protected folder '{place}'.")
        if any(is_inside(real, folder) for folder in self._trusted_roots):
            raise FileAccessError(f"'{real}' is already approved.")
        return real

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        """Each change starts from the saved list, so that it does not undo what another ARC window saved."""
        if self.store_path is None:
            raise FileAccessError("This list of approved folders is not saved anywhere, so it cannot be changed.")
        try:
            with settings_lock(self.store_path):
                self.refresh()
                yield
        except OSError as exc:
            raise FileAccessError(f"The list of approved folders could not be saved ({exc}).") from exc

    def add(self, path: str) -> str:
        with self._changing():
            real = self.check_new(path)
            self._save(self._trusted_roots + (real,))
        return real

    def remove(self, path: str) -> str:
        with self._changing():
            match = next((f for f in self._trusted_roots + self._unavailable if same_path(f, path.strip())), None)
            if match is None:
                raise FileAccessError(f"'{path}' is not in the list of approved folders.")
            self._unavailable = tuple(f for f in self._unavailable if f != match)
            self._save(tuple(f for f in self._trusted_roots if f != match))
        return match

    def save(self) -> None:
        with self._changing():
            self._save(self._trusted_roots)

    def _save(self, folders: Tuple[str, ...]) -> None:
        """Write the list, then use it: a list that could not be saved is not used either. Only within _changing."""
        write_settings(self.store_path, {"approved_folders": list(folders + self._unavailable)})
        self._trusted_roots = folders
        self.load_error = None

    # ---- reading paths for file actions -----------------------------------------------------------------

    def _candidates(self, ref: str) -> List[Tuple[str, List[str]]]:
        """Every (approved folder, names below it) that the text could mean."""
        if not self._trusted_roots:
            raise FileAccessError(self.load_error or (
                "ARC may not change files yet, because you have not approved any folder. Type 'folders' to see how."))
        base, names = split_path(ref)
        found = []
        for root in self._trusted_roots:
            if base:
                full = os.path.join(base, *names)
                if is_inside(full, root):
                    depth = len(split_path(root)[1])
                    found.append((root, names[depth:]))
                continue
            if same_path(names[0], os.path.basename(root)):
                found.append((root, names[1:]))
            found.append((root, names))
        if not found:
            raise FileAccessError(f"'{ref}' is outside your approved folders ({', '.join(self._trusted_roots)}).")
        return found

    def could_mean(self, ref: str, path: str) -> bool:
        """True if ``ref`` would also find ``path``, once something is there."""
        return any(same_path(os.path.join(root, *names), path) for root, names in self._candidates(ref))

    def _walk(self, root: str, names: Sequence[str]) -> Optional[str]:
        """The real path of ``names`` below ``root``, or None if it does not exist. Refuses any link on the way."""
        if identity(root)[0] != "folder" or not same_path(os.path.realpath(root), root):
            raise FileAccessError(f"The approved folder '{root}' now leads somewhere else, so ARC will not use it.")
        path = root
        for name in names:
            path = os.path.join(path, name)
            try:
                if is_redirect(os.lstat(path)):
                    raise FileAccessError(f"'{path}' is a link, and ARC does not follow links when it changes files.")
            except (FileNotFoundError, NotADirectoryError):
                return None
            except OSError as exc:
                raise FileAccessError(f"'{path}' could not be read ({exc.strerror or exc}).") from exc
        real = os.path.realpath(path)  # true letter case and long names; no link is left to follow
        if not is_inside(real, root):
            raise FileAccessError(f"'{path}' leads outside the approved folder '{root}'.")
        place = self._protected_by(real)
        if place is not None:
            raise FileAccessError(f"'{real}' is inside the protected folder '{place}'.")
        return real

    def find(self, ref: str) -> str:
        """The one existing item ``ref`` names inside the approved folders."""
        matches: List[str] = []
        for root, names in self._candidates(ref):
            path = self._walk(root, names)
            if path is not None and not any(same_path(path, m) for m in matches):
                matches.append(path)
        if not matches:
            raise FileAccessError(f"Could not find '{ref}' in your approved folders "
                                  f"({', '.join(self._trusted_roots)}). Say which folder it is in.")
        if len(matches) > 1:
            raise FileAccessError(f"'{ref}' could mean {len(matches)} different items: {', '.join(matches)}. "
                                  "Say which folder it is in.")
        return matches[0]

    def find_folder(self, ref: str) -> str:
        path = self.find(ref)
        if identity(path)[0] != "folder":
            raise FileAccessError(f"'{path}' is a file, not a folder.")
        return path

    def find_movable(self, ref: str) -> str:
        """An item that may be moved or renamed: never an approved folder or one that contains it."""
        path = self.find(ref)
        for root in self._trusted_roots:
            if is_inside(root, path):
                raise FileAccessError(f"'{path}' is or contains an approved folder, so ARC will not move or rename it.")
        return path


def new_path(folder: str, name: str) -> str:
    """The path of a new item in ``folder``. Refuses a name that is already used there."""
    check_name(name)
    path = os.path.join(folder, name)
    if os.path.lexists(path):
        raise FileAccessError(f"'{path}' already exists, and ARC never replaces anything.")
    return path


# ---- the changes ----------------------------------------------------------------------------------------


def create_folder(path: str) -> None:
    """Create one folder. Raises OSError if the name is already used."""
    os.mkdir(path)


def rename_no_replace(source: str, destination: str) -> None:
    """Rename in one step. Raises OSError, changing nothing, if the destination exists or is on another drive."""
    if IS_WINDOWS:
        os.rename(source, destination)  # MoveFileExW without REPLACE_EXISTING or COPY_ALLOWED
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    at_fdcwd, no_replace = -100, 1
    if libc.renameat2(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), no_replace) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), source, None, destination)


def _copy_to_new_file(source: str, destination: str) -> None:
    """Copy contents to a name that must not exist."""
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes
        copy = ctypes.WinDLL("kernel32", use_last_error=True).CopyFileExW
        copy.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         wintypes.DWORD]
        copy.restype = wintypes.BOOL
        fail_if_exists, copy_symlink_itself = 0x1, 0x800
        # Keeps the Zone.Identifier stream, so a downloaded file stays marked as downloaded.
        if not copy(source, destination, None, None, None, fail_if_exists | copy_symlink_itself):
            raise ctypes.WinError(ctypes.get_last_error())
        return
    with open(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as reader, open(destination, "xb") as writer:
        shutil.copyfileobj(reader, writer)


def explain(exc: Exception) -> str:
    """Why a change did not happen, in words for the user."""
    if isinstance(exc, FileExistsError):
        return "something with that name already exists, and ARC never replaces anything."
    if getattr(exc, "winerror", None) == 32:
        return "another program has it open. Close it there and try again."
    if isinstance(exc, OSError):
        return f"{exc.strerror or exc}."
    return str(exc)


def copy_no_replace(source: str, destination: str) -> None:
    """
    Copy one file. The destination name appears only once the copy is complete. On failure an unfinished
    ``.arc-partial-`` file can remain; the error names it, because ARC never deletes files.
    """
    partial = f"{destination}.arc-partial-{secrets.token_hex(4)}"
    try:
        _copy_to_new_file(source, partial)
        rename_no_replace(partial, destination)
    except OSError as exc:
        if os.path.lexists(partial):
            raise FileAccessError(f"{explain(exc)} A leftover copy is at '{partial}'. You can delete it.") from exc
        raise


_USER_FOLDERS = {
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC", "Music": "4BD8D571-6D19-48D3-BE97-422220080E43",
}


def user_folders() -> Dict[str, str]:
    """Documents, Downloads and so on, where Windows really keeps them (OneDrive can move them)."""
    return {name: (_known_folder(guid) if IS_WINDOWS else None) or str(Path.home() / name)
            for name, guid in _USER_FOLDERS.items()}


def default_folder_suggestions() -> List[str]:
    """The folders offered on the first start."""
    folders = user_folders()
    return [folders[name] for name in ("Documents", "Downloads", "Desktop")]


def _known_folder(guid: str) -> Optional[str]:
    import ctypes
    import uuid
    folder_id = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
    found = ctypes.c_wchar_p()
    try:
        failed = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(found))
        return None if failed else found.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(found)
