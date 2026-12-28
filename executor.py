"""
Action Executor for ARC Desktop Chatbot
Executes system actions (launch apps, open files, open websites)
"""

import ctypes
import ntpath
import os
import re
import shutil
import stat
import subprocess
import urllib.parse
from typing import Any, Dict, Tuple, Set, Optional, Sequence, List

from models import ExecutableIdentity, compute_executable_identity

# Explicit conservative allowlist of supported document, data, and media extensions
SUPPORTED_FILE_EXTENSIONS: Set[str] = {
    # Documents and text files
    ".txt",
    ".md",
    ".rtf",
    ".pdf",
    ".doc",
    ".docx",
    # Tabular and spreadsheets
    ".xls",
    ".xlsx",
    ".csv",
    # Presentations
    ".ppt",
    ".pptx",
    # Structured data and text configuration
    ".json",
    ".xml",
    ".log",
    # Raster image media (SVG excluded due to script-execution risk)
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".webp",
    # Audio and video media
    ".mp3",
    ".wav",
    ".mp4",
    ".avi",
}


def _has_control_chars(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def _has_ntfs_ads(raw_path: str) -> bool:
    """Detect NTFS Alternate Data Stream (:) suffixes beyond a legitimate drive-letter prefix."""
    if not raw_path or not isinstance(raw_path, str):
        return False
    stripped = raw_path.strip()
    if "%3a" in stripped.lower():
        return True
    for candidate in (stripped, urllib.parse.unquote(stripped)):
        _, tail = os.path.splitdrive(candidate)
        if ":" in tail:
            return True
    return False


_UWP_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}(?:![A-Za-z0-9][A-Za-z0-9._-]{0,99})?$")


def is_valid_uwp_app_id(app_id: str) -> bool:
    """Strictly validate UWP AppUserModelID syntax without shell metacharacters, traversal, or spaces."""
    if not isinstance(app_id, str):
        return False
    cleaned = app_id.strip()
    if not cleaned or _has_path_traversal(cleaned) or _has_ntfs_ads(cleaned) or _has_control_chars(cleaned):
        return False
    return bool(_UWP_APP_ID_RE.match(cleaned))


def _has_path_traversal(raw_path: str) -> bool:
    """Detect raw, mixed-separator, or URL-encoded parent-directory traversal segments."""
    if not raw_path or not isinstance(raw_path, str):
        return False
    lowered = raw_path.lower()
    if "%2e%2e" in lowered or "%252e%252e" in lowered:
        return True
    candidates = (
        raw_path,
        urllib.parse.unquote(raw_path),
        urllib.parse.unquote_plus(raw_path),
    )
    for cand in candidates:
        cand_lower = cand.lower()
        if "%2e%2e" in cand_lower:
            return True
        normalized_seps = cand.replace("/", "\\")
        for seg in normalized_seps.split("\\"):
            if seg == "..":
                return True
    return False


def _is_unc_or_device_path(raw_path: str) -> bool:
    """Detect UNC network paths and Windows NT/Win32 device namespace prefixes."""
    stripped = raw_path.strip()
    return (
        stripped.startswith("\\\\")
        or stripped.startswith("//")
        or stripped.startswith("\\??\\")
    )


def get_default_trusted_executable_roots() -> Tuple[str, ...]:
    """Return conservative trusted OS/application installation roots on Windows."""
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
    program_files = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    appdata = os.environ.get("APPDATA", "")
    program_data = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"

    raw_roots: List[str] = [windir, program_files, program_files_x86]
    if local_appdata:
        raw_roots.extend(
            [
                os.path.join(local_appdata, "Programs"),
                os.path.join(local_appdata, "Google", "Chrome", "Application"),
                os.path.join(local_appdata, "BraveSoftware", "Brave-Browser", "Application"),
                os.path.join(local_appdata, "Opera Software"),
                os.path.join(local_appdata, "AnthropicClaude"),  # the Claude app's older installer
                os.path.join(local_appdata, "Microsoft", "WindowsApps"),
            ]
        )
    if appdata:
        raw_roots.append(os.path.join(appdata, "Microsoft", "Windows", "Start Menu"))
    if program_data:
        raw_roots.append(os.path.join(program_data, "Microsoft", "Windows", "Start Menu"))

    seen: List[str] = []
    for root in raw_roots:
        if root and root.strip():
            canonical = os.path.normcase(os.path.realpath(os.path.abspath(root.strip())))
            if canonical not in seen:
                seen.append(canonical)
    return tuple(seen)


