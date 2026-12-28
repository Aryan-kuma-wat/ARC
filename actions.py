"""
ARC Behavioral Actions Layer - Milestone 1B
Abstract base class and concrete Action implementations with ExpectedState declarations.
"""

import hashlib
import hmac
import os
import re
import secrets
import time
from abc import ABC, abstractmethod
from typing import Tuple, Dict, Any, Optional, List, Callable, Sequence, TypeVar

_ACTION_VALIDATION_SECRET: bytes = secrets.token_bytes(32)


def _compute_validation_seal(action_obj: Any, core_values: Tuple[Any, ...]) -> str:
    """Compute per-interpreter HMAC binding validated action fields and dependencies."""
    payload = repr((id(action_obj), type(action_obj).__qualname__, core_values)).encode(
        "utf-8", errors="replace"
    )
    return hmac.new(_ACTION_VALIDATION_SECRET, payload, hashlib.sha256).hexdigest()


def _verify_validation_seal(action_obj: Any, core_values: Tuple[Any, ...]) -> bool:
    """Verify HMAC seal matches validated state; blocks pre-populated _constructed_* spoofing."""
    seal = getattr(action_obj, "_validation_seal", None)
    if not isinstance(seal, str) or not seal:
        return False
    expected = _compute_validation_seal(action_obj, core_values)
    return hmac.compare_digest(seal, expected)

from models import (
    RiskLevel, ExpectedState, WindowDisplayState, WindowInfo,
    ExpectedWindowState, EphemeralForegroundIdentity, validate_foreground_identity_object,
    ExecutableIdentity, compute_executable_identity,
)
from window_resolver import (
    IWindowResolver, WindowResolverError, is_app_popup, is_starting_store_app, require_window_resolver,
)

_T_RES = TypeVar("_T_RES")
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import SearchError, WebResolver
from app_closer import AppCloser
from close_authorization import dispatch_close_operation, verify_close_authorization
from executor import (
    Executor,
    SUPPORTED_FILE_EXTENSIONS,
    _is_unc_or_device_path,
    canonicalize_open_target,
    is_valid_uwp_app_id,
    read_shortcut_target_path,
    validate_trusted_executable_path,
)
import urllib.parse

# Prohibited dangerous / internal URL schemes
FORBIDDEN_URL_SCHEMES = (
    "javascript:", "file:", "data:", "vbscript:",
    "about:", "chrome:", "edge:", "brave:", "opera:", "blob:"
)

# Static application to process name mappings (sourced from AppCloser.DEFAULT_PROCESS_NAME_MAP)
STATIC_PROCESS_NAME_MAP = dict(AppCloser.DEFAULT_PROCESS_NAME_MAP)

POSITIONAL_OR_RELATIONAL_WINDOW_WORDS = frozenset({
    "right",
    "left",
    "next",
    "other",
    "this",
    "that",
    "previous",
})


def is_positional_or_relational_window_target(
    target: Any,
    *,
    allow_contextual_demonstrative_window: bool = False,
) -> bool:
    """
    Return True if `target` is a positional or relational word (or '<det> <word> window')
    that must never be used as a desktop window search query.
    """
    if not isinstance(target, str):
        return False
    norm = re.sub(r"\s+", " ", target.strip()).lower()
    if not norm:
        return False
    if allow_contextual_demonstrative_window and norm in ("this window", "that window"):
        return False
    if norm in POSITIONAL_OR_RELATIONAL_WINDOW_WORDS:
        return True
    stripped = norm
    if stripped.startswith(("the ", "a ", "an ")):
        stripped = stripped.split(" ", 1)[1].strip()
    if stripped.endswith(" windows"):
        stripped = stripped[:-8].strip()
    elif stripped.endswith(" window"):
        stripped = stripped[:-7].strip()
    elif stripped.startswith("window "):
        stripped = stripped[7:].strip()
    return stripped in POSITIONAL_OR_RELATIONAL_WINDOW_WORDS