# The Windows tools that ARC itself starts, and their folder inside the Windows folder.
_WINDOWS_PROGRAMS = {
    "explorer.exe": "",
    "powershell.exe": r"System32\WindowsPowerShell\v1.0",
    "taskkill.exe": "System32",
    "tasklist.exe": "System32",
    "where.exe": "System32",
}


def windows_folder() -> str:
    """The Windows folder, as Windows gives it and not from an environment variable. Raises OSError if it gives none."""
    if os.name != "nt":
        return r"C:\Windows"  # only for tests on other systems
    found = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(found, len(found))
    if not 0 < length < len(found):
        raise OSError("Windows did not say where its folder is.")
    return found.value


def windows_program(name: str) -> str:
    """
    The full path of a Windows tool that ARC itself starts. Given a bare name, Windows looks in ARC's own folder and
    in the current folder first, so a file planted there would run instead. Raises KeyError for any other program.
    """
    return ntpath.join(windows_folder(), _WINDOWS_PROGRAMS[name], name)


def _is_unresolved_reparse_point(real_path: str) -> Tuple[bool, str]:
    """
    Detect unresolved symlinks, junctions, or Windows AppExecLink reparse points
    on a canonicalized path. Fails closed if os.lstat raises OSError.

    Known limitation: lstat-then-launch is not atomic (TOCTOU), same as existing
    revalidate-then-act checks.
    """
    try:
        st = os.lstat(real_path)
    except OSError as exc:
        return True, f"Failed to stat application path '{real_path}': {exc}"

    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    file_attrs = getattr(st, "st_file_attributes", None)
    if isinstance(file_attrs, int) and (file_attrs & reparse_flag):
        return True, f"Reparse point / AppExecLink executable path rejected: '{real_path}'."

    st_mode = getattr(st, "st_mode", 0)
    if (isinstance(st_mode, int) and stat.S_ISLNK(st_mode)) or os.path.islink(real_path):
        return True, f"Symbolic link executable path rejected: '{real_path}'."

    return False, ""


_LNK_CLSID = bytes.fromhex("0114020000000000c000000000000046")
_LNK_MAX_BYTES = 1 << 20


def read_shortcut_target_path(lnk_path: str) -> Optional[str]:
    """
    Minimal, read-only MS-SHLLINK parser (M6.7). Returns the shortcut's local target path, or None
    when it cannot be determined with confidence: malformed file, network (UNC) target, MSI
    "advertised" shortcut (HasDarwinID), IDList-only shortcut, or anything unexpected.

    Order: LinkInfo LocalBasePath(Unicode) + CommonPathSuffix, else the EnvironmentVariableDataBlock
    target (only when HasExpString is set, found by walking StringData and ExtraData blocks) expanded with
    ntpath.expandvars (%VAR% syntax). Callers must treat None as "not verifiable" and fail closed.
    The shell may resolve a shortcut differently (IDList first); callers must therefore launch the
    returned path themselves and never pass the .lnk to the shell (see AppLaunchAction). Shortcut arguments are not returned (documented residual). Reading the file and later
    launching it is not atomic (TOCTOU), like every revalidate-then-act check here.
    """
    import struct

    try:
        with open(lnk_path, "rb") as fh:
            data = fh.read(_LNK_MAX_BYTES + 1)
    except OSError:
        return None
    if len(data) > _LNK_MAX_BYTES or len(data) < 0x4C:
        return None
    try:
        if struct.unpack_from("<I", data, 0)[0] != 0x4C or data[4:20] != _LNK_CLSID:
            return None
        flags = struct.unpack_from("<I", data, 0x14)[0]
        if flags & 0x1000:  # HasDarwinID: advertised MSI shortcut, real target resolved by MSI at launch
            return None
        pos = 0x4C
        if flags & 0x1:  # HasLinkTargetIDList
            pos += 2 + struct.unpack_from("<H", data, pos)[0]

        def _cstr(off: int, unicode: bool) -> str:
            if unicode:
                end = off
                while end + 1 < len(data) and data[end:end + 2] != b"\x00\x00":
                    end += 2
                return data[off:end].decode("utf-16-le")
            end = data.index(b"\x00", off)
            return data[off:end].decode("mbcs" if os.name == "nt" else "latin-1")

        target: Optional[str] = None
        is_unicode = bool(flags & 0x80)
        if flags & 0x2 and not flags & 0x100:  # HasLinkInfo and not ForceNoLinkInfo
            li = pos
            li_size, li_hdr, li_flags = struct.unpack_from("<III", data, li)
            if li_size < 0x1C or li + li_size > len(data):
                return None
            if li_flags & 0x2:  # CommonNetworkRelativeLinkAndPathSuffix: network target
                return None
            if li_flags & 0x1:  # VolumeIDAndLocalBasePath
                base_off, _net_off, suffix_off = struct.unpack_from("<III", data, li + 0x10)
                base_u = suffix_u = 0
                if li_hdr >= 0x24:
                    base_u, suffix_u = struct.unpack_from("<II", data, li + 0x1C)
                base = _cstr(li + base_u, True) if base_u else _cstr(li + base_off, False)
                suffix = _cstr(li + suffix_u, True) if suffix_u else _cstr(li + suffix_off, False)
                target = base + suffix if base else None
            pos = li + li_size
        elif flags & 0x2:
            pos += struct.unpack_from("<I", data, pos)[0]  # skip LinkInfo even when ForceNoLinkInfo
        # Walk StringData structurally (audit H1: no raw byte search that could match inside Arguments).
        for bit in (0x4, 0x8, 0x10, 0x20, 0x40):  # Name, RelativePath, WorkingDir, Arguments, IconLocation
            if flags & bit:
                count = struct.unpack_from("<H", data, pos)[0]
                pos += 2 + count * (2 if is_unicode else 1)
        if pos > len(data):
            return None
        if target is None and flags & 0x200:  # HasExpString: EnvironmentVariableDataBlock must be present
            while pos + 8 <= len(data):
                block_size, block_sig = struct.unpack_from("<II", data, pos)
                if block_size < 4:
                    break  # TerminalBlock
                if pos + block_size > len(data):
                    return None
                if block_sig == 0xA0000001 and block_size == 0x314:
                    env_u = data[pos + 8 + 260: pos + 8 + 260 + 520]
                    raw = env_u.decode("utf-16-le", errors="strict").split("\x00", 1)[0]
                    if not raw:
                        raw = data[pos + 8: pos + 8 + 260].split(b"\x00", 1)[0].decode("latin-1")
                    # ntpath: shortcut env strings use %VAR% syntax on every host OS
                    import ntpath
                    target = ntpath.expandvars(raw) if raw else None
                    break
                pos += block_size
        if target:
            target = target.strip()
            # Real shortcuts (e.g. Windows PowerShell) store the env-block target in double quotes.
            if len(target) >= 2 and target[0] == target[-1] == '"':
                target = target[1:-1].strip()
        if not target or "%" in target or '"' in target:
            return None
        return target
    except (struct.error, ValueError, UnicodeDecodeError, IndexError):
        return None