def tokenize_window_text(text: Any) -> List[str]:
    """Tokenize window titles into whole-word tokens preserving '++', '#', and dotted stems."""
    if not isinstance(text, str) or not text:
        return []
    return re.findall(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*(?:\+\+|#+)?", text.lower())


# M6.6: launcher images that legitimately hand off to the mapped process image
# (e.g. System32\calc.exe starts the packaged CalculatorApp.exe).
_LAUNCHER_IMAGE_ALIASES: Dict[str, frozenset] = {
    # win32calc.exe: classic Calculator shipped on Windows Server (seen on windows-latest Start Menu).
    "calculatorapp.exe": frozenset({"calc.exe", "win32calc.exe"}),
}


# M6.6: Store package-family prefixes a known app may legitimately resolve to (as "uwp:<AUMID>").
# Each entry is a full PackageFamilyName (name + publisher hash) followed by "!", so a look-alike
# package from another publisher ("microsoft.windowsnotepad_evil!App") does not match (audit G1).
_ALLOWED_UWP_PACKAGE_PREFIXES: Dict[str, frozenset] = {
    "calculatorapp.exe": frozenset({"microsoft.windowscalculator_8wekyb3d8bbwe!"}),
    "systemsettings.exe": frozenset({"windows.immersivecontrolpanel_cw5n1h2txyewy!"}),
    "mspaint.exe": frozenset({"microsoft.paint_8wekyb3d8bbwe!"}),
    "notepad.exe": frozenset({"microsoft.windowsnotepad_8wekyb3d8bbwe!"}),
    "snippingtool.exe": frozenset({"microsoft.screensketch_8wekyb3d8bbwe!"}),
    "ms-teams.exe": frozenset({"msteams_8wekyb3d8bbwe!"}),
    "whatsapp.root.exe": frozenset({"5319275a.whatsappdesktop_cv1g1gvanyjgm!"}),
    "windowscamera.exe": frozenset({"microsoft.windowscamera_8wekyb3d8bbwe!"}),
    # Launch only: the new Outlook is olk.exe, so "outlook" in a window command still means the classic one.
    "outlook.exe": frozenset({"microsoft.outlookforwindows_8wekyb3d8bbwe!"}),
    # The second id is the older installer's. It has no publisher hash, and a program that runs as the user could claim it.
    "claude.exe": frozenset({"claude_pzs8sxrjxfjjc!", "com.squirrel.anthropicclaude.claude"}),
    "spotify.exe": frozenset({"spotifyab.spotifymusic_zpdnekdrzrea0!"}),
}


def _known_app_target_binding_error(
    app_name: Optional[str],
    target: str,
    trusted_roots: Optional[Sequence[str]] = None,
) -> Optional[str]:
    """
    M6.6 resolver authenticity for known apps (fail closed). Returns an error string, or None if allowed.

    For an app in the static allowlist the resolved target must be one of:
      - an .exe whose basename is an allowlisted image (mapped process image or launcher alias);
      - a "uwp:" AUMID whose package family starts with an allowlisted prefix for that image;
      - a .lnk shortcut whose own local target (MS-SHLLINK LocalBasePath / env block) is readable,
        is an allowlisted image, and passes trusted-path validation (M6.7). Unreadable, advertised
        (MSI), network or IDList-only shortcuts are rejected. Shortcut arguments are not inspected.
    Any other form (.com, .scr, .bat, extensionless, "notepad.exe.com", unlisted uwp ids) is rejected.
    Unknown apps (not in the allowlist) are not bound.
    """
    expected = _expected_launch_images(app_name)
    if expected is None:
        return None
    cleaned = (target or "").strip()
    lower = cleaned.lower()
    if lower.startswith("uwp:"):
        app_id = lower[4:].strip()
        # Same syntax check the Executor applies at dispatch, now in Phase 1 (audit G2).
        if not is_valid_uwp_app_id(cleaned[4:].strip()):
            return f"Resolved Store app id '{cleaned}' is malformed."
        prefixes = frozenset().union(*(_ALLOWED_UWP_PACKAGE_PREFIXES.get(img, frozenset()) for img in expected))
        # A package id ends with "!" and any app in the package fits. Anything else is one app's whole id.
        if any(app_id.startswith(pfx) if pfx.endswith("!") else app_id == pfx for pfx in prefixes):
            return None
        return f"Resolved Store app '{cleaned}' is not an allowed package for '{app_name}'."
    if lower.endswith(".lnk"):
        lnk_target = read_shortcut_target_path(cleaned)
        if not lnk_target:
            return f"Shortcut target for '{app_name}' could not be verified: '{cleaned}'."
        lnk_image = os.path.basename(lnk_target.replace("\\", "/")).lower()
        if not lnk_target.lower().endswith(".exe") or lnk_image not in expected:
            return (
                f"Shortcut for '{app_name}' points to '{lnk_image}', not an allowed image "
                f"(expected one of {sorted(expected)})."
            )
        ok_target, _, target_reason = validate_trusted_executable_path(lnk_target, trusted_roots=trusted_roots)
        if not ok_target:
            return f"Shortcut target for '{app_name}' rejected: {target_reason}"
        return None
    image = os.path.basename(cleaned.replace("\\", "/")).lower()
    if lower.endswith(".exe") and image in expected:
        return None
    return (
        f"Resolved executable '{image}' is not an allowed image for '{app_name}' "
        f"(expected one of {sorted(expected)})."
    )


def _expected_launch_images(app_name: Optional[str]) -> Optional[frozenset]:
    """
    Allowlisted executable image names for a known app (M6.6, resolver authenticity).

    Derived only from the module-level STATIC_PROCESS_NAME_MAP and canonical aliases, never from an
    injected resolver or closer, so a forged resolver cannot redefine what "notepad" may launch.
    Returns None for apps outside the allowlist (no binding is enforced for them).
    """
    if not app_name or not isinstance(app_name, str):
        return None
    app_lower = re.sub(r"\s+", " ", app_name.strip()).lower()
    canonical = AppResolver.CANONICAL_APP_ALIASES.get(app_lower, app_lower)
    proc = STATIC_PROCESS_NAME_MAP.get(app_lower) or STATIC_PROCESS_NAME_MAP.get(canonical)
    if not proc:
        return None
    proc_lower = proc.lower()
    return frozenset({proc_lower}) | _LAUNCHER_IMAGE_ALIASES.get(proc_lower, frozenset())


def _resolve_process_name(app_name: Optional[str], closer: Optional[AppCloser] = None) -> Optional[str]:
    """Helper to resolve app name to process name via allowlisted process map and canonical aliases."""
    if not app_name or not isinstance(app_name, str):
        return None
    if closer is not None and isinstance(getattr(closer, "process_name_map", None), dict):
        return closer.resolve_app_name_to_process(app_name)
    app_lower = re.sub(r"\s+", " ", app_name.strip()).lower()
    if not app_lower or re.search(r"\btabs?\b", app_lower):
        return None
    canonical = AppResolver.CANONICAL_APP_ALIASES.get(app_lower, app_lower)
    if app_lower in STATIC_PROCESS_NAME_MAP:
        return STATIC_PROCESS_NAME_MAP[app_lower]
    if canonical in STATIC_PROCESS_NAME_MAP:
        return STATIC_PROCESS_NAME_MAP[canonical]
    if app_lower.endswith(".exe") and " " not in app_lower:
        for known_proc in STATIC_PROCESS_NAME_MAP.values():
            if known_proc.lower() == app_lower:
                return known_proc
    return None


def window_matches_target(
    window: WindowInfo,
    target: str,
    resolved_proc_name: Optional[str] = None,
    match_mode: str = "process",
) -> bool:
    """
    Match a WindowInfo against `target` strictly by process identity (`match_mode='process'`)
    or explicit title matching (`match_mode='title'`, exact or whole-word title tokens).
    Never matches raw substrings or positional/relational words, and never falls back to
    title matching in 'process' mode.
    """
    if match_mode not in ("process", "title"):
        return False
    if not isinstance(target, str) or not target.strip():
        return False
    target_clean = re.sub(r"\s+", " ", target.strip())
    target_low = target_clean.lower()
    if is_positional_or_relational_window_target(target_clean):
        return False

    proc_cand = resolved_proc_name
    if not isinstance(proc_cand, str) or not proc_cand.strip():
        raw_wp = getattr(window, "process_name", None)
        proc_cand = raw_wp if isinstance(raw_wp, str) and raw_wp.strip() else None
    win_proc_base = os.path.basename(proc_cand.strip()).lower() if proc_cand else None

    # Product rule: "Visual Studio" and "Visual Studio Code" are distinct products.
    if target_low in ("visual studio", "microsoft visual studio"):
        if win_proc_base == "code.exe" or "code" in tokenize_window_text(window.title or ""):
            return False

    if match_mode == "process":
        expected_proc = _resolve_process_name(target_clean)
        if expected_proc is None:
            return False
        expected_proc_low = expected_proc.lower()
        if win_proc_base is not None:
            return win_proc_base == expected_proc_low
        _, app_part = BaseWindowAction._split_caption_parts(window.title or "")
        if app_part:
            caption_proc = _resolve_process_name(app_part)
            if caption_proc is not None:
                return caption_proc.lower() == expected_proc_low
        return False

    title_clean = re.sub(r"\s+", " ", (window.title or "").strip()).lower()
    if not title_clean:
        return False
    if title_clean == target_low:
        return True
    q_tokens = tokenize_window_text(target_clean)
    t_tokens = tokenize_window_text(window.title or "")
    if not q_tokens or not t_tokens or len(q_tokens) > len(t_tokens):
        return False
    span = len(q_tokens)
    return any(t_tokens[i : i + span] == q_tokens for i in range(len(t_tokens) - span + 1))


class Action(ABC):
    """Abstract base class for executable ARC actions"""

    def __init__(self, name: str, parameters: Dict[str, Any], risk_level: RiskLevel = RiskLevel.LOW):
        self.name = name
        self.parameters = parameters
        self.risk_level = risk_level

    @abstractmethod
    def validate(self) -> Tuple[bool, str]:
        """Validate action parameters and execution prerequisites"""
        pass

    @abstractmethod
    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        """Perform the action and return (success, message, result_data)"""
        pass

    @abstractmethod
    def observe(self) -> Tuple[bool, str]:
        """Perform basic post-execution observation"""
        pass

    @abstractmethod
    def get_expected_state(self) -> ExpectedState:
        """Return expected system state invariants after action executes"""
        pass

    @abstractmethod
    def rollback(self) -> Tuple[bool, str]:
        """Rollback interface for future undo capabilities"""
        pass


class AppLaunchAction(Action):
    """Action to launch an application, or VS Code with one folder (M46). No other app and no other argument."""

    def __init__(self, app_name: str, app_resolver: Optional[AppResolver] = None, executor: Optional[Executor] = None,
                 app_closer: Optional[AppCloser] = None, folder: Optional[str] = None,
                 file_resolver: Optional[FileResolver] = None):
        super().__init__(name="AppLaunch", parameters={"app_name": app_name, **({"folder": folder} if folder else {})},
                         risk_level=RiskLevel.LOW)
        self.file_resolver = file_resolver
        self.resolved_folder: Optional[str] = None
        self._constructed_folder = folder or None
        self._constructed_resolved_folder: Optional[str] = None
        self.app_resolver = app_resolver or AppResolver()
        self.executor = executor
        self.app_closer = app_closer
        self.resolved_path: Optional[str] = None
        self._constructed_app_name = app_name
        self._constructed_resolved_path: Optional[str] = None
        self._constructed_exec_identity: Optional[ExecutableIdentity] = None
        self._validation_seal: Optional[str] = None

    def _seal_values(self) -> Tuple[Any, ...]:
        return (
            self._constructed_app_name,
            self._constructed_resolved_path,
            self._constructed_exec_identity,
            self._constructed_folder,
            self._constructed_resolved_folder,
            id(self.executor),
            id(self.app_resolver),
        )

    def _folder_now(self) -> Tuple[Optional[str], str]:
        """(the real path of the folder to open or None, why not)."""
        if self.parameters.get("folder") != self._constructed_folder:
            return None, "The folder to open was modified after construction."
        if self._constructed_folder is None:
            return None, ""
        if _expected_launch_images(self._constructed_app_name) != frozenset({"code.exe"}):
            return None, "ARC can open a folder only in VS Code."
        found = (self.file_resolver or FileResolver()).resolve(self._constructed_folder)
        if not found or not os.path.isdir(found):
            return None, f"Could not find the folder '{self._constructed_folder}'."
        ok, real, reason = canonicalize_open_target(found)
        if ok and _is_unc_or_device_path(real):
            return None, "ARC can open only a folder on this computer in VS Code."
        return (real, "") if ok else (None, reason)

    def _trusted_roots_for_resolver(self) -> Optional[Tuple[str, ...]]:
        roots = getattr(self.app_resolver, "_trusted_roots", None)
        if isinstance(roots, (tuple, list)):
            return tuple(roots)
        exec_roots = getattr(self.executor, "_trusted_roots", None)
        if isinstance(exec_roots, (tuple, list)):
            return tuple(exec_roots)
        return None

    def _canonicalize_and_bind_resolved_app(self, resolved: str) -> Tuple[bool, str, Optional[str], Optional[ExecutableIdentity]]:
        if not resolved or not isinstance(resolved, str) or not resolved.strip():
            return False, "Resolved application path cannot be empty.", None, None
        cleaned = resolved.strip()
        if cleaned.lower().startswith("uwp:"):
            return True, "", cleaned, None
        has_dir_sep = ("\\" in cleaned) or ("/" in cleaned) or bool(os.path.splitdrive(cleaned)[0])
        if not has_dir_sep:
            return True, "", cleaned, None
        ok_path, real_path, reason = validate_trusted_executable_path(
            cleaned, trusted_roots=self._trusted_roots_for_resolver()
        )
        if not ok_path:
            return False, f"Resolved application path rejected: {reason}", None, None
        if real_path.lower().endswith(".lnk"):
            # M6.7 (audit H1) / M6.8: never hand a shortcut to the shell, for known AND unknown apps.
            # Convert it to the verified .exe target here (Phase 1 and Phase 2) and launch THAT binary
            # via Popen, so what was checked is exactly what runs; shortcut IDList, arguments and
            # working dir are ignored. A shortcut whose target cannot be read (advertised MSI, IDList-only,
            # network, unexpanded env var) is rejected (fail closed). Known apps are additionally bound
            # to their allowlisted images by _known_app_target_binding_error.
            lnk_target = read_shortcut_target_path(real_path)
            if not lnk_target:
                return False, f"Shortcut target could not be verified: '{real_path}'.", None, None
            ok_path, real_path, reason = validate_trusted_executable_path(
                lnk_target, trusted_roots=self._trusted_roots_for_resolver()
            )
            if not ok_path:
                return False, f"Shortcut target rejected: {reason}", None, None
            if not real_path.lower().endswith(".exe"):
                return False, f"Shortcut target is not an executable: '{real_path}'.", None, None
        if self.executor is not None:
            # M6.9 (audit D1 fail-late): the resolver's roots chose the path above, but the executor that
            # will dispatch it enforces ITS OWN roots. Apply them here too, so a resolver advertising
            # widened roots is rejected in Phase 1, before any earlier chain step runs, not at dispatch.
            # Any injected executor must answer this check (fail closed); a missing executor is refused
            # by execute() itself, which never dispatches without one.
            check = getattr(self.executor, "prevalidate_launch_path", None)
            if not callable(check):
                return False, "Executor cannot check launch paths against its trusted roots.", None, None
            try:
                answer = check(real_path)
            except Exception as exc:  # fail closed: an executor that cannot answer has not approved the path
                return False, f"Resolved application path could not be checked by the executor: {exc}", None, None
            if not (isinstance(answer, tuple) and len(answer) == 3):
                return False, "Resolved application path check returned a malformed answer.", None, None
            ok_exec, exec_real, exec_reason = answer
            if ok_exec is not True or not isinstance(exec_real, str):
                return False, f"Resolved application path rejected by executor: {exec_reason}", None, None
            if exec_real != real_path:
                return False, (
                    f"Resolved application path canonicalizes differently for the executor: "
                    f"'{real_path}' vs '{exec_real}'."
                ), None, None
        try:
            exec_id = compute_executable_identity(real_path)
        except (OSError, ValueError) as exc:
            return False, f"Failed to compute executable identity for '{real_path}': {exc}", None, None
        return True, "", real_path, exec_id

    def validate(self) -> Tuple[bool, str]:
        if not isinstance(self.parameters, dict):
            return False, "Invalid AppLaunch parameters: expected dict."
        raw_app = self.parameters.get("app_name")
        if raw_app != self._constructed_app_name:
            return False, "Application launch target was modified after construction."
        app_name = raw_app.strip() if isinstance(raw_app, str) else ""
        if not app_name:
            return False, "Application name cannot be empty."

        resolved = self.app_resolver.resolve(app_name)
        if not resolved:
            return False, f"Could not find application '{app_name}'. Make sure it's installed."
        ok_bind, bind_msg, canonical_resolved, exec_id = self._canonicalize_and_bind_resolved_app(resolved)
        if not ok_bind or canonical_resolved is None:
            return False, bind_msg
        # M6.6: a known app may only resolve to its allowlisted executable image. Runs in Phase 1
        # (whole-chain prevalidation), so a substituted binary is rejected before any side effect.
        binding_error = _known_app_target_binding_error(
            app_name, canonical_resolved, trusted_roots=self._trusted_roots_for_resolver()
        )
        if binding_error is not None:
            return False, binding_error
        if self._constructed_resolved_path is not None and canonical_resolved != self._constructed_resolved_path:
            return False, "Application resolved path changed after initial validation."
        if (
            self._constructed_exec_identity is not None
            and exec_id is not None
            and not self._constructed_exec_identity.matches(exec_id)
        ):
            return False, "Application executable identity changed after initial validation."
        folder, folder_error = self._folder_now()
        if folder_error:
            return False, folder_error
        if self._constructed_resolved_folder is not None and folder != self._constructed_resolved_folder:
            return False, "The folder to open changed after initial validation."
        self.resolved_folder = self._constructed_resolved_folder = folder
        self.resolved_path = canonical_resolved
        self._constructed_resolved_path = canonical_resolved
        self._constructed_exec_identity = exec_id
        self._validation_seal = _compute_validation_seal(self, self._seal_values())
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        if self.executor is None:
            return False, "Missing execution dependency: Executor is required.", {}
        if not isinstance(self.parameters, dict):
            return False, "Invalid AppLaunch parameters: expected dict.", {}
        raw_app = self.parameters.get("app_name")
        if raw_app != self._constructed_app_name:
            return False, "Application launch target was modified after construction.", {}
        app_name = raw_app.strip() if isinstance(raw_app, str) else ""
        if self._constructed_resolved_path is None:
            if self.resolved_path is not None:
                return False, "Application resolved path was populated before validation.", {}
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        else:
            if not _verify_validation_seal(self, self._seal_values()):
                return False, "AppLaunch validation integrity seal missing or invalid.", {}
            if self.resolved_path != self._constructed_resolved_path:
                return False, "Application resolved path was modified after validation.", {}
            re_resolved = self.app_resolver.resolve(app_name)
            if not re_resolved:
                return False, "Application resolved path failed pre-dispatch verification.", {}
            ok_bind, bind_msg, canonical_re_resolved, exec_id = self._canonicalize_and_bind_resolved_app(re_resolved)
            if not ok_bind or canonical_re_resolved != self._constructed_resolved_path:
                return False, bind_msg or "Application resolved path failed pre-dispatch verification.", {}
            if self._constructed_exec_identity is not None:
                if exec_id is None or not self._constructed_exec_identity.matches(exec_id):
                    return False, "Application executable identity mismatch before dispatch.", {}

        if self._constructed_exec_identity is not None:
            try:
                live_id = compute_executable_identity(self._constructed_resolved_path)
            except (OSError, ValueError) as exc:
                return False, f"Application executable identity verification failed: {exc}", {}
            if not self._constructed_exec_identity.matches(live_id):
                return False, "Application executable on disk changed before dispatch.", {}

        folder, folder_error = self._folder_now()
        if folder_error or folder != self._constructed_resolved_folder or folder != self.resolved_folder:
            return False, folder_error or "The folder to open changed after validation.", {}

        try:
            self.executor.last_launch_pid = None  # M8.2: never report a PID left over from an earlier launch
        except Exception:
            pass
        with_folder = {"folder": folder} if folder else {}
        success, message = self.executor.execute_app(self._constructed_resolved_path, **with_folder)
        if success:
            result_data: Dict[str, Any] = {"app_path": self._constructed_resolved_path, "app_name": app_name}
            launched_pid = getattr(self.executor, "last_launch_pid", None)
            if isinstance(launched_pid, int) and not isinstance(launched_pid, bool) and launched_pid > 0:
                result_data["launched_pid"] = launched_pid
            if isinstance(self._constructed_resolved_path, str) and self._constructed_resolved_path.lower().startswith("uwp:"):
                uwp_meta = AppResolver.parse_uwp_app_id(self._constructed_resolved_path)
                if uwp_meta:
                    result_data["uwp_app_id"] = uwp_meta.get("app_id")
                    result_data["uwp_package_family"] = uwp_meta.get("package_family")
            return True, f"Opening {app_name}...", result_data
        return False, f"Error opening {app_name}: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        app_name = self.parameters.get("app_name", "")
        if not self.resolved_path:
            self.resolved_path = self.app_resolver.resolve(app_name)

        proc_name: Optional[str] = None
        is_uwp = bool(isinstance(self.resolved_path, str) and self.resolved_path.lower().startswith("uwp:"))
        uwp_app_id: Optional[str] = None
        uwp_package_family: Optional[str] = None
        uwp_display_name: Optional[str] = None
        uwp_keywords: Tuple[str, ...] = ()

        # 1. Derive identity from resolved target if available
        if self.resolved_path:
            if is_uwp:
                uwp_meta = AppResolver.parse_uwp_app_id(self.resolved_path)
                if uwp_meta:
                    uwp_app_id = uwp_meta.get("app_id")
                    uwp_package_family = uwp_meta.get("package_family")
                uwp_display_name = self.app_resolver.get_uwp_display_name(self.resolved_path) or (app_name.strip() or None)

                kw_candidates: List[str] = []
                if uwp_display_name:
                    kw_candidates.append(uwp_display_name)
                if app_name and app_name.strip() and app_name.strip().lower() != (uwp_display_name or "").lower():
                    kw_candidates.append(app_name.strip())
                uwp_keywords = tuple(kw_candidates)

                # Known Windows inbox Store AUMIDs whose native process names are authoritative
                uwp_id_lower = (uwp_app_id or self.resolved_path[4:]).lower()
                known_uwp_processes = (
                    ("windows.immersivecontrolpanel", "SystemSettings.exe"),
                    ("microsoft.windowscalculator", "CalculatorApp.exe"),
                    ("microsoft.paint", "mspaint.exe"),
                    ("microsoft.windowsstore", "WinStore.App.exe"),
                    ("microsoft.windows.photos", "Photos.exe"),
                    ("microsoft.windowscamera", "WindowsCamera.exe"),
                )
                for pkg_prefix, known_proc in known_uwp_processes:
                    if pkg_prefix in uwp_id_lower:
                        proc_name = known_proc
                        break
            elif self.resolved_path.lower().endswith(".exe"):
                proc_name = os.path.basename(self.resolved_path)
            elif self.resolved_path.lower().endswith(".lnk"):
                base_lnk = os.path.splitext(os.path.basename(self.resolved_path))[0].lower().strip()
                canonical_lnk = AppResolver.CANONICAL_APP_ALIASES.get(base_lnk, base_lnk)
                proc_name = _resolve_process_name(canonical_lnk, self.app_closer)
            else:
                norm_target = self.resolved_path.replace("/", "\\")
                base_launcher = os.path.splitext(os.path.basename(norm_target))[0].lower().strip()
                canonical_launcher = AppResolver.CANONICAL_APP_ALIASES.get(base_launcher, base_launcher)
                proc_name = _resolve_process_name(canonical_launcher, self.app_closer)

        # 2. Fallback to mapping ONLY for non-UWP targets (never invent process names for dynamic UWPs)
        if not proc_name and not is_uwp:
            canonical_app = AppResolver.CANONICAL_APP_ALIASES.get(app_name.lower().strip(), app_name.lower().strip())
            proc_name = _resolve_process_name(canonical_app, self.app_closer)

        if is_uwp:
            return ExpectedState(
                process_name=proc_name,
                expect_process_running=bool(proc_name),
                is_intermediate=False,
                action_kind="uwp_launch",
                uwp_app_id=uwp_app_id,
                uwp_package_family=uwp_package_family,
                uwp_display_name=uwp_display_name,
                expected_title_keywords=uwp_keywords,
                description=(
                    f"UWP application '{uwp_display_name or app_name}' ({uwp_app_id}) runtime verification."
                    if uwp_app_id
                    else f"UWP launch telemetry for '{app_name}'."
                ),
            )

        if proc_name:
            # M6.4.1: a native launch is SUCCESS only if a NEW process with this image name
            # appears (absent from the pre-execution baseline). A pre-existing process of the
            # same name proves nothing about this launch.
            return ExpectedState(
                process_name=proc_name,
                expect_process_running=True,
                is_intermediate=False,
                action_kind="app_launch",
                requires_launch_delta_for_success=True,
                description=f"Application process '{proc_name}' is active."
            )
        else:
            # Process verification is unsupported or uncertain: do not fabricate false process name
            return ExpectedState(
                process_name=None,
                expect_process_running=False,
                is_intermediate=False,
                description=f"Process verification unsupported or uncertain for '{app_name}'."
            )

    def observe(self) -> Tuple[bool, str]:
        exp = self.get_expected_state()
        if exp.process_name and self.app_closer:
            if self.app_closer.is_process_running(exp.process_name):
                return True, f"Basic observation: Process '{exp.process_name}' is active."
        return True, f"Basic observation: App launch initiated for '{self.parameters.get('app_name')}'."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for application launching in Milestone 1B."


class FileOpenAction(Action):
    """Action to open a file or folder"""

    def __init__(self, path_ref: str, file_resolver: Optional[FileResolver] = None, executor: Optional[Executor] = None):
        super().__init__(name="FileOpen", parameters={"path_ref": path_ref}, risk_level=RiskLevel.LOW)
        self.file_resolver = file_resolver or FileResolver()
        self.executor = executor
        self.resolved_path: Optional[str] = None
        self._constructed_path_ref: Any = path_ref
        self._constructed_resolved_path: Optional[str] = None
        self._validation_seal: Optional[str] = None

    def _seal_values(self) -> Tuple[Any, ...]:
        return (
            self._constructed_path_ref,
            self._constructed_resolved_path,
            id(self.executor),
            id(self.file_resolver),
        )

    def validate(self) -> Tuple[bool, str]:
        if not isinstance(self.parameters, dict):
            return False, "Invalid FileOpen parameters: expected dict."
        raw_path_ref = self.parameters.get("path_ref")
        if raw_path_ref != self._constructed_path_ref:
            return False, "File open path reference was modified after construction."
        path_ref = raw_path_ref.strip() if isinstance(raw_path_ref, str) else ""
        if not path_ref:
            return False, "File/folder path reference cannot be empty."
        
        resolved = self.file_resolver.resolve(path_ref)
        if not resolved:
            results = self.file_resolver.search_by_name(path_ref)
            if results and len(results) > 1:
                matches_preview = ", ".join(r[0] for r in results[:5])
                extra = f" (and {len(results) - 5} more)" if len(results) > 5 else ""
                return False, (
                    f"Ambiguous file reference '{path_ref}': found {len(results)} matches "
                    f"[{matches_preview}{extra}]. Specify a unique name or full path."
                )
            if results and len(results) == 1:
                resolved = results[0][0]
        
        if not resolved:
            return False, f"Could not find '{path_ref}'. Check the path and try again."

        # M7.2: resolve symlinks/junctions and check the real target (and the picked name) against the
        # allowlist; from here on the canonical real path is what gets validated, sealed and opened.
        ok_target, real_resolved, target_reason = canonicalize_open_target(resolved)
        if not ok_target:
            return False, target_reason
        resolved = real_resolved

        if self._constructed_resolved_path is not None and resolved != self._constructed_resolved_path:
            return False, "File resolved path changed after initial validation."

        # Allow directory targets for folder navigation
        if os.path.isdir(resolved):
            self.resolved_path = resolved
            self._constructed_resolved_path = resolved
            self._validation_seal = _compute_validation_seal(self, self._seal_values())
            return True, "Validation successful."

        # For files: enforce explicit extension allowlist
        ext = os.path.splitext(resolved)[1].lower()
        if ext:
            if ext not in SUPPORTED_FILE_EXTENSIONS:
                return False, f"Opening files with extension '{ext}' is not supported for security reasons."
        else:
            # Extensionless targets that are regular files on disk are rejected
            if os.path.exists(resolved) and not os.path.isdir(resolved):
                return False, "Opening files without a supported extension is not supported for security reasons."

        self.resolved_path = resolved
        self._constructed_resolved_path = resolved
        self._validation_seal = _compute_validation_seal(self, self._seal_values())
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        if self.executor is None:
            return False, "Missing execution dependency: Executor is required.", {}
        if not isinstance(self.parameters, dict):
            return False, "Invalid FileOpen parameters: expected dict.", {}
        if self.parameters.get("path_ref") != self._constructed_path_ref:
            return False, "File open path reference was modified after construction.", {}
        path_ref = self._constructed_path_ref if isinstance(self._constructed_path_ref, str) else ""
        if self._constructed_resolved_path is None:
            if self.resolved_path is not None:
                return False, "File resolved path was populated before validation.", {}
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        else:
            if not _verify_validation_seal(self, self._seal_values()):
                return False, "FileOpen validation integrity seal missing or invalid.", {}
            if self.resolved_path != self._constructed_resolved_path:
                return False, "File resolved path was modified after validation.", {}
        
        success, message = self.executor.execute_file(self._constructed_resolved_path)
        if success:
            return True, f"Opening {path_ref}...", {"path": self._constructed_resolved_path}
        return False, f"Error opening {path_ref}: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        target_path = self.resolved_path or self.parameters.get("path_ref")
        title_keywords: List[str] = []
        if target_path and isinstance(target_path, str):
            norm_p = target_path.rstrip("\\/")
            base_name = os.path.basename(norm_p)
            if base_name:
                title_keywords.append(base_name)
                stem, _ = os.path.splitext(base_name)
                if stem and stem.lower() != base_name.lower():
                    title_keywords.append(stem)

        return ExpectedState(
            file_path=target_path,
            is_intermediate=False,
            action_kind="file_open",
            requires_launch_delta_for_success=True,
            expected_title_keywords=tuple(title_keywords),
            description=(
                "Target file/folder exists on disk; associated viewer launch or target "
                "window confirmation is evaluated independently without inspecting content rendering."
            ),
        )

    def observe(self) -> Tuple[bool, str]:
        if self.resolved_path and os.path.exists(self.resolved_path):
            return True, f"Basic observation: Target '{self.resolved_path}' exists on disk."
        return False, "Basic observation: Target path does not exist."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for file opening in Milestone 1B."


NO_BROWSER_MESSAGE = "Browser not found. Please install a supported browser to open websites."


class BaseWebAction(Action, ABC):
    """
    Opens one address in one browser. Subclasses turn their parameters into the two; the checks, the seal and
    the dispatch are shared.
    """

    CHANGED_MESSAGE = "Web action parameters were modified after construction."

    def __init__(self, name: str, parameters: Dict[str, Any], web_resolver: Optional[WebResolver],
                 app_resolver: Optional[AppResolver], executor: Optional[Executor]):
        super().__init__(name=name, parameters=parameters, risk_level=RiskLevel.LOW)
        self.web_resolver = web_resolver or WebResolver()
        self.app_resolver = app_resolver or AppResolver()
        self.executor = executor
        self.url: Optional[str] = None
        self.browser_path: Optional[str] = None
        self._constructed_params: Tuple[Tuple[str, Any], ...] = tuple(parameters.items())
        self._constructed_url: Optional[str] = None
        self._constructed_browser_path: Optional[str] = None
        self._validation_seal: Optional[str] = None
        self._browser_process: Optional[Any] = None

    def parameters_unchanged(self) -> bool:
        return isinstance(self.parameters, dict) and tuple(self.parameters.items()) == self._constructed_params

    @abstractmethod
    def _resolve_destination(self) -> Tuple[Optional[str], Optional[str], str]:
        """(address, browser path, "") from the parameters, or (None, None, reason)."""

    @abstractmethod
    def _opening_message(self) -> str:
        """What the user is told once the browser was started."""

    def _seal_values(self) -> Tuple[Any, ...]:
        return (
            self._constructed_params,
            self._constructed_url,
            self._constructed_browser_path,
            id(self.executor),
            id(self.web_resolver),
            id(self.app_resolver),
        )

    def validate(self) -> Tuple[bool, str]:
        if not isinstance(self.parameters, dict):
            return False, f"Invalid {self.name} parameters: expected dict."
        if not self.parameters_unchanged():
            return False, self.CHANGED_MESSAGE

        resolved_url, resolved_browser_path, problem = self._resolve_destination()
        if problem or not resolved_url or not resolved_browser_path:
            return False, problem or "Could not resolve the destination."

        # Strict URL parsing and destination validation
        parsed = urllib.parse.urlparse(resolved_url)
        if parsed.scheme.lower() not in ("http", "https"):
            return False, f"Invalid URL scheme '{parsed.scheme}'. Only HTTP and HTTPS are permitted."

        if not parsed.netloc or not parsed.hostname:
            return False, f"Invalid URL: missing or malformed hostname in '{resolved_url}'."

        if parsed.hostname.startswith("-"):
            return False, f"Invalid URL hostname '{parsed.hostname}': cannot start with '-'."

        if " " in parsed.hostname:
            return False, f"Invalid URL hostname: contains spaces in '{parsed.hostname}'."

        try:
            if parsed.port is not None:
                if not (1 <= parsed.port <= 65535):
                    return False, f"Invalid port number '{parsed.port}' in URL."
        except ValueError:
            return False, f"Malformed port in URL '{resolved_url}'."

        if resolved_url.startswith("-"):
            return False, "Invalid URL: destination cannot be interpreted as a command-line flag."

        if self._constructed_url is not None and resolved_url != self._constructed_url:
            return False, "Resolved URL changed after initial validation."
        if self._constructed_browser_path is not None and resolved_browser_path != self._constructed_browser_path:
            return False, "Resolved browser path changed after initial validation."

        self.url = resolved_url
        self.browser_path = resolved_browser_path
        self._constructed_url = resolved_url
        self._constructed_browser_path = resolved_browser_path
        self._validation_seal = _compute_validation_seal(self, self._seal_values())
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        if self.executor is None:
            return False, "Missing execution dependency: Executor is required.", {}
        if not isinstance(self.parameters, dict):
            return False, f"Invalid {self.name} parameters: expected dict.", {}
        if not self.parameters_unchanged():
            return False, self.CHANGED_MESSAGE, {}
        
        if not self._constructed_url or not self._constructed_browser_path:
            if self.url is not None or self.browser_path is not None:
                return False, "Website URL or browser path was populated before validation.", {}
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        else:
            if not _verify_validation_seal(self, self._seal_values()):
                return False, f"{self.name} validation integrity seal missing or invalid.", {}
            if self.url != self._constructed_url or self.browser_path != self._constructed_browser_path:
                return False, "Resolved URL or browser path was modified after validation.", {}
        
        success, message = self.executor.execute_website(self._constructed_url, self._constructed_browser_path)
        if success:
            self._browser_process = getattr(self.executor, "last_browser_process", None)
            return True, self._opening_message(), {"url": self._constructed_url, "browser_path": self._constructed_browser_path}
        return False, f"Error opening website: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        browser_exe = os.path.basename(self.browser_path) if self.browser_path else None
        title_keywords: List[str] = []
        if self.url and isinstance(self.url, str):
            try:
                parsed = urllib.parse.urlparse(self.url)
                host = (parsed.hostname or "").strip().lower()
                if host:
                    host_clean = host[4:] if host.startswith("www.") else host
                    if host_clean:
                        title_keywords.append(host_clean)
                        parts = host_clean.split(".")
                        # Only add brand label for direct two-label domains (e.g. youtube.com -> youtube),
                        # avoiding ambiguous subdomain prefixes like 'docs' in 'docs.python.org'.
                        if len(parts) == 2 and len(parts[0]) >= 3 and parts[0] not in title_keywords:
                            title_keywords.append(parts[0])
            except Exception:
                pass

        return ExpectedState(
            process_name=browser_exe,
            url_domain=self.url,
            expect_process_running=bool(browser_exe),
            is_intermediate=False,
            action_kind="web_open",
            launched_process=self._browser_process,
            requires_launch_delta_for_success=True,
            expected_title_keywords=tuple(title_keywords),
            description=(
                f"Browser process '{browser_exe}' launch and target URL '{self.url}' verification "
                "(DOM page rendering is not inspected)."
            ),
        )

    def observe(self) -> Tuple[bool, str]:
        return True, f"Basic observation: Browser process launched for URL '{self.url}'."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for web navigation in Milestone 1B."


class WebOpenAction(BaseWebAction):
    """Action to open a website in a browser"""

    CHANGED_MESSAGE = "Website open destination or browser was modified after construction."

    def __init__(self, website_ref: str, browser_name: Optional[str] = None, web_resolver: Optional[WebResolver] = None, app_resolver: Optional[AppResolver] = None, executor: Optional[Executor] = None):
        super().__init__("WebOpen", {"website_ref": website_ref, "browser_name": browser_name},
                         web_resolver, app_resolver, executor)
        self._constructed_website_ref: Any = website_ref
        self._constructed_browser_name: Any = browser_name

    def _resolve_destination(self) -> Tuple[Optional[str], Optional[str], str]:
        def refuse(reason: str) -> Tuple[None, None, str]:
            return None, None, reason

        raw_site = self.parameters.get("website_ref")
        browser_name = self.parameters.get("browser_name")
        website_ref = raw_site.strip() if isinstance(raw_site, str) else ""

        if not website_ref:
            return refuse("Website reference cannot be empty.")

        # Prevent browser CLI option switches and command flags
        if website_ref.startswith("-") or website_ref.startswith("/"):
            return refuse(f"Invalid website destination '{website_ref}': destination cannot start with '-' or '/'.")

        # Check for forbidden protocol schemes upfront
        ref_lower = website_ref.lower().strip()
        if any(ref_lower.startswith(scheme) for scheme in FORBIDDEN_URL_SCHEMES):
            return refuse(f"Invalid URL scheme in '{website_ref}'. Only HTTP and HTTPS destinations are permitted.")

        # Reject control characters
        if any(ord(c) < 32 or ord(c) == 127 for c in website_ref):
            return refuse("Invalid website destination: contains control characters.")

        # Validate browser name if explicitly specified (OPEN_IN_BROWSER)
        if browser_name:
            if not isinstance(browser_name, str) or not browser_name.strip():
                return refuse("Browser name cannot be empty.")
            if browser_name.strip().startswith("-") or browser_name.strip().startswith("/"):
                return refuse(f"Invalid browser name '{browser_name}': cannot start with '-' or '/'.")
            browser_path = self.app_resolver.resolve(browser_name.strip())
            if not browser_path:
                return refuse(f"Could not find specified browser '{browser_name}'.")
            url, _ = self.web_resolver.resolve_with_browser(website_ref, browser_path)
        else:
            url, browser_path = self.web_resolver.resolve(website_ref)

        if not browser_path:
            return refuse(NO_BROWSER_MESSAGE)
        if not url:
            return refuse(f"Could not resolve destination '{website_ref}' to a valid URL.")
        return url, browser_path, ""

    def _opening_message(self) -> str:
        website_ref = self._constructed_website_ref if isinstance(self._constructed_website_ref, str) else ""
        return f"Opening {website_ref} in {self._constructed_browser_name or 'default browser'}..."


class WebSearchAction(BaseWebAction):
    """
    Searches the web for the user's words (M12). The address is built by WebResolver.search_url from a fixed list
    of search engines, so the words can only ever be the search text.
    """

    CHANGED_MESSAGE = "Search text or search engine was modified after construction."

    def __init__(self, query: str, engine: Optional[str] = None, web_resolver: Optional[WebResolver] = None,
                 app_resolver: Optional[AppResolver] = None, executor: Optional[Executor] = None):
        super().__init__("WebSearch", {"query": query, "engine": engine}, web_resolver, app_resolver, executor)

    def _resolve_destination(self) -> Tuple[Optional[str], Optional[str], str]:
        try:
            url = self.web_resolver.search_url(self.parameters.get("query"), self.parameters.get("engine"))
        except SearchError as exc:
            return None, None, str(exc)
        browser_path = self.web_resolver.resolve_browser()
        return (url, browser_path, "") if browser_path else (None, None, NO_BROWSER_MESSAGE)

    def _opening_message(self) -> str:
        return f"Searching the web for '{dict(self._constructed_params)['query']}' in default browser..."


_BROWSER_TAB_QUALIFIERS = (
    r"(?:google\s+chrome|chrome|microsoft\s+edge|ms\s+edge|edge|"
    r"mozilla\s+firefox|firefox|brave\s+browser|brave|opera|safari|vivaldi|"
    r"arc\s+browser|arc|comet\s+browser|browser)"
)
_WINDOW_CONTAINER_QUALIFIERS = (
    r"(?:(?:this|that|the|my|active|current|focused|foreground|same)\s+)?windows?"
)
_TAB_DET_RE = r"(?:the|a|an|this|that|my|all|another|each|every)"
_TAB_OWNER_QUALIFIERS = rf"(?:{_BROWSER_TAB_QUALIFIERS}|{_WINDOW_CONTAINER_QUALIFIERS})"
_TAB_PREP_RE = rf"(?:in|of|on|inside|from|for|within)\s+(?:{_TAB_DET_RE}\s+)?{_TAB_OWNER_QUALIFIERS}"
_TAB_REL_CLAUSE_RE = re.compile(
    r"\s+(?:(?:that|which)\s+(?:is|are|was|were)(?:\s+(?:currently|now|still|presently))?\s+"
    r"(?:open|active|focused|selected|current|running|showing|visible|pinned|duplicated)|"
    r"(?:that's|that\u2019s|which's|which\u2019s)\s+(?:(?:currently|now)\s+)?"
    r"(?:open|active|focused|selected|current|running|showing|visible|pinned|duplicated)|"
    r"(?:currently|presently)\s+(?:open|active|focused|selected))\b",
)
_TAB_TRAILING_ADVERB_RE = re.compile(
    r"(?:,\s*|\s+)(?:right\s+now|now|please|immediately|quickly|already|pls|plz)$"
)
_TAB_CLOSE_DIRECT_PATTERN = re.compile(
    r"^(?:close|shut\s+down|shutdown|shut|stop|terminate|kill|quit)\s+(.+)$"
)
_TAB_SHUT_PARTICLE_PATTERN = re.compile(r"^shut\s+(.+?)\s+down$")
_TAB_PREP_PREFIX_RE = re.compile(rf"^{_TAB_PREP_RE}\s*,?\s*(.+)$")
_TAB_OWNER_WORDS = frozenset({
    "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
    "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
    "window", "windows", "tab", "tabs", "one",
})
_TAB_REFERENCE_VOCAB = frozenset({
    "tab", "tabs",
    # Determiners / possessives / pro-forms
    "the", "a", "an", "this", "that", "my", "our", "your", "all", "every", "each",
    "any", "another", "other", "both", "these", "those", "one", "ones", "it", "me",
    "here", "there", "currently", "presently", "still",
    # Browser & container nouns
    "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
    "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
    "window", "windows",
    # Positional / relational / ordinal qualifiers & prepositions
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
_TAB_ORDINAL_NUM_RE = re.compile(r"^(?:#?\d+|\d+(?:st|nd|rd|th))$")
_TAB_HEAD_WORD_RE = re.compile(r"\btabs?\b")

_RAW_NUMERIC_WINDOW_PATTERN = re.compile(
    r"^(?:#?\d+|(?:hwnd|pid|handle|winid|window_id)\s*[:#-]?\s*\d+|window\s*(?:[:#-]\s*\d+|\d{3,}))$"
)

_UNSAFE_GENERIC_EXACT = frozenset({
    "it", "this", "that", "them", "these", "those",
    "something", "anything", "everything", "none", "null", "undefined", "unknown", "target", "all",
    "focused", "foreground", "current", "active",
})
_UNSAFE_APP_PLACEHOLDER_PATTERN = re.compile(
    r"^(?:(?:the|a|an|this|that|my|active|current|last|previous|"
    r"last\s+opened|previously\s+opened|just\s+opened|foreground|focused|main|primary)\s+)*"
    r"(?:app|application|window|program|process|tool|file|document|doc|item|thing)$"
)
_UNRESOLVED_WINDOW_CONTEXT_PATTERN = re.compile(
    r"^(?:(?:the|a|an|this|that|my|active|current|last|previous|"
    r"last\s+opened|previously\s+opened|just\s+opened|foreground|focused)\s+)*"
    r"(?:window|app|application|item|thing)$"
)


def is_tab_reference_text(text: Any) -> bool:
    """
    Bounded token-grammar recognizer for browser tab references (including positional,
    relational, ordinal, and possessive forms). Excludes window titles (' - ') and
    non-tab app names containing 'tab' substrings (e.g. Tableau, Minitab, Crontab).
    """
    if not isinstance(text, str):
        return False
    norm = re.sub(r"\s+", " ", text.strip()).rstrip(".,;!? \t").lower().replace("\u2019", "'")
    if not norm or " - " in norm or not _TAB_HEAD_WORD_RE.search(norm):
        return False

    cur = norm
    prev = None
    while cur != prev:
        prev = cur
        cur = _TAB_TRAILING_ADVERB_RE.sub("", cur).strip(" ,.;!?\t")
        cur = _TAB_REL_CLAUSE_RE.sub("", cur).strip(" ,.;!?\t")
        m_pre = _TAB_PREP_PREFIX_RE.match(cur)
        if m_pre:
            cur = m_pre.group(1).strip()

    # Strip possessive suffix only on known browser/container/pro-form words
    cur = re.sub(
        r"\b([a-z0-9]+)(?:'s|s')\b",
        lambda m: m.group(1) if m.group(1) in _TAB_OWNER_WORDS else m.group(0),
        cur,
    )
    # Normalize word-joining hyphens (e.g. far-right, second-to-last, left-hand)
    cur = cur.replace("-", " ")
    cur = re.sub(r"[,.;!?]", " ", cur)
    tokens = [tok for tok in cur.split() if tok]
    if not tokens or ("tab" not in tokens and "tabs" not in tokens):
        return False
    return all(tok in _TAB_REFERENCE_VOCAB or bool(_TAB_ORDINAL_NUM_RE.match(tok)) for tok in tokens)


def is_tab_close_command(command: Optional[str]) -> bool:
    """Return True if a command is an explicit tab-close phrasing under bounded grammar."""
    if not isinstance(command, str):
        return False
    norm = re.sub(r"\s+", " ", command.strip()).rstrip(".,;!? \t").lower().replace("\u2019", "'")
    if not norm:
        return False
    # Strip optional leading courtesy / browser prepositional clause before or after verb
    norm = re.sub(r"^(?:please|kindly)\s+", "", norm).strip()
    m_pre = _TAB_PREP_PREFIX_RE.match(norm)
    if m_pre:
        norm = m_pre.group(1).strip(" ,")
    norm = _TAB_TRAILING_ADVERB_RE.sub("", norm).strip(" ,.;!?\t")
    m_shut = _TAB_SHUT_PARTICLE_PATTERN.match(norm)
    if m_shut:
        candidate = _TAB_PREP_PREFIX_RE.sub(r"\1", m_shut.group(1).strip()).strip(" ,")
        if is_tab_reference_text(candidate):
            return True
    m_direct = _TAB_CLOSE_DIRECT_PATTERN.match(norm)
    if m_direct:
        candidate = _TAB_PREP_PREFIX_RE.sub(r"\1", m_direct.group(1).strip()).strip(" ,")
        if is_tab_reference_text(candidate):
            return True
    return False


def is_raw_numeric_window_target(text: Any) -> bool:
    """Return True if text is a raw numeric HWND/PID or 'window <3+ digits>' handle reference."""
    if not isinstance(text, str):
        return False
    norm = re.sub(r"\s+", " ", text.strip()).lower()
    if not norm:
        return False
    return bool(_RAW_NUMERIC_WINDOW_PATTERN.match(norm))


def _has_forbidden_control_chars(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def validate_app_close_target(target: Any, closer: Optional[AppCloser] = None) -> Tuple[bool, str]:
    """Validate that an AppCloseAction target maps to a known process and is not a tab/placeholder."""
    if not isinstance(target, str):
        return False, "Please specify which app to close."
    norm = re.sub(r"\s+", " ", target.strip())
    if not norm:
        return False, "Please specify which app to close."
    if _has_forbidden_control_chars(target):
        return False, "Application close target contains forbidden control characters."
    low = norm.lower()
    if re.search(r"\btabs?\b", low) or is_tab_reference_text(norm):
        return False, f"Unsupported tab close target '{norm}'. ARC cannot address or close individual browser tabs."
    if is_raw_numeric_window_target(norm):
        return False, f"Invalid close target '{norm}': raw numeric HWNDs/PIDs are not permitted for application close."
    if low in _UNSAFE_GENERIC_EXACT or _UNSAFE_APP_PLACEHOLDER_PATTERN.match(low):
        return False, f"Invalid close target '{norm}': ambiguous or placeholder targets cannot be closed via AppClose."
    if is_positional_or_relational_window_target(norm):
        return False, f"Invalid close target '{norm}': positional or relational words are not valid application targets."
    if _resolve_process_name(norm, closer=closer) is None:
        return False, f"Unknown or unsupported application '{norm}': target does not map to a known process."
    return True, "Valid application close target."


def validate_window_close_target(
    target: Any,
    foreground_identity: Optional[EphemeralForegroundIdentity] = None,
) -> Tuple[bool, str]:
    """Validate that a WindowCloseAction target is concrete or backed by an authentic EphemeralForegroundIdentity."""
    if not isinstance(target, str):
        return False, "Window target cannot be empty."
    norm = re.sub(r"\s+", " ", target.strip())
    if not norm:
        return False, "Window target cannot be empty."
    if _has_forbidden_control_chars(target):
        return False, "Window close target contains forbidden control characters."
    if is_tab_reference_text(norm) or (" - " not in norm and re.search(r"\btabs?\b", norm.lower())):
        return False, f"Unsupported tab close target '{norm}'. ARC cannot address or close individual browser tabs."
    if foreground_identity is not None:
        ok_fg, fg_msg = validate_foreground_identity_object(foreground_identity)
        if not ok_fg:
            return False, f"Invalid foreground identity binding: {fg_msg}"
        if is_raw_numeric_window_target(norm):
            if not norm.isdigit() or int(norm) != foreground_identity.hwnd:
                return False, (
                    f"Invalid window close target '{norm}': numeric handle does not match bound foreground HWND {foreground_identity.hwnd}."
                )
    else:
        if is_raw_numeric_window_target(norm):
            return False, (
                f"Invalid window close target '{norm}': raw numeric HWNDs/PIDs require a validated resolved window binding."
            )
        if is_positional_or_relational_window_target(norm):
            return False, (
                f"Invalid window close target '{norm}': positional or relational words are never valid window targets."
            )
        low = norm.lower()
        if low in _UNSAFE_GENERIC_EXACT or _UNRESOLVED_WINDOW_CONTEXT_PATTERN.match(low):
            return False, (
                f"Unresolved contextual window target '{norm}' requires a validated foreground identity binding."
            )
    return True, "Valid window close target."


class AppCloseAction(Action):
    """Action to close an application with safety freeze checks"""

    def __init__(self, app_name: str, app_closer: Optional[AppCloser] = None):
        super().__init__(name="AppClose", parameters={"app_name": app_name}, risk_level=RiskLevel.HIGH)
        self.app_closer = app_closer
        self._constructed_app_name = app_name
        self._app_close: Optional[Dict[str, Any]] = None

    def validate(self) -> Tuple[bool, str]:
        # SAFETY FREEZE: Check if running inside development/controller environment
        if os.environ.get('ANTIGRAVITY_AGENT') is not None:
            return False, "Close actions are disabled in development mode."

        if not isinstance(self.parameters, dict):
            return False, "Invalid AppClose parameters: expected dict."
        app_name = self.parameters.get("app_name")
        if app_name != self._constructed_app_name:
            return False, "Application close target was modified after construction."
        ok, msg = validate_app_close_target(app_name, closer=self.app_closer)
        if not ok:
            return False, msg
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        if self.app_closer is None:
            return False, "Missing execution dependency: AppCloser is required.", {}
        if not isinstance(self.parameters, dict):
            return False, "Invalid AppClose parameters: expected dict.", {"status": "ACTION_VALIDATION_FAILED"}
        valid, msg = self.validate()
        if not valid:
            status = "SAFETY_BLOCKED" if "development" in msg.lower() else "ACTION_VALIDATION_FAILED"
            return False, msg, {"status": status, "app_name": self.parameters.get("app_name", "")}

        app_name = self.parameters.get("app_name", "")
        ok_tgt, tgt_msg = validate_app_close_target(app_name, closer=self.app_closer)
        if not ok_tgt:
            return False, tgt_msg, {"status": "ACTION_VALIDATION_FAILED", "app_name": app_name}

        auth_ok, auth_msg = verify_close_authorization(
            action_name=self.name,
            target=app_name,
            action_obj=self,
            stage="action",
        )
        if not auth_ok:
            status = "SAFETY_BLOCKED" if "development" in auth_msg.lower() else "AUTHORIZATION_REQUIRED"
            return False, auth_msg, {"status": status, "app_name": app_name}

        try:
            success, message = self.app_closer.close_app(app_name)
        except Exception as exc:
            diag = f"{type(exc).__name__}: {exc}"
            return False, f"Close operation failed ({diag}).", {
                "status": "ACTION_FAILED",
                "failure_stage": "execution_attempted",
                "execution_attempted": True,
                "exception_class": type(exc).__name__,
                "diagnostic": diag,
                "app_name": app_name,
            }
        closed = getattr(self.app_closer, "last_app_close", None)
        self._app_close = closed if success and isinstance(closed, dict) else None
        return success, message, {"app_name": app_name}

    def get_expected_state(self) -> ExpectedState:
        app_name = self.parameters.get("app_name", "")
        if self._app_close is not None:
            # The windows are the proof: a process may live on after its last window has closed.
            return ExpectedState(
                expect_process_running=False,
                action_kind="app_close",
                app_close=self._app_close,
                description=f"No window of '{app_name}' is open.",
            )
        proc_name = _resolve_process_name(app_name, self.app_closer)
        return ExpectedState(
            process_name=proc_name,
            expect_process_running=False,
            is_intermediate=False,
            description=f"Process '{proc_name}' is terminated."
        )

    def observe(self) -> Tuple[bool, str]:
        app_name = self.parameters.get("app_name", "")
        if not self.app_closer:
            return True, f"Basic observation: Close request sent to '{app_name}'."
        proc_name = self.app_closer.resolve_app_name_to_process(app_name)
        running = self.app_closer.is_process_running(proc_name)
        if not running:
            return True, f"Basic observation: Process '{proc_name}' is no longer running."
        return True, f"Basic observation: Close request sent to '{app_name}'."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for app closing."


class CreateFilePrepareAction(Action):
    """Action to launch/prepare an application for creating a new file"""

    def __init__(self, target_app: str, app_resolver: Optional[AppResolver] = None, executor: Optional[Executor] = None, app_closer: Optional[AppCloser] = None):
        super().__init__(name="CreateFilePrepare", parameters={"target_app": target_app}, risk_level=RiskLevel.LOW)
        self.app_resolver = app_resolver or AppResolver()
        self.executor = executor
        self.app_closer = app_closer
        self.resolved_path: Optional[str] = None
        self._constructed_target_app: Any = target_app
        self._constructed_resolved_path: Optional[str] = None
        self._validation_seal: Optional[str] = None

    def _seal_values(self) -> Tuple[Any, ...]:
        return (
            self._constructed_target_app,
            self._constructed_resolved_path,
            id(self.executor),
            id(self.app_resolver),
        )

    def validate(self) -> Tuple[bool, str]:
        if not isinstance(self.parameters, dict):
            return False, "Invalid CreateFilePrepare parameters: expected dict."
        raw_target_app = self.parameters.get("target_app")
        if raw_target_app != self._constructed_target_app:
            return False, "Target application for file creation was modified after construction."
        target_app = raw_target_app.strip() if isinstance(raw_target_app, str) else ""
        if not target_app:
            return False, "Target application for file creation not specified."
        
        resolved = self.app_resolver.resolve(target_app)
        if not resolved:
            return False, f"Could not find application '{target_app}' to prepare file creation."
        if self._constructed_resolved_path is not None and resolved != self._constructed_resolved_path:
            return False, "Resolved application path changed after initial validation."
        self.resolved_path = resolved
        self._constructed_resolved_path = resolved
        self._validation_seal = _compute_validation_seal(self, self._seal_values())
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        if self.executor is None:
            return False, "Missing execution dependency: Executor is required.", {}
        if not isinstance(self.parameters, dict):
            return False, "Invalid CreateFilePrepare parameters: expected dict.", {}
        if self.parameters.get("target_app") != self._constructed_target_app:
            return False, "Target application for file creation was modified after construction.", {}
        target_app = self._constructed_target_app if isinstance(self._constructed_target_app, str) else ""
        if self._constructed_resolved_path is None:
            if self.resolved_path is not None:
                return False, "Resolved application path was populated before validation.", {}
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        else:
            if not _verify_validation_seal(self, self._seal_values()):
                return False, "CreateFilePrepare validation integrity seal missing or invalid.", {}
            if self.resolved_path != self._constructed_resolved_path:
                return False, "Resolved application path was modified after validation.", {}
        
        success, message = self.executor.execute_app(self._constructed_resolved_path)
        if success:
            msg = f"{target_app.title()} was opened/prepared for creating a new file. The document itself was not created."
            return True, msg, {"target_app": target_app, "app_path": self._constructed_resolved_path}
        return False, f"Error preparing {target_app}: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        target_app = self.parameters.get("target_app", "")
        proc_name = _resolve_process_name(target_app, self.app_closer)
        return ExpectedState(
            process_name=proc_name,
            expect_process_running=True,
            is_intermediate=True, # PARTIAL status marker
            description=f"Application '{target_app}' opened for preparation. Document creation incomplete."
        )

    def observe(self) -> Tuple[bool, str]:
        target_app = self.parameters.get("target_app", "")
        return True, f"Basic observation: Application '{target_app}' prepared for document creation."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for document preparation."


# ============================================================================
# Gate 5D Concrete Window Management Actions (Milestone M5D.3)
# ============================================================================


# Hidden windows that Windows itself adds to every app with a text field. They say nothing about the app.
_HELPER_WINDOW_CLASSES = frozenset({"IME", "MSCTFIME UI"})

# How long a window command waits for a Store app that is still starting: 50 looks, 0.1 seconds apart.
STORE_APP_START_CHECKS = 50
STORE_APP_START_INTERVAL = 0.1


class BaseWindowAction(Action, ABC):
    """
    Abstract base class for window management actions with explicit DI.

    SECURITY & INTEGRITY INVARIANTS:
    - Must receive an explicit IWindowResolver via dependency injection.
    - Silent instantiation of real-desktop controllers or fallback objects is prohibited.
    - Zero execution authority beyond window inspection and focus/display state transitions.
    - Revalidates the target window immediately prior to execution.
    - Reject ambiguous targets (never silently choose first match).
    - Reject missing targets.
    - Reject stale handles.
    """

    _UNTITLED_CAN_BE_LEFT_OUT = True

    def __init__(
        self,
        name: str,
        target: str,
        window_resolver: Optional[IWindowResolver] = None,
        risk_level: RiskLevel = RiskLevel.LOW,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(name=name, parameters={"target": target}, risk_level=risk_level)
        if match_mode not in ("process", "title"):
            raise ValueError(f"{name} match_mode must be 'process' or 'title', got {match_mode!r}.")
        self.window_resolver: IWindowResolver = require_window_resolver(window_resolver, component_name=name)
        if foreground_identity is not None:
            ok_fg_obj, fg_obj_msg = validate_foreground_identity_object(foreground_identity)
            if not ok_fg_obj:
                raise TypeError(
                    f"{name} foreground_identity must be a valid EphemeralForegroundIdentity instance or None: {fg_obj_msg}"
                )
        self._foreground_identity: Optional[EphemeralForegroundIdentity] = foreground_identity
        self._initial_foreground_identity: Optional[EphemeralForegroundIdentity] = foreground_identity
        self._match_mode: str = match_mode
        self._constructed_match_mode: str = match_mode
        self._constructed_target: Any = target
        self.resolved_hwnd: Optional[int] = None
        self.validated_pid: Optional[int] = None
        self.validated_title: Optional[str] = None
        self._validation_seal: Optional[str] = None

    @property
    def foreground_identity(self) -> Optional[EphemeralForegroundIdentity]:
        return self._foreground_identity

    def _safe_target_param(self) -> Tuple[bool, str, str]:
        """Safely extract and verify the bound `target` string from `self.parameters`."""
        if not isinstance(self.parameters, dict):
            return False, f"Invalid {self.name} parameters: expected dict.", ""
        target = self.parameters.get("target")
        if not isinstance(target, str) or not target.strip():
            return False, "Window target cannot be empty.", ""
        if target != self._constructed_target:
            return False, f"{self.name} target was modified after construction.", ""
        return True, "", target

    def _safe_target_value(self) -> str:
        """Return `parameters['target']` if `self.parameters` is a dict and `target` is a string, else ''."""
        if not isinstance(self.parameters, dict):
            return ""
        val = self.parameters.get("target")
        return val if isinstance(val, str) else ""

    _BROWSER_CAPTION_MARKERS = (
        "chrome", "google chrome", "edge", "microsoft edge", "firefox",
        "mozilla firefox", "brave", "opera", "safari",
    )

    def _safe_resolver_call(
        self,
        op_name: str,
        fn: Callable[[], _T_RES],
        failure_stage: str = "target_revalidation",
    ) -> Tuple[bool, Optional[_T_RES], Optional[str], Optional[Dict[str, Any]]]:
        """Execute a single IWindowResolver operation converting ordinary operational exceptions into structured failures."""
        try:
            return True, fn(), None, None
        except Exception as exc:
            diag = f"{type(exc).__name__}: {exc}"
            return (
                False,
                None,
                f"{self.name} resolver failure during '{op_name}' ({diag}).",
                {
                    "status": "RESOLVER_ERROR",
                    "operation": op_name,
                    "failure_stage": failure_stage,
                    "execution_attempted": failure_stage in ("execution_attempted", "unverified_observation"),
                    "exception_class": type(exc).__name__,
                    "diagnostic": diag,
                    "target": self.parameters.get("target", "") if isinstance(self.parameters, dict) else "",
                },
            )

    @staticmethod
    def _normalize_doc_stem(text: str) -> str:
        s = (text or "").strip().lower()
        for suffix in ("[modified]", "(modified)", "[unsaved]", "(unsaved)"):
            if s.endswith(suffix):
                s = s[: -len(suffix)].strip()
        return s.strip("*●• \t").lower()

    @classmethod
    def _split_caption_parts(cls, title: str) -> Tuple[str, str]:
        """Split 'Doc - App' captions from the right into (doc_part, app_part)."""
        clean = (title or "").strip()
        for sep in (" - ", " — ", " – "):
            if sep in clean:
                doc_part, app_part = clean.rsplit(sep, 1)
                return doc_part.strip(), app_part.strip()
        return "", clean

    @classmethod
    def _is_minor_or_same_app_title_change(
        cls,
        ref_title: str,
        live_title: str,
        *,
        is_destructive: bool,
    ) -> Tuple[bool, str, str]:
        """
        Evaluate explicit bound-window title continuity policy:
        - Empty live title -> rejected for all actions (TITLE_UNAVAILABLE).
        - Exact or dirty-indicator change ('Doc' <-> '*Doc' / '[Modified]') -> permitted for all actions.
        - Browser/app content swap with same trailing app caption:
          * Destructive (WindowClose): REJECTED (TITLE_CHANGED) — cannot verify intended content.
          * Non-destructive: PERMITTED when app caption matches; REJECTED if app caption changes.
        - Cross-app title replacement -> REJECTED (TITLE_CHANGED) for all actions.
        """
        ref_clean = (ref_title or "").strip()
        live_clean = (live_title or "").strip()
        if not live_clean:
            return False, "TITLE_UNAVAILABLE", "Target window title is empty after observation."
        if live_clean.lower() == ref_clean.lower():
            return True, "", ""

        ref_doc, ref_app = cls._split_caption_parts(ref_clean)
        live_doc, live_app = cls._split_caption_parts(live_clean)
        ref_norm = cls._normalize_doc_stem(ref_clean)
        live_norm = cls._normalize_doc_stem(live_clean)
        if ref_norm and ref_norm == live_norm:
            return True, "", ""

        same_app_caption = bool(ref_app and live_app and ref_app.lower() == live_app.lower())
        if same_app_caption:
            same_doc_stem = bool(
                ref_doc
                and live_doc
                and cls._normalize_doc_stem(ref_doc) == cls._normalize_doc_stem(live_doc)
            )
            if same_doc_stem:
                return True, "", ""
            if is_destructive:
                return (
                    False,
                    "TITLE_CHANGED",
                    f"Target window content changed ('{ref_clean}' -> '{live_clean}'); refusing destructive close.",
                )
            return True, "", ""

        return (
            False,
            "TITLE_CHANGED",
            f"Target window title identity changed unexpectedly ('{ref_clean}' -> '{live_clean}').",
        )

    def _validate_foreground_binding(
        self, was_validated: bool, target: str
    ) -> Tuple[bool, str, Optional[int], Optional[WindowInfo], Optional[Dict[str, Any]]]:
        """Revalidate an EphemeralForegroundIdentity against live window state, process identity, title policy, and freshness TTL."""
        fg_id = self.foreground_identity
        if fg_id is None:
            return False, "Missing foreground identity binding.", None, None, {"status": "INVALID_TARGET", "target": target}
        if fg_id is not self._initial_foreground_identity:
            return False, "Foreground identity binding was replaced after construction.", None, None, {
                "status": "INVALID_FOREGROUND_IDENTITY", "target": target
            }
        ok_fg_obj, fg_obj_msg = validate_foreground_identity_object(fg_id)
        if not ok_fg_obj:
            return False, f"Invalid foreground identity binding: {fg_obj_msg}", None, None, {
                "status": "INVALID_FOREGROUND_IDENTITY", "target": target
            }
        if isinstance(target, str) and is_raw_numeric_window_target(target):
            t_clean = re.sub(r"\s+", " ", target.strip())
            if not t_clean.isdigit() or int(t_clean) != fg_id.hwnd:
                return False, (
                    f"Target '{t_clean}' does not match bound foreground HWND {fg_id.hwnd}."
                ), None, None, {"status": "INVALID_TARGET", "hwnd": fg_id.hwnd, "target": target}

        age = time.monotonic() - fg_id.observed_at_monotonic
        if age < 0.0 or age > fg_id.ttl_seconds:
            return False, (
                f"Foreground observation for '{target}' exceeded freshness TTL ({age:.2f}s > {fg_id.ttl_seconds:.2f}s)."
            ), None, None, {"status": "STALE_OBSERVATION", "hwnd": fg_id.hwnd, "target": target}

        if was_validated and self.resolved_hwnd != fg_id.hwnd:
            return False, (
                f"Bound foreground HWND ({fg_id.hwnd}) differs from validated HWND ({self.resolved_hwnd})."
            ), None, None, {"status": "STALE_TARGET", "hwnd": self.resolved_hwnd, "new_hwnd": fg_id.hwnd, "target": target}

        ok_enum, windows_list, enum_msg, enum_err = self._safe_resolver_call(
            "enumerate_windows", self.window_resolver.enumerate_windows
        )
        if not ok_enum:
            return False, enum_msg or "Resolver failure.", None, None, enum_err

        existing = [w for w in (windows_list or []) if w.hwnd == fg_id.hwnd]
        if not existing:
            err_status = "STALE_TARGET" if was_validated else "WINDOW_NOT_FOUND"
            return False, f"Target foreground window HWND {fg_id.hwnd} is stale or closed.", None, None, {
                "status": err_status, "hwnd": fg_id.hwnd, "target": target
            }

        ok_get, target_info, get_msg, get_err = self._safe_resolver_call(
            "get_window_by_hwnd", lambda: self.window_resolver.get_window_by_hwnd(fg_id.hwnd)
        )
        if not ok_get:
            return False, get_msg or "Resolver failure.", None, None, get_err
        if target_info is None:
            return False, f"Target window HWND {fg_id.hwnd} is not available.", None, None, {
                "status": "WINDOW_NOT_FOUND", "hwnd": fg_id.hwnd, "target": target
            }

        if target_info.pid != fg_id.pid or (self.validated_pid is not None and target_info.pid != self.validated_pid):
            expected_pid = self.validated_pid if self.validated_pid is not None else fg_id.pid
            return False, (
                f"Target window HWND {fg_id.hwnd} identity changed (PID {target_info.pid} != observed {expected_pid})."
            ), None, None, {"status": "IDENTITY_CHANGED", "hwnd": fg_id.hwnd, "target": target}

        # Process executable identity revalidation (never fabricated from title)
        ok_proc, live_proc, proc_msg, proc_err = self._safe_resolver_call(
            "get_process_name", lambda: self.window_resolver.get_process_name(target_info)
        )
        if not ok_proc:
            return False, proc_msg or "Resolver failure.", None, None, proc_err
        if fg_id.process_name:
            exp_proc = os.path.basename(fg_id.process_name.strip()).lower()
            if not live_proc:
                return False, (
                    f"Target window HWND {fg_id.hwnd} lost verifiable process identity (expected '{fg_id.process_name}')."
                ), None, None, {"status": "PROCESS_IDENTITY_UNAVAILABLE", "hwnd": fg_id.hwnd, "target": target}
            got_proc = os.path.basename(str(live_proc).strip()).lower()
            if got_proc != exp_proc:
                return False, (
                    f"Target window HWND {fg_id.hwnd} process mismatch ('{got_proc}' != '{exp_proc}')."
                ), None, None, {
                    "status": "PROCESS_IDENTITY_MISMATCH",
                    "hwnd": fg_id.hwnd,
                    "expected_process": exp_proc,
                    "actual_process": got_proc,
                    "target": target,
                }
        elif fg_id.require_process_identity and not live_proc:
            return False, (
                f"Target window HWND {fg_id.hwnd} requires trustworthy process identity, which is unavailable."
            ), None, None, {"status": "PROCESS_IDENTITY_UNAVAILABLE", "hwnd": fg_id.hwnd, "target": target}

        # Title continuity policy (actively enforces both fg_id.title and self.validated_title)
        is_destructive = isinstance(self, WindowCloseAction)
        ref_titles = [fg_id.title]
        if was_validated and self.validated_title and self.validated_title.strip() not in ref_titles:
            ref_titles.append(self.validated_title.strip())
        for ref_title in ref_titles:
            title_ok, title_status, title_reason = self._is_minor_or_same_app_title_change(
                ref_title, target_info.title, is_destructive=is_destructive
            )
            if not title_ok:
                return False, title_reason, None, None, {
                    "status": title_status, "hwnd": fg_id.hwnd, "target": target
                }

        if fg_id.require_still_foreground:
            ok_fg, live_fg, fg_msg, fg_err = self._safe_resolver_call(
                "get_foreground_window", self.window_resolver.get_foreground_window
            )
            if not ok_fg:
                return False, fg_msg or "Resolver failure.", None, None, fg_err
            if live_fg is None or live_fg.hwnd != fg_id.hwnd or live_fg.pid != fg_id.pid:
                live_hwnd = live_fg.hwnd if live_fg is not None else None
                return False, (
                    f"Foreground window changed before execution (expected HWND {fg_id.hwnd}, active HWND {live_hwnd})."
                ), None, None, {"status": "FOREGROUND_CHANGED", "hwnd": fg_id.hwnd, "active_hwnd": live_hwnd, "target": target}

        return True, "Foreground binding revalidated.", fg_id.hwnd, target_info, None

    def _validate_target_window(self, target: Any) -> Tuple[bool, str, Optional[int], Optional[WindowInfo]]:
        """Validate target window for validate() and populate resolved_hwnd/validated_pid/validated_title."""
        ok_p, p_msg, safe_target = self._safe_target_param()
        if not ok_p:
            return False, p_msg, None, None
        if target != safe_target:
            return False, f"{self.name} target mismatch.", None, None
        if getattr(self, "_match_mode", "process") != self._constructed_match_mode or self._constructed_match_mode not in ("process", "title"):
            return False, f"{self.name} match_mode was modified or invalid.", None, None

        if self.foreground_identity is not None or self._initial_foreground_identity is not None:
            ok, msg, hwnd, target_info, _ = self._validate_foreground_binding(was_validated=False, target=safe_target)
            if not ok or hwnd is None or target_info is None:
                return False, msg, None, None
            if self.resolved_hwnd is not None and hwnd != self.resolved_hwnd:
                return False, f"Target resolved to different HWND ({hwnd}) than validated ({self.resolved_hwnd}).", None, None
            if self.validated_pid is not None and target_info.pid != self.validated_pid:
                return False, f"Target window HWND {hwnd} identity changed (PID {target_info.pid} != validated {self.validated_pid}).", None, None
            if self.resolved_hwnd is None:
                self.resolved_hwnd = hwnd
                self.validated_pid = target_info.pid
                self.validated_title = target_info.title
            self._validation_seal = _compute_validation_seal(
                self,
                (safe_target, self.resolved_hwnd, self.validated_pid, self.validated_title, id(self.window_resolver), id(self.foreground_identity), self._constructed_match_mode),
            )
            return True, "Validation successful.", hwnd, target_info

        success, msg, hwnd, status, _ = self._resolve_target(safe_target)
        for _ in range(STORE_APP_START_CHECKS):
            if self.resolved_hwnd is not None or status != "WINDOW_NOT_FOUND" or not self._a_store_app_is_starting():
                break
            time.sleep(STORE_APP_START_INTERVAL)
            success, msg, hwnd, status, _ = self._resolve_target(safe_target)
        if not success or hwnd is None:
            return False, msg, None, None

        if self.resolved_hwnd is not None and hwnd != self.resolved_hwnd:
            return False, f"Target resolved to different HWND ({hwnd}) than validated ({self.resolved_hwnd}).", None, None

        ok_get, target_info, get_msg, _ = self._safe_resolver_call(
            "get_window_by_hwnd", lambda: self.window_resolver.get_window_by_hwnd(hwnd)
        )
        if not ok_get:
            return False, get_msg or "Resolver failure.", None, None
        if target_info is None:
            return False, f"Target window HWND {hwnd} is not available.", None, None

        if self.validated_pid is not None and target_info.pid != self.validated_pid:
            return False, f"Target window HWND {hwnd} identity changed (PID {target_info.pid} != validated {self.validated_pid}).", None, None

        if self.resolved_hwnd is None:
            self.resolved_hwnd = hwnd
            self.validated_pid = target_info.pid
            self.validated_title = target_info.title
        self._validation_seal = _compute_validation_seal(
            self,
            (safe_target, self.resolved_hwnd, self.validated_pid, self.validated_title, id(self.window_resolver), id(self.foreground_identity), self._constructed_match_mode),
        )
        return True, "Validation successful.", hwnd, target_info

    @staticmethod
    def _nothing_to_do(hwnd: int, target: Any, state: WindowDisplayState) -> Tuple[bool, str, Dict[str, Any]]:
        """The window already is as asked. Nothing is sent to it, and the next step of a command may go on."""
        return True, f"The window (HWND {hwnd}) was already {state.value.lower()}.", {
            "status": "SUCCESS", "hwnd": hwnd, "display_state": state.value, "target": target, "already": True
        }

    def _revalidate_target_before_execute(
        self, target: Any
    ) -> Tuple[bool, str, Optional[int], Optional[WindowInfo], Optional[Dict[str, Any]]]:
        """Revalidate target identity (HWND, PID, foreground continuity/freshness) immediately before mutation."""
        ok_p, p_msg, safe_target = self._safe_target_param()
        if not ok_p:
            return False, p_msg, None, None, {"status": "INVALID_TARGET", "target": target if isinstance(target, str) else ""}
        if target != safe_target:
            return False, f"{self.name} target mismatch.", None, None, {"status": "INVALID_TARGET", "target": safe_target}
        if getattr(self, "_match_mode", "process") != self._constructed_match_mode or self._constructed_match_mode not in ("process", "title"):
            return False, f"{self.name} match_mode was modified or invalid.", None, None, {"status": "INVALID_TARGET", "target": safe_target}

        was_validated = (self.resolved_hwnd is not None)
        if was_validated:
            if not _verify_validation_seal(
                self,
                (safe_target, self.resolved_hwnd, self.validated_pid, self.validated_title, id(self.window_resolver), id(self.foreground_identity), self._constructed_match_mode),
            ):
                return False, f"{self.name} validation integrity seal missing or invalid.", None, None, {
                    "status": "INVALID_VALIDATION_SEAL", "target": safe_target
                }
        if self.foreground_identity is not None or self._initial_foreground_identity is not None:
            ok, msg, hwnd, target_info, err_data = self._validate_foreground_binding(was_validated=was_validated, target=safe_target)
            if ok and hwnd is not None:
                self.resolved_hwnd = hwnd
            return ok, msg, hwnd, target_info, err_data

        if was_validated:
            ok_enum, windows_list, enum_msg, enum_err = self._safe_resolver_call(
                "enumerate_windows", self.window_resolver.enumerate_windows
            )
            if not ok_enum:
                return False, enum_msg or "Resolver failure.", None, None, enum_err
            existing = [w for w in (windows_list or []) if w.hwnd == self.resolved_hwnd]
            if not existing:
                return False, f"Target window HWND {self.resolved_hwnd} is stale or closed.", None, None, {
                    "status": "STALE_TARGET", "hwnd": self.resolved_hwnd, "target": target
                }

        success, msg, hwnd, status, candidates = self._resolve_target(target)
        if not success or hwnd is None:
            err_data: Dict[str, Any] = {"status": status, "target": target}
            if candidates:
                err_data["candidates"] = candidates
            return False, msg, None, None, err_data

        if was_validated and self.resolved_hwnd != hwnd:
            return False, f"Target resolved to different HWND ({hwnd}) than validated ({self.resolved_hwnd}).", None, None, {
                "status": "STALE_TARGET", "hwnd": self.resolved_hwnd, "new_hwnd": hwnd, "target": target
            }

        self.resolved_hwnd = hwnd
        ok_get, target_info, get_msg, get_err = self._safe_resolver_call(
            "get_window_by_hwnd", lambda: self.window_resolver.get_window_by_hwnd(hwnd)
        )
        if not ok_get:
            return False, get_msg or "Resolver failure.", None, None, get_err
        if target_info is None:
            return False, f"Target window HWND {hwnd} is not available.", None, None, {
                "status": "WINDOW_NOT_FOUND", "hwnd": hwnd, "target": target
            }

        if self.validated_pid is not None and target_info.pid != self.validated_pid:
            return False, f"Target window HWND {hwnd} identity changed (PID {target_info.pid} != validated {self.validated_pid}).", None, None, {
                "status": "IDENTITY_CHANGED", "hwnd": hwnd, "target": target
            }

        if was_validated and self.validated_title and not (target_info.title or "").strip():
            return False, f"Target window HWND {hwnd} title is empty after validation.", None, None, {
                "status": "TITLE_UNAVAILABLE", "hwnd": hwnd, "target": target
            }

        return True, "Revalidated target.", hwnd, target_info, None

    def _a_store_app_is_starting(self) -> bool:
        """A window is there whose app cannot be told yet, so it may be the one that was asked for."""
        ok, windows, _, _ = self._safe_resolver_call("enumerate_windows", self.window_resolver.enumerate_windows)
        return bool(ok) and any(is_starting_store_app(w) for w in windows or [])

    def is_target_open(self) -> bool:
        """At least one window fits the target now, or that cannot be told."""
        return self._resolve_target(self._safe_target_value())[3] != "WINDOW_NOT_FOUND"

    def open_window(self) -> Optional[int]:
        """The handle of the one window that fits the target now, or None. Only for looking: every action checks again."""
        found, _message, hwnd, _status, _candidates = self._resolve_target(self._safe_target_value())
        return hwnd if found else None

    def fitting_windows(self) -> List[WindowInfo]:
        """The windows to choose from when several fit the target now, else nothing. Only for looking."""
        _found, _message, _hwnd, status, candidates = self._resolve_target(self._safe_target_value())
        if status != "AMBIGUOUS_TARGET":
            return []
        windows = [self.window_resolver.get_window_by_hwnd(hwnd) for hwnd in candidates]
        return [] if None in windows else windows

    def _resolve_target(self, target: str) -> Tuple[bool, str, Optional[int], Optional[str], List[int]]:
        """
        Internal target resolution helper.
        Resolves strictly by numeric HWND, process identity (via alias/process map),
        or whole-word title tokens. Rejects positional/relational targets and fails
        closed on 0 or >1 matches (listing candidates).
        Returns (success, message, resolved_hwnd, failure_status, candidate_hwnds).
        """
        if not target or not isinstance(target, str) or not target.strip():
            return False, "Window target cannot be empty.", None, "INVALID_TARGET", []

        target_clean = re.sub(r"\s+", " ", target.strip())
        if is_positional_or_relational_window_target(target_clean):
            return (
                False,
                f"Invalid window target '{target_clean}': positional or relational words are never valid window targets.",
                None,
                "INVALID_TARGET",
                [],
            )

        ok_enum, windows_list, enum_msg, _ = self._safe_resolver_call(
            "enumerate_windows", self.window_resolver.enumerate_windows
        )
        if not ok_enum:
            return False, enum_msg or "Resolver failure.", None, "RESOLVER_ERROR", []
        windows_list = windows_list or []

        # Numeric HWND lookup
        if target_clean.isdigit():
            hwnd = int(target_clean)
            existing = [w for w in windows_list if w.hwnd == hwnd]
            if not existing:
                return False, f"Window not found for HWND {hwnd}.", None, "WINDOW_NOT_FOUND", []
            return True, "Target resolved by HWND.", hwnd, None, [hwnd]

        matches: List[WindowInfo] = []
        mode = self._constructed_match_mode if getattr(self, "_match_mode", "process") == self._constructed_match_mode else "process"
        for win in windows_list:
            if is_app_popup(win):
                continue
            ok_proc, proc_val, proc_msg, _ = self._safe_resolver_call(
                "get_process_name", lambda w=win: self.window_resolver.get_process_name(w)
            )
            if not ok_proc:
                return False, proc_msg or "Resolver failure.", None, "RESOLVER_ERROR", []
            resolved_proc = proc_val if isinstance(proc_val, str) and proc_val.strip() else None
            if window_matches_target(win, target_clean, resolved_proc_name=resolved_proc, match_mode=mode):
                matches.append(win)

        # M13.1: real apps also own hidden helper windows (every Notepad has "Default IME"). Every window action
        # refuses a hidden window, so one is never a candidate next to a visible one. If only hidden windows
        # match they are kept, and the action still refuses. Two visible matches stay ambiguous. A hidden window
        # can also be the app's main one (closed to the tray), so the approval prompt names those left out.
        visible = [w for w in matches if w.is_visible]
        self.hidden_titles_left_out = tuple(
            w.title for w in matches
            if visible and not w.is_visible and w.title.strip() and w.class_name not in _HELPER_WINDOW_CLASSES
        )
        # Browsers draw their bubbles ("Restore pages?") as visible windows without a title (M46, seen with Brave). Next to
        # a window that has one, such a window is not what a name means. The prompt says that it was left out. Never for
        # a close, which can lose work: there ARC still asks which one.
        titled = [w for w in visible if w.title.strip()] if self._UNTITLED_CAN_BE_LEFT_OUT else []
        self.untitled_left_out = len(visible) - len(titled) if titled else 0
        matches = titled or visible or matches

        if not matches:
            return False, f"Window not found matching target '{target_clean}'.", None, "WINDOW_NOT_FOUND", []
        if len(matches) > 1 and not visible:
            return (
                False,
                f"'{target_clean}' has no window on the screen. If it is still starting, wait a moment and try again.",
                None,
                "NO_VISIBLE_WINDOW",
                [],
            )
        if len(matches) > 1:
            hwnds = [m.hwnd for m in matches]
            cand_desc = ", ".join(f"{m.title!r} (HWND {m.hwnd})" for m in matches)
            return (
                False,
                f"Ambiguous target: {len(matches)} windows match '{target_clean}'. Candidates: {cand_desc}.",
                None,
                "AMBIGUOUS_TARGET",
                hwnds,
            )

        return True, "Target resolved uniquely.", matches[0].hwnd, None, [matches[0].hwnd]

    def validate(self) -> Tuple[bool, str]:
        target = self.parameters.get("target", "")
        success, msg, hwnd, _, _ = self._resolve_target(target)
        if not success:
            return False, msg
        self.resolved_hwnd = hwnd
        return True, "Validation successful."

    def observe(self) -> Tuple[bool, str]:
        target = self.parameters.get("target", "")
        return True, f"Basic observation: Window operation on '{target}' completed."

    def rollback(self) -> Tuple[bool, str]:
        return False, f"Rollback is not supported for {self.name}."


class WindowFocusAction(BaseWindowAction):
    """Action to bring a desktop window to the foreground and activate it."""

    def __init__(
        self,
        target: str,
        window_resolver: Optional[IWindowResolver] = None,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(
            name="WindowFocus",
            target=target,
            window_resolver=window_resolver,
            risk_level=RiskLevel.LOW,
            foreground_identity=foreground_identity,
            match_mode=match_mode,
        )

    def validate(self) -> Tuple[bool, str]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info = self._validate_target_window(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg

        # Pre-execution target state checks (Milestone M5D.6)
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot focus hidden window (HWND {hwnd})."
        if target_info.display_state == WindowDisplayState.MINIMIZED:
            return False, f"Cannot focus minimized window (HWND {hwnd}). Restoring minimized windows is unsupported in M5D.6."

        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info, err_data = self._revalidate_target_before_execute(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg, err_data or {"status": "ACTION_FAILED", "target": target}

        # Hidden target check (Test H)
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot focus hidden window (HWND {hwnd}).", {
                "status": "WINDOW_HIDDEN", "hwnd": hwnd, "target": target
            }

        # Minimized target check (Test G)
        if target_info.display_state == WindowDisplayState.MINIMIZED:
            return False, f"Cannot focus minimized window (HWND {hwnd}). Restoring minimized windows is unsupported in M5D.6.", {
                "status": "WINDOW_MINIMIZED", "hwnd": hwnd, "target": target
            }

        # Request foreground activation through resolver abstraction
        ok_act, activated, act_msg, act_err = self._safe_resolver_call(
            "set_foreground_window",
            lambda: self.window_resolver.set_foreground_window(hwnd),
            failure_stage="execution_attempted",
        )
        if not ok_act:
            if isinstance(act_err, dict):
                act_err.setdefault("hwnd", hwnd)
            return False, act_msg or "Resolver failure.", act_err or {"status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"}
        if not activated:
            return False, f"Failed to activate window HWND {hwnd}.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "target": target
            }

        ok_fg, fg, fg_msg, fg_err = self._safe_resolver_call(
            "get_foreground_window",
            self.window_resolver.get_foreground_window,
            failure_stage="unverified_observation",
        )
        if not ok_fg:
            if isinstance(fg_err, dict):
                fg_err.setdefault("hwnd", hwnd)
            return False, fg_msg or "Resolver failure.", fg_err or {"status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "unverified_observation"}
        title = fg.title if fg else ""
        return True, f"Focused window '{title}' (HWND {hwnd}).", {
            "status": "SUCCESS", "hwnd": hwnd, "title": title, "target": target
        }

    def get_expected_state(self) -> ExpectedState:
        target = self.parameters.get("target", "")
        is_digit = target.isdigit()
        bound_hwnd = self.resolved_hwnd or (self.foreground_identity.hwnd if self.foreground_identity else None)
        return ExpectedState(
            process_name=None,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Window matching '{target}' is foreground.",
            window_state=ExpectedWindowState(
                target_hwnd=int(target) if is_digit else bound_hwnd,
                expected_title_contains=target if (not is_digit and bound_hwnd is None) else None,
                require_foreground=True,
                require_visible=True,
                require_responsive=True,
            ),
        )


class WindowMinimizeAction(BaseWindowAction):
    """Action to minimize a desktop window."""

    def __init__(
        self,
        target: str,
        window_resolver: Optional[IWindowResolver] = None,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(
            name="WindowMinimize",
            target=target,
            window_resolver=window_resolver,
            risk_level=RiskLevel.LOW,
            foreground_identity=foreground_identity,
            match_mode=match_mode,
        )

    def validate(self) -> Tuple[bool, str]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info = self._validate_target_window(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg

        # Pre-execution target state checks (Milestone M5D.7)
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot minimize hidden window (HWND {hwnd})."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info, err_data = self._revalidate_target_before_execute(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg, err_data or {"status": "ACTION_FAILED", "target": target}

        # Hidden target check
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot minimize hidden window (HWND {hwnd}).", {
                "status": "WINDOW_HIDDEN", "hwnd": hwnd, "target": target
            }

        # Already-minimized target check
        if target_info.display_state == WindowDisplayState.MINIMIZED:
            return self._nothing_to_do(hwnd, target, target_info.display_state)

        # Request minimize transition through resolver abstraction
        ok_min, minimized, min_msg, min_err = self._safe_resolver_call(
            "minimize_window",
            lambda: self.window_resolver.minimize_window(hwnd),
            failure_stage="execution_attempted",
        )
        if not ok_min:
            if isinstance(min_err, dict):
                min_err.setdefault("hwnd", hwnd)
            return False, min_msg or "Resolver failure.", min_err or {"status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"}
        if not minimized:
            return False, f"Failed to minimize window HWND {hwnd}.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "target": target
            }

        return True, f"Minimized window HWND {hwnd}.", {
            "status": "SUCCESS", "hwnd": hwnd, "display_state": WindowDisplayState.MINIMIZED.value, "target": target
        }

    def get_expected_state(self) -> ExpectedState:
        target = self.parameters.get("target", "")
        is_digit = target.isdigit()
        bound_hwnd = self.resolved_hwnd or (self.foreground_identity.hwnd if self.foreground_identity else None)
        return ExpectedState(
            process_name=None,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Window matching '{target}' is minimized.",
            window_state=ExpectedWindowState(
                target_hwnd=int(target) if is_digit else bound_hwnd,
                expected_title_contains=target if (not is_digit and bound_hwnd is None) else None,
                expected_display_state=WindowDisplayState.MINIMIZED,
                require_foreground=False,
                require_visible=True,
                require_responsive=True,
            ),
        )


class WindowMaximizeAction(BaseWindowAction):
    """Action to maximize a desktop window."""

    def __init__(
        self,
        target: str,
        window_resolver: Optional[IWindowResolver] = None,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(
            name="WindowMaximize",
            target=target,
            window_resolver=window_resolver,
            risk_level=RiskLevel.LOW,
            foreground_identity=foreground_identity,
            match_mode=match_mode,
        )

    def validate(self) -> Tuple[bool, str]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info = self._validate_target_window(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg

        # Pre-execution target state checks (Milestone M5D.9)
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot maximize hidden window (HWND {hwnd})."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info, err_data = self._revalidate_target_before_execute(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg, err_data or {"status": "ACTION_FAILED", "target": target}

        # Hidden target check
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot maximize hidden window (HWND {hwnd}).", {
                "status": "WINDOW_HIDDEN", "hwnd": hwnd, "target": target
            }

        # Already-maximized target check (including detecting external state changes between validation and execution)
        if target_info.display_state == WindowDisplayState.MAXIMIZED:
            return self._nothing_to_do(hwnd, target, target_info.display_state)

        # Request maximize transition through resolver abstraction
        ok_max, maximized, max_msg, max_err = self._safe_resolver_call(
            "maximize_window",
            lambda: self.window_resolver.maximize_window(hwnd),
            failure_stage="execution_attempted",
        )
        if not ok_max:
            if isinstance(max_err, dict):
                max_err.setdefault("hwnd", hwnd)
            return False, max_msg or "Resolver failure.", max_err or {"status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"}
        if not maximized:
            return False, f"Failed to maximize window HWND {hwnd}.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "target": target
            }

        return True, f"Maximized window HWND {hwnd}.", {
            "status": "SUCCESS", "hwnd": hwnd, "display_state": WindowDisplayState.MAXIMIZED.value, "target": target
        }

    def get_expected_state(self) -> ExpectedState:
        target = self.parameters.get("target", "")
        is_digit = target.isdigit()
        bound_hwnd = self.resolved_hwnd or (self.foreground_identity.hwnd if self.foreground_identity else None)
        return ExpectedState(
            process_name=None,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Window matching '{target}' is maximized.",
            window_state=ExpectedWindowState(
                target_hwnd=int(target) if is_digit else bound_hwnd,
                expected_title_contains=target if (not is_digit and bound_hwnd is None) else None,
                expected_display_state=WindowDisplayState.MAXIMIZED,
                require_foreground=False,
                require_visible=True,
                require_responsive=True,
            ),
        )


class WindowRestoreAction(BaseWindowAction):
    """Action to give a minimized or maximized window its normal size, also if it was maximized before it was minimized."""

    def __init__(
        self,
        target: str,
        window_resolver: Optional[IWindowResolver] = None,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(
            name="WindowRestore",
            target=target,
            window_resolver=window_resolver,
            risk_level=RiskLevel.LOW,
            foreground_identity=foreground_identity,
            match_mode=match_mode,
        )

    def validate(self) -> Tuple[bool, str]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info = self._validate_target_window(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg

        # Pre-execution target state checks (Milestone M5D.8)
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot restore hidden window (HWND {hwnd})."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target = self._safe_target_value()
        ok, msg, hwnd, target_info, err_data = self._revalidate_target_before_execute(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg, err_data or {"status": "ACTION_FAILED", "target": target}

        # Hidden target check
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot restore hidden window (HWND {hwnd}).", {
                "status": "WINDOW_HIDDEN", "hwnd": hwnd, "target": target
            }

        if target_info.display_state == WindowDisplayState.NORMAL:
            return self._nothing_to_do(hwnd, target, target_info.display_state)

        # Request restore transition through resolver abstraction
        ok_rst, restored, rst_msg, rst_err = self._safe_resolver_call(
            "restore_window",
            lambda: self.window_resolver.restore_window(hwnd),
            failure_stage="execution_attempted",
        )
        if not ok_rst:
            if isinstance(rst_err, dict):
                rst_err.setdefault("hwnd", hwnd)
            return False, rst_msg or "Resolver failure.", rst_err or {"status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"}
        if not restored:
            return False, f"Failed to restore window HWND {hwnd}.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "target": target
            }

        ok_post, post_info, post_msg, post_err = self._look_again(hwnd)
        if ok_post and post_info and post_info.display_state == WindowDisplayState.MAXIMIZED \
                and target_info.display_state == WindowDisplayState.MINIMIZED:
            if (post_info.pid, post_info.process_name) != (target_info.pid, target_info.process_name):
                return False, f"Window HWND {hwnd} now belongs to another program.", {
                    "status": "STALE_TARGET", "hwnd": hwnd, "target": target
                }
            # Windows brings a window that was maximized before it was minimized back as maximized. "Restore" promises
            # the normal size, so that a move or resize can follow.
            ok_rst, _restored, rst_msg, rst_err = self._safe_resolver_call(
                "restore_window",
                lambda: self.window_resolver.restore_window(hwnd),
                failure_stage="execution_attempted",
            )
            if not ok_rst:
                if isinstance(rst_err, dict):
                    rst_err.setdefault("hwnd", hwnd)
                return False, rst_msg or "Resolver failure.", rst_err or {"status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"}
            ok_post, post_info, post_msg, post_err = self._look_again(hwnd)
        if not ok_post:
            if isinstance(post_err, dict):
                post_err.setdefault("hwnd", hwnd)
            return False, post_msg or "Resolver failure.", post_err or {"status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "unverified_observation"}
        final_ds = post_info.display_state.value if post_info else WindowDisplayState.NORMAL.value
        if final_ds == WindowDisplayState.MAXIMIZED.value:
            return False, "The window is still maximized.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "display_state": final_ds, "target": target
            }

        return True, f"Restored window HWND {hwnd}.", {
            "status": "SUCCESS", "hwnd": hwnd, "display_state": final_ds, "target": target
        }

    def _look_again(self, hwnd: int):
        return self._safe_resolver_call(
            "get_window_by_hwnd",
            lambda: self.window_resolver.get_window_by_hwnd(hwnd),
            failure_stage="unverified_observation",
        )

    def get_expected_state(self) -> ExpectedState:
        target = self.parameters.get("target", "")
        is_digit = target.isdigit()
        bound_hwnd = self.resolved_hwnd or (self.foreground_identity.hwnd if self.foreground_identity else None)
        return ExpectedState(
            process_name=None,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Window matching '{target}' is restored.",
            window_state=ExpectedWindowState(
                target_hwnd=int(target) if is_digit else bound_hwnd,
                expected_title_contains=target if (not is_digit and bound_hwnd is None) else None,
                expected_display_state=WindowDisplayState.NORMAL,
                require_foreground=False,
                require_visible=True,
                require_responsive=True,
            ),
        )


class WindowCloseAction(BaseWindowAction):
    """
    Action to request closure of a desktop window via resolver abstraction.

    SAFETY & INTEGRITY INVARIANTS (Milestone M5D.10):
    - Must receive an explicit IWindowResolver via dependency injection.
    - Operates strictly on a validated, existing, uniquely identified window handle.
    - Dispatches standard window close request (WM_CLOSE); NEVER force-terminates processes.
    - Zero taskkill, TerminateProcess, or blind keystroke automation.
    - Revalidates target identity (HWND, PID) immediately before execution.
    - Refuses ambiguous, missing, stale, or externally altered targets.
    - Independent verification determines whether closure actually succeeded.
    - Never closes the window that ARC runs in (as AppCloser refuses the programs ARC may run in).
    """

    _UNTITLED_CAN_BE_LEFT_OUT = False
    _OWN_WINDOW = "ARC does not close the window it runs in. Type 'exit' to end ARC."

    def __init__(
        self,
        target: str,
        window_resolver: Optional[IWindowResolver] = None,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(
            name="WindowClose",
            target=target,
            window_resolver=window_resolver,
            risk_level=RiskLevel.LOW,
            foreground_identity=foreground_identity,
            match_mode=match_mode,
        )

    def validate(self) -> Tuple[bool, str]:
        # SAFETY FREEZE (M5D.26 Option A): Close actions are disabled during development mode
        if os.environ.get("ANTIGRAVITY_AGENT") is not None:
            return False, "Close actions are disabled in development mode."

        ok_p, p_msg, target = self._safe_target_param()
        if not ok_p:
            return False, p_msg
        ok_tgt, tgt_msg = validate_window_close_target(target, self.foreground_identity)
        if not ok_tgt:
            return False, tgt_msg

        ok, msg, hwnd, target_info = self._validate_target_window(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg

        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot close hidden window (HWND {hwnd})."
        if self.window_resolver.is_own_window(target_info):
            return False, self._OWN_WINDOW

        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target = self._safe_target_value()
        # SAFETY FREEZE (M5D.26 Option A): Prevent direct action execution during development freeze
        if os.environ.get("ANTIGRAVITY_AGENT") is not None:
            return False, "Close actions are disabled in development mode.", {
                "status": "SAFETY_BLOCKED", "target": target
            }

        ok_p, p_msg, safe_target = self._safe_target_param()
        if not ok_p:
            return False, p_msg, {"status": "INVALID_TARGET", "target": target}
        target = safe_target
        ok_tgt, tgt_msg = validate_window_close_target(target, self.foreground_identity)
        if not ok_tgt:
            return False, tgt_msg, {"status": "INVALID_TARGET", "target": target}

        ok, msg, hwnd, target_info, err_data = self._revalidate_target_before_execute(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg, err_data or {"status": "ACTION_FAILED", "target": target}

        # Hidden target check (Milestone M5D.26)
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot close hidden window (HWND {hwnd}).", {
                "status": "WINDOW_HIDDEN", "hwnd": hwnd, "target": target
            }

        if self.window_resolver.is_own_window(target_info):
            return False, self._OWN_WINDOW, {"status": "SAFETY_BLOCKED", "hwnd": hwnd, "target": target}

        # Execution-pipeline close authorization boundary (Milestone M5D.27 / Hardened M5D.28 / M5D.30)
        close_exc_box: List[Tuple[Optional[str], Optional[Dict[str, Any]]]] = []

        def _guarded_close_dispatch() -> bool:
            ok_cls, res_cls, cls_msg, cls_err = self._safe_resolver_call(
                "close_window",
                lambda: self.window_resolver.close_window(hwnd),
                failure_stage="execution_attempted",
            )
            if not ok_cls:
                close_exc_box.append((cls_msg, cls_err))
                return False
            return bool(res_cls)

        dispatched, auth_msg, closed = dispatch_close_operation(
            action_name=self.name,
            target=target,
            dispatch_fn=_guarded_close_dispatch,
            action_obj=self,
            verify_fn=verify_close_authorization,
        )
        if not dispatched:
            status = "SAFETY_BLOCKED" if "development" in auth_msg.lower() else "AUTHORIZATION_REQUIRED"
            return False, auth_msg, {
                "status": status, "hwnd": hwnd, "target": target
            }

        if close_exc_box:
            cls_msg, cls_err = close_exc_box[0]
            if isinstance(cls_err, dict):
                cls_err.setdefault("hwnd", hwnd)
            return False, cls_msg or "Resolver failure.", cls_err or {
                "status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"
            }

        # Close dispatch result evaluated inside _DISPATCH_LOCK
        if not closed:
            return False, f"Failed to dispatch close request for window HWND {hwnd}.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "target": target
            }

        return True, f"Dispatched close request for window HWND {hwnd}.", {
            "status": "SUCCESS", "hwnd": hwnd, "title": target_info.title, "target": target
        }

    def get_expected_state(self) -> ExpectedState:
        target = self.parameters.get("target", "")
        is_digit = target.isdigit()
        bound_hwnd = self.resolved_hwnd or (self.foreground_identity.hwnd if self.foreground_identity else None)
        return ExpectedState(
            process_name=None,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Window matching '{target}' is closed.",
            window_state=ExpectedWindowState(
                target_hwnd=int(target) if is_digit else bound_hwnd,
                expected_title_contains=target if (not is_digit and bound_hwnd is None) else None,
                expect_closed=True,
                require_visible=False,
                require_responsive=False,
                require_foreground=False,
            ),
        )


class WindowMoveAction(BaseWindowAction):
    """
    Action to move a desktop window to specified screen coordinates (x, y) via resolver abstraction.

    SAFETY & INTEGRITY INVARIANTS (Milestone M5D.12):
    - Must receive an explicit IWindowResolver via dependency injection.
    - Operates strictly on a validated, existing, uniquely identified window handle.
    - Dispatches window move request via resolver abstraction; NEVER executes unauthorized live Win32 calls.
    - Requires explicit integer destination coordinates (x, y).
    - Multi-monitor setups supported (negative coordinates permitted for secondary monitors).
    - Rejects missing, non-integer, bool, float, or out-of-bounds coordinates (|coord| > 100,000).
    - Revalidates target identity (HWND, PID, title) immediately before execution.
    - Refuses ambiguous, missing, stale, or externally altered targets.
    - Independent verification determines whether movement actually succeeded.
    """

    def __init__(
        self,
        target: str,
        x: Any = None,
        y: Any = None,
        window_resolver: Optional[IWindowResolver] = None,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(
            name="WindowMove",
            target=target,
            window_resolver=window_resolver,
            risk_level=RiskLevel.LOW,
            foreground_identity=foreground_identity,
            match_mode=match_mode,
        )
        self.parameters["x"] = x
        self.parameters["y"] = y
        self._constructed_x: Any = x
        self._constructed_y: Any = y

    def _validate_coordinates(self) -> Tuple[bool, str]:
        """Validate x and y coordinate types and bounds."""
        if not isinstance(self.parameters, dict):
            return False, "Invalid WindowMove parameters: expected dict."
        if "x" not in self.parameters or self.parameters["x"] is None:
            return False, "Missing required coordinate 'x'."
        if "y" not in self.parameters or self.parameters["y"] is None:
            return False, "Missing required coordinate 'y'."

        x = self.parameters["x"]
        y = self.parameters["y"]

        if x != self._constructed_x or y != self._constructed_y or type(x) is not type(self._constructed_x) or type(y) is not type(self._constructed_y):
            return False, "WindowMove coordinates were modified after construction."

        if not isinstance(x, int) or isinstance(x, bool):
            return False, f"Coordinate 'x' must be an integer, got {type(x).__name__}."
        if not isinstance(y, int) or isinstance(y, bool):
            return False, f"Coordinate 'y' must be an integer, got {type(y).__name__}."

        if abs(x) > 100_000:
            return False, f"Coordinate 'x' is out of bounded virtual desktop range (|x| <= 100000), got {x}."
        if abs(y) > 100_000:
            return False, f"Coordinate 'y' is out of bounded virtual desktop range (|y| <= 100000), got {y}."

        return True, "Coordinates valid."

    def validate(self) -> Tuple[bool, str]:
        coord_valid, coord_msg = self._validate_coordinates()
        if not coord_valid:
            return False, coord_msg

        ok_p, p_msg, target = self._safe_target_param()
        if not ok_p:
            return False, p_msg
        ok, msg, hwnd, target_info = self._validate_target_window(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot move hidden window (HWND {hwnd})."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target = self._safe_target_value()
        coord_valid, coord_msg = self._validate_coordinates()
        if not coord_valid:
            return False, coord_msg, {"status": "INVALID_COORDINATES", "target": target}
        ok_p, p_msg, safe_target = self._safe_target_param()
        if not ok_p:
            return False, p_msg, {"status": "INVALID_TARGET", "target": target}
        target = safe_target

        x = self._constructed_x
        y = self._constructed_y
        ok, msg, hwnd, target_info, err_data = self._revalidate_target_before_execute(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg, err_data or {"status": "ACTION_FAILED", "target": target}

        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot move hidden window (HWND {hwnd}).", {
                "status": "WINDOW_HIDDEN", "hwnd": hwnd, "target": target
            }
        # Not in validate(): an earlier step of the same chain may restore the window.
        if target_info.display_state in (WindowDisplayState.MAXIMIZED, WindowDisplayState.MINIMIZED):
            return False, f"The window is {target_info.display_state.value.lower()}. Restore it first, then move it.", {
                "status": "WINDOW_NOT_RESTORED", "hwnd": hwnd, "target": target
            }

        # Request window move through resolver abstraction
        ok_mv, moved, mv_msg, mv_err = self._safe_resolver_call(
            "move_window",
            lambda: self.window_resolver.move_window(hwnd, x, y),
            failure_stage="execution_attempted",
        )
        if not ok_mv:
            if isinstance(mv_err, dict):
                mv_err.setdefault("hwnd", hwnd)
            return False, mv_msg or "Resolver failure.", mv_err or {
                "status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"
            }
        if not moved:
            return False, f"Failed to dispatch move request for window HWND {hwnd}.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "target": target, "x": x, "y": y
            }

        return True, f"Dispatched move request for window HWND {hwnd} to ({x}, {y}).", {
            "status": "SUCCESS", "hwnd": hwnd, "target": target, "x": x, "y": y
        }

    def get_expected_state(self) -> ExpectedState:
        target = self.parameters.get("target", "")
        is_digit = target.isdigit()
        x = self.parameters.get("x")
        y = self.parameters.get("y")
        bound_hwnd = self.resolved_hwnd or (self.foreground_identity.hwnd if self.foreground_identity else None)
        return ExpectedState(
            process_name=None,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Window matching '{target}' moved to ({x}, {y}).",
            window_state=ExpectedWindowState(
                target_hwnd=int(target) if is_digit else bound_hwnd,
                expected_title_contains=target if (not is_digit and bound_hwnd is None) else None,
                expected_x=x if isinstance(x, int) and not isinstance(x, bool) else None,
                expected_y=y if isinstance(y, int) and not isinstance(y, bool) else None,
                require_visible=True,
                require_responsive=True,
                require_foreground=False,
            ),
        )


class WindowResizeAction(BaseWindowAction):
    """
    Action to resize a desktop window to specified dimensions (width x height) via resolver abstraction.

    SAFETY & INTEGRITY INVARIANTS (Milestone M5D.13):
    - Must receive an explicit IWindowResolver via dependency injection.
    - Operates strictly on a validated, existing, uniquely identified window handle.
    - Dispatches window resize request via resolver abstraction; NEVER executes unauthorized live Win32 calls.
    - Requires explicit positive integer destination dimensions (width, height).
    - Rejects missing, non-integer, bool, float, negative, zero, or out-of-bounds dimensions (dimension > 50,000).
    - Revalidates target identity (HWND, PID, title) immediately before execution.
    - Refuses ambiguous, missing, stale, or externally altered targets.
    - Independent verification determines whether resizing actually succeeded.
    """

    def __init__(
        self,
        target: str,
        width: Any = None,
        height: Any = None,
        window_resolver: Optional[IWindowResolver] = None,
        foreground_identity: Optional[EphemeralForegroundIdentity] = None,
        match_mode: str = "process",
    ):
        super().__init__(
            name="WindowResize",
            target=target,
            window_resolver=window_resolver,
            risk_level=RiskLevel.LOW,
            foreground_identity=foreground_identity,
            match_mode=match_mode,
        )
        self.parameters["width"] = width
        self.parameters["height"] = height
        self._constructed_width: Any = width
        self._constructed_height: Any = height

    def _validate_dimensions(self) -> Tuple[bool, str]:
        """Validate width and height dimension types, positivity, and bounds."""
        if not isinstance(self.parameters, dict):
            return False, "Invalid WindowResize parameters: expected dict."
        if "width" not in self.parameters or self.parameters["width"] is None:
            return False, "Missing required dimension 'width'."
        if "height" not in self.parameters or self.parameters["height"] is None:
            return False, "Missing required dimension 'height'."

        w = self.parameters["width"]
        h = self.parameters["height"]

        if w != self._constructed_width or h != self._constructed_height or type(w) is not type(self._constructed_width) or type(h) is not type(self._constructed_height):
            return False, "WindowResize dimensions were modified after construction."

        if not isinstance(w, int) or isinstance(w, bool):
            return False, f"Dimension 'width' must be an integer, got {type(w).__name__}."
        if not isinstance(h, int) or isinstance(h, bool):
            return False, f"Dimension 'height' must be an integer, got {type(h).__name__}."

        if w <= 0:
            return False, f"Dimension 'width' must be a positive integer, got {w}."
        if h <= 0:
            return False, f"Dimension 'height' must be a positive integer, got {h}."

        if w > 50_000:
            return False, f"Dimension 'width' exceeds maximum supported dimension (50000), got {w}."
        if h > 50_000:
            return False, f"Dimension 'height' exceeds maximum supported dimension (50000), got {h}."

        return True, "Dimensions valid."

    def validate(self) -> Tuple[bool, str]:
        dim_valid, dim_msg = self._validate_dimensions()
        if not dim_valid:
            return False, dim_msg

        ok_p, p_msg, target = self._safe_target_param()
        if not ok_p:
            return False, p_msg
        ok, msg, hwnd, target_info = self._validate_target_window(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg
        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot resize hidden window (HWND {hwnd})."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target = self._safe_target_value()
        dim_valid, dim_msg = self._validate_dimensions()
        if not dim_valid:
            return False, dim_msg, {"status": "INVALID_DIMENSIONS", "target": target}
        ok_p, p_msg, safe_target = self._safe_target_param()
        if not ok_p:
            return False, p_msg, {"status": "INVALID_TARGET", "target": target}
        target = safe_target

        width = self._constructed_width
        height = self._constructed_height
        ok, msg, hwnd, target_info, err_data = self._revalidate_target_before_execute(target)
        if not ok or hwnd is None or target_info is None:
            return False, msg, err_data or {"status": "ACTION_FAILED", "target": target}

        if not target_info.is_visible or target_info.display_state == WindowDisplayState.HIDDEN:
            return False, f"Cannot resize hidden window (HWND {hwnd}).", {
                "status": "WINDOW_HIDDEN", "hwnd": hwnd, "target": target
            }
        # Not in validate(): an earlier step of the same chain may restore the window.
        if target_info.display_state in (WindowDisplayState.MAXIMIZED, WindowDisplayState.MINIMIZED):
            return False, f"The window is {target_info.display_state.value.lower()}. Restore it first, then resize it.", {
                "status": "WINDOW_NOT_RESTORED", "hwnd": hwnd, "target": target
            }

        # Request window resize through resolver abstraction
        ok_rsz, resized, rsz_msg, rsz_err = self._safe_resolver_call(
            "resize_window",
            lambda: self.window_resolver.resize_window(hwnd, width, height),
            failure_stage="execution_attempted",
        )
        if not ok_rsz:
            if isinstance(rsz_err, dict):
                rsz_err.setdefault("hwnd", hwnd)
            return False, rsz_msg or "Resolver failure.", rsz_err or {
                "status": "RESOLVER_ERROR", "hwnd": hwnd, "target": target, "failure_stage": "execution_attempted"
            }
        if not resized:
            return False, f"Failed to dispatch resize request for window HWND {hwnd}.", {
                "status": "ACTION_FAILED", "hwnd": hwnd, "target": target, "width": width, "height": height
            }

        return True, f"Dispatched resize request for window HWND {hwnd} to ({width}x{height}).", {
            "status": "SUCCESS", "hwnd": hwnd, "target": target, "width": width, "height": height
        }

    def get_expected_state(self) -> ExpectedState:
        target = self.parameters.get("target", "")
        is_digit = target.isdigit()
        width = self.parameters.get("width")
        height = self.parameters.get("height")
        bound_hwnd = self.resolved_hwnd or (self.foreground_identity.hwnd if self.foreground_identity else None)
        return ExpectedState(
            process_name=None,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Window matching '{target}' resized to ({width}x{height}).",
            window_state=ExpectedWindowState(
                target_hwnd=int(target) if is_digit else bound_hwnd,
                expected_title_contains=target if (not is_digit and bound_hwnd is None) else None,
                expected_width=width if isinstance(width, int) and not isinstance(width, bool) else None,
                expected_height=height if isinstance(height, int) and not isinstance(height, bool) else None,
                require_visible=True,
                require_responsive=True,
                require_foreground=False,
            ),
        )