def canonicalize_open_target(path: str) -> Tuple[bool, str, str]:
    """
    M7.2: resolve a file/folder open target through symlinks and junctions (``os.path.realpath``) and apply
    the extension allowlist to BOTH the name the user picked and the real target, so a ``report.pdf`` link
    pointing at ``evil.exe`` (or any non-allowlisted file) is rejected. Returns ``(ok, real_path, reason)``;
    callers must open ``real_path`` (or a path proven equal to it), never an unresolved link name.

    Folders are allowed (opened with explorer.exe). Windows cloud-file / OneDrive placeholders are reparse
    points that realpath does not redirect, so they keep working. Limitations: resolve-then-open is not
    atomic (the target can be swapped after this check; execute_file re-checks immediately before opening),
    and .lnk shortcut semantics are not involved because .lnk is not an allowlisted extension.
    """
    if not path or not isinstance(path, str):
        return False, "", "Invalid file path."
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError) as exc:
        return False, "", f"Could not resolve '{path}': {exc}"
    if os.path.isdir(real):
        return True, real, ""
    name_ext = os.path.splitext(path)[1].lower()
    if not name_ext and not os.path.lexists(path):
        # Pre-M7.2 validation semantics kept: a not-yet-existing extensionless target may be a folder.
        # It is not a link (nothing exists to link through); execute_file still refuses to startfile it.
        return True, real, ""
    real_ext = os.path.splitext(real)[1].lower()
    for label, ext in (("name", name_ext), ("link target", real_ext)):
        if not ext or ext not in SUPPORTED_FILE_EXTENSIONS:
            shown = ext or "(none)"
            return False, "", (
                f"Opening files with extension '{shown}' is not supported for security reasons "
                f"(checked the {label}: '{real if label == 'link target' else path}')."
            )
    return True, real, ""


def validate_trusted_executable_path(
    target_path: str,
    trusted_roots: Optional[Sequence[str]] = None,
) -> Tuple[bool, str, str]:
    """
    Canonicalize and validate an executable/shortcut path against trusted roots.
    Rejects traversal, UNC/device prefixes, relative paths, symlink/junction
    escapes outside trusted executable roots, and unresolved reparse points.
    The target must exist: a path that cannot be lstat'ed is rejected (fail closed).
    Returns (is_valid, canonical_real_path, rejection_reason).
    """
    if not target_path or not isinstance(target_path, str) or not target_path.strip():
        return False, "", "Empty or non-string application path."
    if _has_control_chars(target_path):
        return False, "", "Application path contains control characters."

    stripped = target_path.strip()
    if _is_unc_or_device_path(stripped):
        return False, "", f"UNC or device path rejected: '{stripped}'."
    if _has_path_traversal(stripped):
        return False, "", f"Path traversal sequence rejected: '{stripped}'."
    if _has_ntfs_ads(stripped):
        return False, "", f"NTFS Alternate Data Stream rejected: '{stripped}'."
    if not os.path.isabs(stripped):
        return False, "", f"Relative application path rejected: '{stripped}'."

    try:
        real_path = os.path.realpath(os.path.abspath(stripped))
    except OSError as exc:
        return False, "", f"Failed to canonicalize path '{stripped}': {exc}"

    if _is_unc_or_device_path(real_path):
        return False, "", f"Resolved path points to UNC or device namespace: '{real_path}'."

    norm_real = os.path.normcase(real_path)
    using_default_roots = trusted_roots is None
    roots = (
        get_default_trusted_executable_roots()
        if using_default_roots
        else tuple(
            os.path.normcase(os.path.realpath(os.path.abspath(r)))
            for r in trusted_roots
            if isinstance(r, str) and r.strip()
        )
    )

    if using_default_roots:
        windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
        win_temp = os.path.normcase(os.path.realpath(os.path.abspath(os.path.join(windir, "Temp"))))
        try:
            if os.path.commonpath([win_temp, norm_real]) == win_temp:
                return False, "", f"Executable path in Windows Temp directory is untrusted: '{real_path}'."
        except ValueError:
            pass

    for norm_root in roots:
        try:
            if os.path.commonpath([norm_root, norm_real]) == norm_root:
                is_reparse, reparse_reason = _is_unresolved_reparse_point(real_path)
                if is_reparse:
                    return False, "", reparse_reason
                return True, real_path, ""
        except ValueError:
            continue

    return False, "", f"Executable path escapes trusted roots: '{real_path}'."


def _is_console_program(path: str) -> bool:
    """True if the header of a Windows program says that it runs in a console window (PE subsystem 3)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0x3C)
            start = int.from_bytes(fh.read(4), "little")
            fh.seek(start)
            header = fh.read(94)
    except (OSError, ValueError, OverflowError):
        return False
    return header[:4] == b"PE\0\0" and header[92:94] == b"\x03\x00"


def outside_terminal(path: str) -> Dict[str, Any]:
    """
    Popen options that keep a started program out of ARC's own terminal. ARC shows plans and reads answers there, so
    a program that prints into it could hide or imitate a plan, and one that reads from it could take the answer.
    A console program gets its own window. Any other program gets no input or output, and also a new console: Windows
    ignores that for a program with windows, and it keeps out a console program whose header could not be read.

    Limit: any program can still attach to its parent's console on purpose (AttachConsole). ARC can't prevent that.
    """
    own_console = {"creationflags": getattr(subprocess, "CREATE_NEW_CONSOLE", 0)}
    if _is_console_program(path):
        return own_console
    return dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL) | own_console


class Executor:
    """Execute system actions"""

    def __init__(self, trusted_roots: Optional[Sequence[str]] = None):
        self._trusted_roots: Optional[Tuple[str, ...]] = (
            tuple(trusted_roots) if trusted_roots is not None else None
        )
        self.last_launch_pid: Optional[int] = None
        # The browser process that the last execute_website() started. Evidence only, like last_launch_pid.
        self.last_browser_process: Optional[subprocess.Popen] = None

    def prevalidate_launch_path(self, path: str) -> Tuple[bool, str, str]:
        """
        M6.9: apply THIS executor's own trusted roots to an absolute launch path, so callers can check in
        Phase 1 (before any chain side effect) the same root rule that ``execute_app`` enforces at
        dispatch. Returns ``(ok, canonical_path, reason)``. Read-only; launches nothing.

        Limitation: a check, not a lock. The file can change between this call and dispatch (TOCTOU);
        ``execute_app`` re-validates and re-checks identity immediately before launching.
        """
        return validate_trusted_executable_path(path, trusted_roots=self._trusted_roots)

    def execute_app(
        self,
        app_path: str,
        expected_identity: Optional[ExecutableIdentity] = None,
        folder: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Launch an application safely without shell invocation. ``folder`` is its only possible argument: the real path of
        an existing folder, for VS Code alone.

        Limitations:
            - Windows Store/UWP apps launch via ``explorer.exe shell:AppsFolder\\<id>``.
            - Shortcuts (``.lnk``) delegate to ``os.startfile`` after trusted-root validation.
            - Executables and PATH commands run via ``subprocess.Popen(..., shell=False)``
              with explicit argument lists; ``.bat``/``.cmd`` batch scripts that require a
              shell interpreter are explicitly rejected rather than falling back to
              ``shell=True``.
            - Directory-qualified paths must pass canonical trusted-root validation and,
              when supplied, on-disk ``expected_identity`` verification immediately before launch.
        """
        try:
            if not app_path or not isinstance(app_path, str) or not app_path.strip():
                return False, "Failed to launch application: Invalid application path."

            if _has_control_chars(app_path):
                return False, "Failed to launch application: Invalid application path: contains control characters."

            target = app_path.strip()
            target_lower = target.lower()

            if folder is not None:
                if os.path.basename(target_lower.replace("\\", "/")) != "code.exe":
                    return False, "Failed to launch application: only VS Code can be started with a folder."
                ok_folder, real_folder, reason = canonicalize_open_target(folder)
                if not ok_folder or real_folder != folder or not os.path.isabs(folder) or not os.path.isdir(folder) \
                        or _is_unc_or_device_path(folder):
                    return False, f"Failed to launch application: {reason or 'the folder changed.'}"

            # Check if this is a UWP app (marked with "uwp:" prefix)
            if target_lower.startswith("uwp:"):
                app_id = target[4:].strip()
                if not is_valid_uwp_app_id(app_id):
                    return False, "Failed to launch application: Invalid UWP application ID."

                # Launch UWP app via Windows shell:AppsFolder without shell=True
                subprocess.Popen([windows_program("explorer.exe"), f"shell:AppsFolder\\{app_id}"], shell=False, **outside_terminal(""))
                return True, "Launched UWP application"

            if _is_unc_or_device_path(target) or _has_path_traversal(target) or _has_ntfs_ads(target):
                return False, f"Failed to launch application: Unsafe application path '{target}'."

            if target_lower.endswith((".bat", ".cmd")):
                return False, (
                    f"Direct non-shell execution cannot launch batch script '{target}' without a shell."
                )

            has_dir_sep = ("\\" in target) or ("/" in target) or bool(os.path.splitdrive(target)[0])
            if has_dir_sep:
                ok_path, launch_target, reason = validate_trusted_executable_path(
                    target, trusted_roots=self._trusted_roots
                )
                if not ok_path:
                    return False, f"Failed to launch application: {reason}"
            else:
                resolved = shutil.which(target)
                if not resolved:
                    return False, f"Failed to launch application: unverified or missing bare executable '{target}'."
                # Also refuses a result without a folder, which an empty PATH entry can give.
                ok_res, launch_target, reason = validate_trusted_executable_path(
                    resolved, trusted_roots=self._trusted_roots
                )
                if not ok_res:
                    return False, f"Failed to launch application: {reason}"

            launch_lower = launch_target.lower()
            if launch_lower.endswith((".bat", ".cmd")):
                return False, (
                    f"Direct non-shell execution cannot launch batch script '{launch_target}' without a shell."
                )

            if expected_identity is not None:
                if not isinstance(expected_identity, ExecutableIdentity):
                    return False, "Failed to launch application: invalid executable identity binding."
                try:
                    current_identity = compute_executable_identity(launch_target)
                except (OSError, ValueError) as id_err:
                    return False, f"Failed to launch application: identity verification failed: {id_err}"
                if not expected_identity.matches(current_identity):
                    return False, (
                        "Failed to launch application: executable identity mismatch or modification detected before launch."
                    )

            # Windows shortcut launching
            if launch_lower.endswith(".lnk"):
                os.startfile(launch_target)
                return True, "Launched application"

            # Direct executable launching (preserves spaces & Unicode via argv list)
            proc = subprocess.Popen([launch_target, *([folder] if folder else [])], shell=False, **outside_terminal(launch_target))
            # M8.2: PID of the process ARC itself started (direct launches only; None for shortcuts, UWP and
            # URL handoffs). Best-effort evidence for binding "close it": same-process code can change it.
            pid = getattr(proc, "pid", None)
            self.last_launch_pid = pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None
            return True, "Launched application"
        except Exception as e:
            return False, f"Failed to launch application: {str(e)}"
    
    def execute_file(self, file_path: str) -> Tuple[bool, str]:
        """
        Open a file or folder with execution-boundary safety checks
        
        Args:
            file_path: Path to file or folder
            
        Returns:
            Tuple of (success, message)
        """
        try:
            if not file_path or not isinstance(file_path, str):
                return False, "Invalid file path."

            # M7.2 second-stage defense: re-resolve links immediately before opening, apply the extension
            # allowlist to the name AND the real target, and open the real target only.
            ok_target, real_path, reason = canonicalize_open_target(file_path)
            if not ok_target:
                return False, f"Execution blocked: {reason}"
            if os.path.normcase(real_path) != os.path.normcase(os.path.abspath(file_path)):
                return False, (
                    f"Execution blocked: '{file_path}' resolves through a link to '{real_path}'; "
                    "the target changed since validation."
                )

            # file_path is now proven to be its own real path (no link anywhere on it), so opening it is
            # opening exactly the checked target.
            # Check if target is a folder BEFORE opening
            if os.path.isdir(file_path):
                # For folders: use explorer.exe to bring window to foreground
                # This ensures File Explorer opens visibly, not in background
                subprocess.Popen([windows_program("explorer.exe"), file_path], shell=False, **outside_terminal(""))
                return True, f"Opened folder"

            ext = os.path.splitext(file_path)[1].lower()
            if not ext or ext not in SUPPORTED_FILE_EXTENSIONS:
                return False, f"Execution blocked: opening files with extension '{ext}' is not supported for security reasons."

            # For files: use os.startfile (opens with default application)
            os.startfile(file_path)
            return True, f"Opened file"
        except Exception as e:
            return False, f"Failed to open: {str(e)}"
    
    def execute_website(self, url: str, browser_path: str) -> Tuple[bool, str]:
        """
        Open a website in specified browser with execution-boundary safety checks
        
        Args:
            url: URL to open
            browser_path: Path to browser executable
            
        Returns:
            Tuple of (success, message)
        """
        self.last_browser_process = None
        try:
            if not url or not isinstance(url, str):
                return False, "Invalid URL provided."

            url_clean = url.strip()
            if url_clean.startswith("-") or url_clean.startswith("/"):
                return False, "Execution blocked: destination cannot be a command-line flag."

            parsed = urllib.parse.urlparse(url_clean)
            if parsed.scheme.lower() not in ("http", "https"):
                return False, f"Execution blocked: unauthorized URL scheme '{parsed.scheme}'."

            if not parsed.netloc or not parsed.hostname:
                return False, "Execution blocked: URL missing valid hostname."

            if parsed.hostname.startswith("-"):
                return False, "Execution blocked: hostname cannot start with '-'."

            try:
                if parsed.port is not None:
                    if not (1 <= parsed.port <= 65535):
                        return False, "Execution blocked: invalid port number in URL."
            except ValueError:
                return False, "Execution blocked: malformed port in URL."

            if any(ord(c) < 32 or ord(c) == 127 for c in url_clean):
                return False, "Execution blocked: URL contains control characters."

            if not browser_path or not isinstance(browser_path, str) or not browser_path.strip():
                return False, "Execution blocked: invalid browser path."
            browser_clean = browser_path.strip()
            if (
                _has_control_chars(browser_clean)
                or _is_unc_or_device_path(browser_clean)
                or _has_path_traversal(browser_clean)
                or _has_ntfs_ads(browser_clean)
            ):
                return False, "Execution blocked: unsafe browser executable path."

            has_browser_sep = ("\\" in browser_clean) or ("/" in browser_clean) or bool(os.path.splitdrive(browser_clean)[0])
            if has_browser_sep:
                ok_bp, launch_browser, bp_reason = validate_trusted_executable_path(
                    browser_clean, trusted_roots=self._trusted_roots
                )
                if not ok_bp:
                    return False, f"Execution blocked: {bp_reason}"
            else:
                resolved_b = shutil.which(browser_clean)
                if not resolved_b:
                    return False, f"Execution blocked: unverified bare browser executable '{browser_clean}'."
                ok_bp, launch_browser, bp_reason = validate_trusted_executable_path(
                    resolved_b, trusted_roots=self._trusted_roots
                )
                if not ok_bp:
                    return False, f"Execution blocked: {bp_reason}"

            # Without --new-window, so that an open browser gets a tab and not one more window: two windows of one
            # browser would leave "maximize brave" without a certain target (M46).
            # Pass argument list with shell=False (default) to prevent shell execution
            self.last_browser_process = subprocess.Popen(
                [launch_browser, url_clean], **outside_terminal(""))
            return True, f"Opened in browser"
        except Exception as e:
            return False, f"Failed to open website: {str(e)}"
