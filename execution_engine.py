"""
ARC Execution Engine - Milestone 1B
Executes Action Plans, enforces safety risk policies, orchestrates Observer & Verifier, records ExecutionTrace, and produces ExecutionResult.
"""

import contextlib
import os
import re
from contextvars import ContextVar
from types import MappingProxyType
from typing import List, Dict, Any, Optional, Set, Tuple, Collection, Mapping, Sequence
from unittest.mock import MagicMock, Mock, NonCallableMock, Base as _MockBase
from models import (
    ActionSpec, Intent, Plan, ExecutionResult, ExecutionStatus, FailureCategory,
    RiskLevel, VerificationResult, validate_foreground_identity_object,
    SemanticIntentSnapshot, SemanticActionSnapshot, freeze_semantic_value,
)
from actions import (
    Action,
    AppLaunchAction,
    FileOpenAction,
    BaseWebAction,
    WebOpenAction,
    WebSearchAction,
    CreateFilePrepareAction,
    AppCloseAction,
    BaseWindowAction,
    WindowFocusAction,
    WindowMinimizeAction,
    WindowMaximizeAction,
    WindowRestoreAction,
    WindowCloseAction,
    WindowMoveAction,
    WindowResizeAction,
    is_positional_or_relational_window_target,
    is_raw_numeric_window_target,
    is_tab_reference_text,
    validate_app_close_target,
    validate_window_close_target,
)
from file_actions import (
    check_steps_fit_together,
    FILE_ACTION_TYPES, BaseFileAction, FileCopyAction, FileMoveAction, FileRenameAction, FolderCreateAction,
    file_dispatch,
)
from file_access import ApprovedFolders, FileAccessError
from observer import Observer
from verifier import Verifier
from trace_logger import TraceLogger
from window_resolver import IWindowResolver, WindowResolverError
from action_registry import ActionRegistry
from close_authorization import (
    _ACTIVE_ISSUANCE_PROOF,
    _register_engine_issuer,
    authorize_close_execution,
)
from permission import (
    DENIED_MESSAGE, NO_USER_MESSAGE, PROMPT_FAILED_MESSAGE,
    ApprovalDecision, ApprovedStep, ChainApproval, PermissionRequest, PlanApprover, PlanStep,
    default_plan_approver, describe_action, describe_ask_again_step, describe_bound_step,
    is_exact_open,
)

# (engine, ChainApproval, step number, identity of the window an earlier step opened) while a chain step runs.
_APPROVAL_SCOPE: ContextVar[Optional[Tuple[Any, ChainApproval, int, Optional[Dict[str, Any]]]]] = ContextVar(
    "arc_approval_scope", default=None
)

# (engine, the line the user typed) while the plan ARC's own parser made from that whole line runs.
_TYPED_LINE: ContextVar[Optional[Tuple[Any, str]]] = ContextVar("arc_typed_line", default=None)

# (ok, status, category, message), the shape every Phase 1 policy check returns.
_CheckResult = Tuple[bool, ExecutionStatus, FailureCategory, str]
_CHECK_PASSED: _CheckResult = (True, ExecutionStatus.SUCCESS, FailureCategory.UNKNOWN, "")


class ExecutionEngine:
    """Orchestrates plan execution, safety enforcement, state verification, and lifecycle tracing"""

    def __init__(
        self,
        observer: Optional[Observer] = None,
        verifier: Optional[Verifier] = None,
        trace_logger: Optional[TraceLogger] = None,
        window_resolver: Optional[IWindowResolver] = None,
        action_registry: Optional[ActionRegistry] = None,
        authorized_window_actions: Optional[Any] = None,
        allow_focus: Optional[bool] = None,
        allow_minimize: Optional[bool] = None,
        allow_maximize: Optional[bool] = None,
        allow_restore: Optional[bool] = None,
        allow_close: Optional[bool] = None,
        allow_move: Optional[bool] = None,
        allow_resize: Optional[bool] = None,
        allow_files: Optional[bool] = None,
        controller_mode: bool = False,
        allow_test_doubles: bool = False,
        plan_approver: Optional[PlanApprover] = None,
        approved_folders: Optional[ApprovedFolders] = None,
    ):
        if plan_approver is not None and not isinstance(plan_approver, PlanApprover):
            raise TypeError(f"plan_approver must be a PlanApprover, got {type(plan_approver).__name__}.")
        # M10: who is asked before Phase 2. None means nobody can be asked, so every plan is denied.
        self._plan_approver = plan_approver
        if approved_folders is not None and type(approved_folders) is not ApprovedFolders:
            raise TypeError(f"approved_folders must be ApprovedFolders, got {type(approved_folders).__name__}.")
        # M11: the only list a file action may carry. None means no file action can run.
        self._approved_folders = approved_folders
        self.window_resolver = window_resolver
        self.action_registry = action_registry or ActionRegistry()
        self._capability_specs, self._capability_aliases = self.action_registry.snapshot_capabilities()
        self.__issuer_secret = _register_engine_issuer(self)
        self.controller_mode: bool = bool(controller_mode)
        self._allow_test_doubles: bool = bool(allow_test_doubles)
        if observer is not None:
            self.observer = observer
            if window_resolver is not None and getattr(self.observer, "window_resolver", None) is None:
                self.observer.window_resolver = window_resolver
        else:
            self.observer = Observer(window_resolver=window_resolver)

        self.verifier = verifier or Verifier()
        self.trace_logger = trace_logger or TraceLogger()

        # Engine-level Authorization Barrier Configuration (Milestone M5D.21 - M5D.23)
        self._is_config_valid = True
        self._config_error: Optional[str] = None
        self._has_explicit_config: bool = False
        self._permissions: Dict[str, bool] = {
            "focus": False,
            "minimize": False,
            "maximize": False,
            "restore": False,
            "close": False,
            "move": False,
            "resize": False,
            "files": False,
        }
        self._init_authorization_policy(
            authorized_window_actions=authorized_window_actions,
            allow_focus=allow_focus,
            allow_minimize=allow_minimize,
            allow_maximize=allow_maximize,
            allow_restore=allow_restore,
            allow_close=allow_close,
            allow_move=allow_move,
            allow_resize=allow_resize,
            allow_files=allow_files,
        )

    def _init_authorization_policy(
        self,
        authorized_window_actions: Optional[Any] = None,
        allow_focus: Optional[bool] = None,
        allow_minimize: Optional[bool] = None,
        allow_maximize: Optional[bool] = None,
        allow_restore: Optional[bool] = None,
        allow_close: Optional[bool] = None,
        allow_move: Optional[bool] = None,
        allow_resize: Optional[bool] = None,
        allow_files: Optional[bool] = None,
    ) -> None:
        """
        Initialize and validate engine-level authorization permissions for Gate 5D window actions.
        Fail closed on any malformed or unexpected configuration.
        """
        kwarg_flags = {
            "focus": allow_focus,
            "minimize": allow_minimize,
            "maximize": allow_maximize,
            "restore": allow_restore,
            "close": allow_close,
            "move": allow_move,
            "resize": allow_resize,
            "files": allow_files,
        }

        # 1. Validate boolean type of any explicitly passed kwargs
        for k, v in kwarg_flags.items():
            if v is not None:
                if not isinstance(v, bool):
                    self._is_config_valid = False
                    self._config_error = f"Configuration 'allow_{k}' must be a bool, got {type(v).__name__} ({v!r})."
                    return

        # 2. Check authorized_window_actions argument if provided
        has_explicit_kwargs = any(v is not None for v in kwarg_flags.values())
        has_explicit_collection = (authorized_window_actions is not None)
        self._has_explicit_config = has_explicit_kwargs or has_explicit_collection

        if has_explicit_collection:
            # Strings are not allowed as collections (prevents character iteration bugs)
            if isinstance(authorized_window_actions, (str, bytes)):
                self._is_config_valid = False
                self._config_error = f"authorized_window_actions must be a set, list, or dict, not {type(authorized_window_actions).__name__}."
                return

            if isinstance(authorized_window_actions, dict):
                for k, v in authorized_window_actions.items():
                    if not isinstance(k, str):
                        self._is_config_valid = False
                        self._config_error = f"Dictionary key must be string action name, got {type(k).__name__}."
                        return
                    if not isinstance(v, bool):
                        self._is_config_valid = False
                        self._config_error = f"Dictionary value for '{k}' must be bool, got {type(v).__name__} ({v!r})."
                        return
                    perm = self.action_registry.get_permission_key_for_action(k)
                    if not perm:
                        perm = k.lower().replace("allow_", "").replace("window", "").strip()
                    if perm in self._permissions:
                        self._permissions[perm] = v
                    else:
                        self._is_config_valid = False
                        self._config_error = f"Unknown window action capability '{k}' in authorization dictionary."
                        return
            elif isinstance(authorized_window_actions, (set, list, tuple)):
                for item in authorized_window_actions:
                    if not isinstance(item, str):
                        self._is_config_valid = False
                        self._config_error = f"Collection item must be string action name, got {type(item).__name__} ({item!r})."
                        return
                    perm = self.action_registry.get_permission_key_for_action(item)
                    if not perm:
                        perm = item.lower().replace("allow_", "").replace("window", "").strip()
                    if perm in self._permissions:
                        self._permissions[perm] = True
                    else:
                        self._is_config_valid = False
                        self._config_error = f"Unknown window action capability '{item}' in authorization collection."
                        return
            else:
                self._is_config_valid = False
                self._config_error = f"Invalid authorization configuration type: {type(authorized_window_actions).__name__}."
                return

        # 3. Apply individual kwargs (overriding collection if both provided)
        if has_explicit_kwargs:
            for k, v in kwarg_flags.items():
                if v is not None:
                    self._permissions[k] = v

        # 4. If neither explicit collection nor explicit kwargs were provided:
        if not self._has_explicit_config:
            # Baseline: all permissions default to False (fail closed)
            for k in self._permissions:
                self._permissions[k] = False

    def _lookup_capability_spec(self, action_name: str) -> Optional[ActionSpec]:
        """Resolve an ActionSpec exclusively from the immutable initialization snapshot."""
        if not isinstance(action_name, str) or not action_name:
            return None
        spec = self._capability_specs.get(action_name)
        if spec is not None:
            return spec
        canonical = self._capability_aliases.get(action_name)
        if canonical:
            return self._capability_specs.get(canonical)
        return None

    def is_action_authorized(self, action: Any) -> Tuple[bool, str]:
        """
        Evaluate engine-level authorization barrier for an action using the
        immutable initialization-time ActionSpec capability snapshot.
        Unknown, unmapped, tampered, or invalidly configured capabilities fail closed.
        Returns: (is_authorized, reason_message)
        """
        if action is None:
            return False, "Null or malformed action object."
        try:
            raw_name = getattr(action, "name", None)
        except (AttributeError, TypeError, RuntimeError, ValueError) as exc:
            return False, f"Malformed action name property ({type(exc).__name__}: {exc})."

        if not isinstance(raw_name, str):
            return False, "Null or malformed action object."

        action_name = raw_name
        if not action_name.strip():
            return False, "Action name cannot be empty."

        spec = self._lookup_capability_spec(action_name)
        if spec is None:
            return False, f"Action '{action_name}' cannot be mapped to an authoritative capability."

        meta_ok, meta_err = self.action_registry.validate_spec_metadata(spec)
        if not meta_ok:
            return False, f"Invalid capability metadata for '{action_name}': {meta_err}"

        # Reject close action instances attempting to masquerade under a non-close capability name
        if isinstance(action, (AppCloseAction, WindowCloseAction)) and spec.required_permission != "close":
            return False, f"Close action instance '{type(action).__name__}' cannot execute under non-close capability '{action_name}'."

        # Reject runtime action objects claiming destructive behavior beyond a non-destructive spec
        try:
            action_risk = getattr(action, "risk_level", None)
            raw_destructive = getattr(action, "is_destructive", False)
        except (AttributeError, TypeError, RuntimeError, ValueError) as exc:
            return False, f"Malformed action metadata property ({type(exc).__name__}: {exc})."
        action_destructive = isinstance(raw_destructive, bool) and raw_destructive
        if (action_risk == RiskLevel.HIGH or action_destructive) and not (
            spec.is_destructive or spec.risk_level == RiskLevel.HIGH
        ):
            return False, f"Action '{action_name}' declares destructive attributes inconsistent with ActionSpec."

        return self._authorize_spec(action_name, spec)

    def _authorize_spec(self, action_name: str, spec: ActionSpec) -> Tuple[bool, str]:
        """Policy decision for a capability spec (shared by is_action_authorized and is_capability_authorized)."""
        is_protected = bool(
            spec.is_protected
            or spec.is_destructive
            or spec.risk_level == RiskLevel.HIGH
            or spec.required_permission is not None
        )
        if not is_protected:
            return True, f"Action '{action_name}' is not a window or close mutation."

        # Check configuration validity (fail closed on malformed config)
        if not self._is_config_valid:
            return False, f"Authorization barrier configuration is malformed: {self._config_error}"

        # Resolve permission key from authoritative ActionSpec snapshot metadata
        perm_key = spec.required_permission
        if not perm_key:
            return False, f"Action '{action_name}' cannot be mapped to an authoritative capability."

        # Case 1: Explicit engine authorization policy configured
        if self._has_explicit_config:
            if not self._permissions.get(perm_key, False):
                return False, f"Action '{action_name}' (capability '{perm_key}') is not authorized by the engine policy."
            return True, f"Action '{action_name}' authorized."

        # Case 2: Default Fail-Closed Policy (All window and close actions denied by default)
        return False, f"Action '{action_name}' (capability '{perm_key}') is not authorized by the engine policy."

    def is_capability_authorized(self, action_name: Any) -> Tuple[bool, str]:
        """
        M8.1: policy decision for a capability by registered name, before any action object exists (used to
        prevalidate chain steps whose plan is deferred, e.g. "close it"). Same snapshot, metadata validation
        and policy as is_action_authorized; unknown names fail closed. A True answer is necessary, not
        sufficient: the action built later is still checked by is_action_authorized in execute_plan.
        """
        if not isinstance(action_name, str) or not action_name.strip():
            return False, "Capability name must be a non-empty string."
        spec = self._lookup_capability_spec(action_name)
        if spec is None:
            return False, f"Action '{action_name}' cannot be mapped to an authoritative capability."
        meta_ok, meta_err = self.action_registry.validate_spec_metadata(spec)
        if not meta_ok:
            return False, f"Invalid capability metadata for '{action_name}': {meta_err}"
        return self._authorize_spec(action_name, spec)

    def prevalidate_plan_authorization(self, plan: Any) -> Tuple[bool, ExecutionStatus, FailureCategory, str]:
        """
        M8.1: the policy part of Phase 1 (close freeze + engine authorization) for a plan, with no side
        effects, so a caller can reject a whole multi-step chain before its first step runs. execute_plan
        still runs the full Phase 1 and Phase 2 checks on every plan it receives.
        """
        try:
            actions = list(getattr(plan, "actions", None) or [])
        except Exception as exc:
            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                f"Malformed plan actions ({type(exc).__name__})."
            )
        return self._check_freeze_and_authorization(actions)

    def _check_freeze_and_authorization(self, actions: List[Any]) -> Tuple[bool, ExecutionStatus, FailureCategory, str]:
        freeze_active = (os.environ.get("ANTIGRAVITY_AGENT") is not None) or bool(self.controller_mode)
        if freeze_active:
            for act in actions:
                if self._is_close_operation(act):
                    return False, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED, "Close actions are disabled in development mode."
        for act in actions:
            auth_ok, auth_msg = self.is_action_authorized(act)
            if not auth_ok:
                return False, ExecutionStatus.FAILED, FailureCategory.EXECUTION_FAILED, auth_msg
        return True, ExecutionStatus.SUCCESS, FailureCategory.UNKNOWN, ""

    _ENGINE_OPEN_GOALS = frozenset({
        "OPEN_TARGET", "OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER", "CREATE_NEW_FILE"
    })
    _ENGINE_CLOSE_GOALS = frozenset({
        "CLOSE", "CLOSE_APP", "CLOSE_WINDOW", "WINDOW_CLOSE"
    })
    _ENGINE_FILE_GOALS = {
        "CREATE_FOLDER": FolderCreateAction,
        "MOVE_FILE": FileMoveAction,
        "COPY_FILE": FileCopyAction,
        "RENAME_FILE": FileRenameAction,
    }
    _ENGINE_WINDOW_GOALS = frozenset({
        "FOCUS_WINDOW", "SWITCH_TO_WINDOW", "ACTIVATE_WINDOW",
        "MINIMIZE_WINDOW", "MINIMIZE", "MAXIMIZE_WINDOW", "MAXIMIZE",
        "RESTORE_WINDOW", "RESTORE", "CLOSE_WINDOW", "WINDOW_CLOSE",
        "MOVE_WINDOW", "WINDOW_MOVE", "RESIZE_WINDOW", "WINDOW_RESIZE",
        "FOCUS_AND_MOVE", "MOVE_AND_FOCUS",
    })
    _ENGINE_NON_ACTION_GOALS = frozenset({
        "UNKNOWN", "NEGATED", "CLOSE_TAB", "SAVE_FILE", "NEW_TAB",
        "COPY", "PASTE", "UNDO", "REDO", "ACTIVATE", "EXIT",
    })
    _SINGLE_ACTION_CLASS_BY_GOAL = {
        "OPEN_APP": (AppLaunchAction,),
        "OPEN_FILE": (FileOpenAction,),
        "OPEN_WEBSITE": (WebOpenAction,),
        "OPEN_IN_BROWSER": (WebOpenAction,),
        "WEB_SEARCH": (WebSearchAction,),
        "CREATE_NEW_FILE": (CreateFilePrepareAction,),
        "OPEN_TARGET": (AppLaunchAction, FileOpenAction, WebOpenAction),
        "CLOSE_APP": (AppCloseAction,),
        "CLOSE_WINDOW": (WindowCloseAction,),
        "WINDOW_CLOSE": (WindowCloseAction,),
        "FOCUS_WINDOW": (WindowFocusAction,),
        "SWITCH_TO_WINDOW": (WindowFocusAction,),
        "ACTIVATE_WINDOW": (WindowFocusAction,),
        "MINIMIZE_WINDOW": (WindowMinimizeAction,),
        "MAXIMIZE_WINDOW": (WindowMaximizeAction,),
        "RESTORE_WINDOW": (WindowRestoreAction,),
        "MOVE_WINDOW": (WindowMoveAction,),
        "WINDOW_MOVE": (WindowMoveAction,),
        "RESIZE_WINDOW": (WindowResizeAction,),
        "WINDOW_RESIZE": (WindowResizeAction,),
    }

    BUILTIN_ACTION_TYPES = frozenset({
        AppLaunchAction,
        FileOpenAction,
        WebOpenAction,
        WebSearchAction,
        CreateFilePrepareAction,
        AppCloseAction,
        WindowFocusAction,
        WindowMinimizeAction,
        WindowMaximizeAction,
        WindowRestoreAction,
        WindowCloseAction,
        WindowMoveAction,
        WindowResizeAction,
        *FILE_ACTION_TYPES,
    })
    _SAFE_LEGACY_MOCK_CAPABILITIES = frozenset({
        "AppLaunch",
        "FileOpen",
        "WebOpen",
        "CreateFilePrepare",
    })

    @staticmethod
    def _safe_read_attr(obj: Any, attr: str, default: Any = None) -> Tuple[bool, Any, Optional[str]]:
        """Safely read an attribute or property, trapping TypeError/AttributeError/RuntimeError/ValueError."""
        try:
            return True, getattr(obj, attr), None
        except AttributeError:
            return True, default, None
        except (TypeError, RuntimeError, ValueError) as exc:
            return False, None, f"Property access '{attr}' failed ({type(exc).__name__}: {exc})."

    @staticmethod
    def _is_engine_tab_target(target: Any) -> bool:
        """ExecutionEngine-local independent tab-reference detector (defense-in-depth)."""
        if not isinstance(target, str):
            return False
        s = re.sub(r"\s+", " ", target.strip()).rstrip(".,;!? \t").lower().replace("\u2019", "'")
        if not s or " - " in s or not re.search(r"\btabs?\b", s):
            return False
        if is_tab_reference_text(s):
            return True
        owners = (
            r"(?:google\s+chrome|chrome|microsoft\s+edge|ms\s+edge|edge|mozilla\s+firefox|firefox|"
            r"brave\s+browser|brave|opera|safari|vivaldi|arc\s+browser|arc|comet\s+browser|browser|"
            r"(?:(?:this|that|the|my|active|current|focused|foreground|same)\s+)?windows?)"
        )
        prev = None
        while s != prev:
            prev = s
            s = re.sub(r"(?:,\s*|\s+)(?:right\s+now|now|please|immediately|quickly|already|pls|plz)$", "", s).strip(" ,.;!?\t")
            s = re.sub(r"\s+(?:that|which)\s+(?:is|are|was|were)(?:\s+\w+){0,2}\s+(?:open|active|focused|selected|current|pinned|duplicated)\b", "", s).strip(" ,.;!?\t")
            s = re.sub(rf"^(?:in|on|of|from|inside|for|within)\s+(?:the\s+|my\s+)?{owners},?\s+(.+)$", r"\1", s).strip()
        owner_words = frozenset({
            "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
            "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
            "window", "windows", "tab", "tabs", "one",
        })
        vocab = frozenset({
            "tab", "tabs", "the", "a", "an", "this", "that", "my", "our", "your",
            "all", "every", "each", "any", "another", "other", "both", "these",
            "those", "one", "ones", "it", "me", "here", "there", "currently",
            "presently", "still",
            "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
            "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
            "window", "windows",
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
        s = re.sub(r"\b([a-z0-9]+)(?:'s|s')\b", lambda m: m.group(1) if m.group(1) in owner_words else m.group(0), s)
        s = re.sub(r"[,.;!?-]", " ", s)
        tokens = [t for t in s.split() if t]
        if not tokens or ("tab" not in tokens and "tabs" not in tokens):
            return False
        return all(t in vocab or bool(re.match(r"^(?:#?\d+|\d+(?:st|nd|rd|th))$", t)) for t in tokens)

    @classmethod
    def _validate_intent_action_compatibility(cls, intent: Intent, actions: Collection[Action]) -> Tuple[bool, str]:
        """Verify semantic compatibility between plan.intent and every action in plan.actions."""
        goal_upper = intent.goal.strip().upper()
        actions_list = list(actions)
        if goal_upper in cls._ENGINE_NON_ACTION_GOALS:
            return False, f"Intent goal '{goal_upper}' cannot contain executable actions."

        if (
            goal_upper == "CHAIN"
            or goal_upper.startswith("CHAIN_")
            or "_AND_" in goal_upper
            or "_THEN_" in goal_upper
        ):
            return True, ""

        compact_win_goals = {
            "WINDOWFOCUS": (WindowFocusAction,),
            "WINDOWMINIMIZE": (WindowMinimizeAction,),
            "WINDOWMAXIMIZE": (WindowMaximizeAction,),
            "WINDOWRESTORE": (WindowRestoreAction,),
            "WINDOWCLOSE": (WindowCloseAction,),
            "WINDOWMOVE": (WindowMoveAction,),
            "WINDOWRESIZE": (WindowResizeAction,),
        }

        is_descriptive_win_goal = goal_upper.startswith((
            "RESTORE ", "MAXIMIZE ", "MINIMIZE ", "FOCUS ", "MOVE ", "RESIZE "
        ))

        if goal_upper in cls._ENGINE_OPEN_GOALS:
            open_names = {"AppLaunch", "FileOpen", "WebOpen", "CreateFilePrepare"}
            for act in actions_list:
                if isinstance(act, Action):
                    if not isinstance(act, (AppLaunchAction, FileOpenAction, WebOpenAction, CreateFilePrepareAction)):
                        return False, f"Incompatible action '{type(act).__name__}' for open intent goal '{goal_upper}'."
                elif getattr(act, "name", None) not in open_names:
                    return False, f"Incompatible action '{getattr(act, 'name', type(act).__name__)}' for open intent goal '{goal_upper}'."
        elif goal_upper == "CLOSE":
            for act in actions_list:
                if not isinstance(act, (AppCloseAction, WindowCloseAction)):
                    return False, f"Incompatible action '{type(act).__name__}' for close intent goal '{goal_upper}'."
        elif goal_upper == "CLOSE_APP":
            for act in actions_list:
                if not isinstance(act, AppCloseAction):
                    return False, f"Incompatible action '{type(act).__name__}' for app-close intent goal '{goal_upper}'."
        elif goal_upper in {"CLOSE_WINDOW", "WINDOW_CLOSE", "WINDOWCLOSE"}:
            for act in actions_list:
                if not isinstance(act, BaseWindowAction):
                    return False, f"Incompatible action '{type(act).__name__}' for window-close intent goal '{goal_upper}'."
        elif goal_upper in cls._ENGINE_FILE_GOALS:
            for act in actions_list:
                if type(act) is not cls._ENGINE_FILE_GOALS[goal_upper]:
                    return False, f"Incompatible action '{type(act).__name__}' for file intent goal '{goal_upper}'."
        elif goal_upper == "WEB_SEARCH":
            for act in actions_list:
                if type(act) is not WebSearchAction:
                    return False, f"Incompatible action '{type(act).__name__}' for search intent goal '{goal_upper}'."
        elif goal_upper in cls._ENGINE_WINDOW_GOALS or goal_upper in compact_win_goals or is_descriptive_win_goal:
            for act in actions_list:
                if not isinstance(act, BaseWindowAction):
                    return False, f"Incompatible action '{type(act).__name__}' for window intent goal '{goal_upper}'."
        else:
            # Custom/test goals must never smuggle launch/open/close/window actions without a matching intent
            restricted = (
                AppLaunchAction, FileOpenAction, BaseWebAction, CreateFilePrepareAction,
                AppCloseAction, BaseWindowAction, BaseFileAction,
            )
            for act in actions_list:
                if isinstance(act, restricted):
                    return False, f"Incompatible action '{type(act).__name__}' for intent goal '{goal_upper}'."

        if len(actions_list) == 1 and isinstance(actions_list[0], Action):
            if goal_upper in cls._SINGLE_ACTION_CLASS_BY_GOAL:
                expected_cls = cls._SINGLE_ACTION_CLASS_BY_GOAL[goal_upper]
                if not isinstance(actions_list[0], expected_cls):
                    return False, f"Action '{type(actions_list[0]).__name__}' is incompatible with single-step intent goal '{goal_upper}'."
            elif goal_upper in compact_win_goals:
                if not isinstance(actions_list[0], compact_win_goals[goal_upper]):
                    return False, f"Action '{type(actions_list[0]).__name__}' is incompatible with single-step intent goal '{goal_upper}'."

        return True, ""

    _CANONICAL_MOCK_MRO = frozenset({
        Mock.__mro__,
        MagicMock.__mro__,
    })

    @staticmethod
    def _contains_mock_value(value: Any, _depth: int = 0) -> bool:
        if _depth > 16:
            return True
        if isinstance(value, _MockBase):
            return True
        if isinstance(value, Mapping):
            return any(
                ExecutionEngine._contains_mock_value(k, _depth + 1)
                or ExecutionEngine._contains_mock_value(v, _depth + 1)
                for k, v in value.items()
            )
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(ExecutionEngine._contains_mock_value(x, _depth + 1) for x in value)
        return False

    def _is_duck_typed_test_action(self, action: Any) -> bool:
        """
        Permit ONLY exact unittest.mock Mock/MagicMock instances when callers
        explicitly opt in via `ExecutionEngine(allow_test_doubles=True)` AND ONLY
        for non-destructive launch/open specs; rejects all Mock subclasses (even
        when Mock.__module__ == 'unittest.mock'), non-Mock test doubles, and
        close/window capabilities.
        """
        if not self._allow_test_doubles:
            return False
        act_cls = type(action)
        is_exact_mock = (
            (act_cls in (Mock, MagicMock) and act_cls.__mro__ in self._CANONICAL_MOCK_MRO)
            or (
                act_cls.__module__ == "unittest.mock"
                and act_cls.__name__ in ("Mock", "MagicMock")
                and act_cls.__bases__ in ((Mock,), (MagicMock,))
                and act_cls.__mro__[1:] in self._CANONICAL_MOCK_MRO
            )
        )
        if not is_exact_mock:
            return False
        if not isinstance(action, _MockBase):
            return False
        ok_name, act_name, _ = self._safe_read_attr(action, "name", None)
        if not ok_name or not isinstance(act_name, str) or not act_name.strip():
            return False
        spec = self._lookup_capability_spec(act_name)
        if spec is None or spec.name not in self._SAFE_LEGACY_MOCK_CAPABILITIES:
            return False
        if spec.is_destructive or spec.is_protected or spec.required_permission is not None:
            return False
        ok_risk, risk, _ = self._safe_read_attr(action, "risk_level", None)
        ok_dest, raw_dest, _ = self._safe_read_attr(action, "is_destructive", False)
        if not ok_risk or not ok_dest:
            return False
        if risk == RiskLevel.HIGH or (isinstance(raw_dest, bool) and raw_dest):
            return False
        ok_params, params, _ = self._safe_read_attr(action, "parameters", None)
        if not ok_params or self._contains_mock_value(params):
            return False
        return (
            callable(getattr(action, "validate", None))
            and callable(getattr(action, "execute", None))
            and callable(getattr(action, "get_expected_state", None))
        )

    def _validate_action_trust(self, action: Any) -> Tuple[bool, str]:
        """
        Enforce closed built-in Action allowlist and strict ActionSpec type matching
        BEFORE invoking action.validate() or action.execute().

        Note: In-process Python callers with arbitrary interpreter memory access are
        outside the in-process boundary (per close_authorization threat model), so
        untrusted custom Action subclasses and Mock close/window impostors are rejected
        by exact class identity before validation callbacks execute.
        """
        if self._is_duck_typed_test_action(action):
            return True, "Trusted non-destructive Mock test double accepted."

        if isinstance(action, Mock):
            ok_name, act_name, name_err = self._safe_read_attr(action, "name", "")
            if not ok_name:
                return False, name_err or "Malformed Mock action."
            return False, (
                f"Mock/duck-typed test double '{act_name}' (type {type(action).__name__}) is not permitted "
                "for close, window, custom, or subclassed execution."
            )

        if not isinstance(action, Action):
            return False, f"Untrusted action object: expected concrete built-in Action, got {type(action).__name__}."

        ok_name, act_name, name_err = self._safe_read_attr(action, "name", None)
        if not ok_name or not isinstance(act_name, str) or not act_name.strip():
            return False, name_err or "Malformed action object: missing valid action name."

        spec = self._lookup_capability_spec(act_name)
        if spec is None:
            return False, f"Untrusted or unmapped action '{act_name}' rejected before validation."

        # Enforce exact built-in type for built-in capabilities (rejects subclasses overriding validate()/execute())
        if spec.action_class in self.BUILTIN_ACTION_TYPES:
            if type(action) is not spec.action_class:
                return False, (
                    f"Custom subclass '{type(action).__name__}' is not permitted for built-in capability '{spec.name}'."
                )
            return True, "Built-in allowlisted action verified."

        # Custom capabilities explicitly registered via injected ActionRegistry:
        # must match the exact registered action_class and never be protected/destructive.
        if (
            type(action) is not spec.action_class
            or spec.is_destructive
            or spec.is_protected
            or spec.required_permission is not None
            or spec.risk_level != RiskLevel.LOW
        ):
            return False, (
                f"Untrusted custom action '{type(action).__name__}' rejected by closed allowlist policy."
            )
        return True, "Explicitly registered safe custom action verified."

    def _validate_action_boundary(self, action: Action) -> Tuple[bool, str]:
        """Independent ExecutionEngine validation of action structure, schemas, targets, and identity bindings."""
        is_allowed_double = self._is_duck_typed_test_action(action)
        if not is_allowed_double and not isinstance(action, Action):
            return False, f"Malformed action object: expected Action, got {type(action).__name__}."
        ok_name, act_name, name_err = self._safe_read_attr(action, "name", None)
        if not ok_name or not isinstance(act_name, str) or not act_name.strip():
            return False, name_err or "Malformed action object: missing valid action name."
        ok_p, params, params_err = self._safe_read_attr(action, "parameters", None)
        if not ok_p:
            return False, params_err or f"Malformed parameters property for action '{act_name}'."
        if not isinstance(params, dict):
            return False, f"Invalid parameters for action '{act_name}': expected dict."

        spec = self._lookup_capability_spec(act_name)
        if spec is not None and isinstance(spec.param_schema, Mapping):
            for req_key, req_type in spec.param_schema.items():
                if req_key not in params or params[req_key] is None:
                    return False, f"Missing required schema parameter '{req_key}' for action '{act_name}'."
                val = params[req_key]
                if req_type is str:
                    if not isinstance(val, str) or not val.strip():
                        return False, f"Invalid string parameter '{req_key}' for action '{act_name}'."
                elif req_type is int:
                    if isinstance(val, bool) or not isinstance(val, int):
                        return False, f"Invalid integer parameter '{req_key}' for action '{act_name}'."

        if is_allowed_double:
            return True, "Trusted non-destructive Mock test double schema validated."

        if isinstance(action, AppCloseAction):
            app_name = params.get("app_name")
            if hasattr(action, "_constructed_app_name") and app_name != action._constructed_app_name:
                return False, "Application close target was modified after construction."
            if self._is_engine_tab_target(app_name):
                return False, f"Unsupported tab close target '{app_name}'. ARC cannot address or close individual browser tabs."
            ok_app_tgt, app_tgt_msg = validate_app_close_target(app_name, closer=getattr(action, "app_closer", None))
            if not ok_app_tgt:
                return False, app_tgt_msg

        if isinstance(action, BaseWindowAction):
            target = params.get("target")
            if not isinstance(target, str) or not target.strip():
                return False, f"Missing required target for window action '{act_name}'."
            if hasattr(action, "_constructed_target") and target != action._constructed_target:
                return False, f"Window target for '{act_name}' was modified after construction."
            c_mode = getattr(action, "_constructed_match_mode", "process")
            cur_mode = getattr(action, "_match_mode", "process")
            if c_mode not in ("process", "title") or cur_mode != c_mode:
                return False, f"Window match_mode for '{act_name}' was modified or invalid."
            if self._is_engine_tab_target(target):
                return False, f"Unsupported tab target '{target}' for window action '{act_name}'."

            ok_fg_prop, fg_id, fg_prop_err = self._safe_read_attr(action, "foreground_identity", None)
            if not ok_fg_prop:
                return False, fg_prop_err or "Malformed foreground_identity property."
            init_fg_id = getattr(action, "_initial_foreground_identity", fg_id)
            if fg_id is not init_fg_id:
                return False, f"Foreground identity binding for '{act_name}' was replaced after construction."
            if fg_id is not None:
                ok_fg, fg_msg = validate_foreground_identity_object(fg_id)
                if not ok_fg:
                    return False, f"Invalid foreground identity binding: {fg_msg}"
                if is_raw_numeric_window_target(target):
                    t_norm = re.sub(r"\s+", " ", target.strip())
                    if not t_norm.isdigit() or int(t_norm) != fg_id.hwnd:
                        return False, f"Target '{t_norm}' does not match bound foreground HWND {fg_id.hwnd}."
            else:
                if is_positional_or_relational_window_target(target):
                    return False, (
                        f"Invalid window target '{target}' for '{act_name}': positional or relational words are never valid window targets."
                    )
                if is_raw_numeric_window_target(target) and isinstance(action, WindowCloseAction):
                    return False, (
                        f"Invalid window close target '{target}': raw numeric HWNDs/PIDs require a validated resolved window binding."
                    )

            if isinstance(action, WindowCloseAction):
                ok_win_tgt, win_tgt_msg = validate_window_close_target(target, fg_id)
                if not ok_win_tgt:
                    return False, win_tgt_msg
            elif isinstance(action, WindowMoveAction):
                x, y = params.get("x"), params.get("y")
                if x is None or isinstance(x, bool) or not isinstance(x, int):
                    return False, "Missing or invalid integer coordinate 'x' for WindowMove."
                if y is None or isinstance(y, bool) or not isinstance(y, int):
                    return False, "Missing or invalid integer coordinate 'y' for WindowMove."
                if abs(x) > 100_000 or abs(y) > 100_000:
                    return False, "WindowMove coordinates exceed virtual desktop bounds."
                if hasattr(action, "_constructed_x") and (x != action._constructed_x or y != action._constructed_y):
                    return False, "WindowMove coordinates were modified after construction."
            elif isinstance(action, WindowResizeAction):
                w, h = params.get("width"), params.get("height")
                if w is None or isinstance(w, bool) or not isinstance(w, int) or w <= 0 or w > 50_000:
                    return False, "Missing or invalid positive integer dimension 'width' for WindowResize."
                if h is None or isinstance(h, bool) or not isinstance(h, int) or h <= 0 or h > 50_000:
                    return False, "Missing or invalid positive integer dimension 'height' for WindowResize."
                if hasattr(action, "_constructed_width") and (w != action._constructed_width or h != action._constructed_height):
                    return False, "WindowResize dimensions were modified after construction."

        if isinstance(action, BaseFileAction):
            if self._approved_folders is None or action.approved_folders is not self._approved_folders:
                return False, f"'{act_name}' does not use this engine's list of approved folders."
            if not action.parameters_unchanged():
                return False, f"{act_name} parameters were modified after construction."
        if isinstance(action, AppLaunchAction):
            app_name = params.get("app_name")
            if not isinstance(app_name, str) or not app_name.strip():
                return False, "Missing required 'app_name' for AppLaunch."
            if hasattr(action, "_constructed_app_name") and app_name != action._constructed_app_name:
                return False, "Application launch target was modified after construction."
            c_path = getattr(action, "_constructed_resolved_path", None)
            if c_path is not None and action.resolved_path != c_path:
                return False, "Application resolved path was modified after validation."
            if action.executor is not None and not callable(getattr(action.executor, "execute_app", None)):
                return False, "Invalid Executor dependency on AppLaunchAction."
            if not callable(getattr(action.app_resolver, "resolve", None)):
                return False, "Invalid AppResolver dependency on AppLaunchAction."
        elif isinstance(action, FileOpenAction):
            path_ref = params.get("path_ref")
            if not isinstance(path_ref, str) or not path_ref.strip():
                return False, "Missing required 'path_ref' for FileOpen."
            if hasattr(action, "_constructed_path_ref") and path_ref != action._constructed_path_ref:
                return False, "File open path reference was modified after construction."
            c_path = getattr(action, "_constructed_resolved_path", None)
            if c_path is not None and action.resolved_path != c_path:
                return False, "File resolved path was modified after validation."
            if action.executor is not None and not callable(getattr(action.executor, "execute_file", None)):
                return False, "Invalid Executor dependency on FileOpenAction."
            if not callable(getattr(action.file_resolver, "resolve", None)):
                return False, "Invalid FileResolver dependency on FileOpenAction."
        elif isinstance(action, BaseWebAction):
            text_param = "query" if isinstance(action, WebSearchAction) else "website_ref"
            text = params.get(text_param)
            if not isinstance(text, str) or not text.strip():
                return False, f"Missing required '{text_param}' for {act_name}."
            if not action.parameters_unchanged():
                return False, action.CHANGED_MESSAGE
            c_url = getattr(action, "_constructed_url", None)
            c_bp = getattr(action, "_constructed_browser_path", None)
            if c_url is not None and action.url != c_url:
                return False, "Resolved URL was modified after validation."
            if c_bp is not None and action.browser_path != c_bp:
                return False, "Resolved browser path was modified after validation."
            if action.executor is not None and not callable(getattr(action.executor, "execute_website", None)):
                return False, f"Invalid Executor dependency on {act_name}."
            if not callable(getattr(action.web_resolver, "resolve", None)):
                return False, f"Invalid WebResolver dependency on {act_name}."
        elif isinstance(action, CreateFilePrepareAction):
            tgt_app = params.get("target_app")
            if not isinstance(tgt_app, str) or not tgt_app.strip():
                return False, "Missing required 'target_app' for CreateFilePrepare."
            if hasattr(action, "_constructed_target_app") and tgt_app != action._constructed_target_app:
                return False, "CreateFilePrepare target application was modified after construction."
            c_path = getattr(action, "_constructed_resolved_path", None)
            if c_path is not None and action.resolved_path != c_path:
                return False, "CreateFilePrepare resolved path was modified after validation."
            if action.executor is not None and not callable(getattr(action.executor, "execute_app", None)):
                return False, "Invalid Executor dependency on CreateFilePrepareAction."
            if not callable(getattr(action.app_resolver, "resolve", None)):
                return False, "Invalid AppResolver dependency on CreateFilePrepareAction."
        elif isinstance(action, AppCloseAction):
            if action.app_closer is not None and not callable(getattr(action.app_closer, "close_app", None)):
                return False, "Invalid AppCloser dependency on AppCloseAction."

        return True, "Boundary validation passed."

    def _is_close_operation(self, action: Any) -> bool:
        """Return True if action represents a close or destructive operation."""
        ok_name, raw_name, _ = self._safe_read_attr(action, "name", "")
        action_name = raw_name if ok_name and isinstance(raw_name, str) else ""
        spec = self._lookup_capability_spec(action_name)
        perm_key = spec.required_permission if spec is not None else self.action_registry.get_permission_key_for_action(action_name)
        ok_risk, action_risk, _ = self._safe_read_attr(action, "risk_level", None)
        return (
            perm_key == "close"
            or isinstance(action, (AppCloseAction, WindowCloseAction))
            or self.action_registry.is_close_action(action_name)
            or self.action_registry.is_destructive_action(action_name)
            or (spec is not None and (spec.is_destructive or spec.risk_level == RiskLevel.HIGH))
            or (ok_risk and action_risk == RiskLevel.HIGH)
        )

    _PRE_PHASE1D_IMMUTABLE_ATTRS = frozenset({
        "foreground_identity",
        "_initial_foreground_identity",
        "_constructed_app_name",
        "_constructed_target_app",
        "_constructed_target",
        "_constructed_path_ref",
        "_constructed_website_ref",
        "_constructed_browser_name",
        "_constructed_x",
        "_constructed_y",
        "_constructed_width",
        "_constructed_height",
        "_constructed_params",
    })
    _PERMITTED_VALIDATION_FIELDS = frozenset({
        "resolved_path",
        "_constructed_resolved_path",
        "_constructed_exec_identity",
        "url",
        "_constructed_url",
        "browser_path",
        "_constructed_browser_path",
        "resolved_hwnd",
        "validated_pid",
        "validated_title",
        "validated_process_name",
        "source_path",
        "destination_path",
        "_source_identity",
        "_parent_identity",
        "_validation_seal",
    })

    def _check_plan_snapshot_and_invariants(
        self,
        plan: Plan,
        intent_snapshot: Intent,
        semantic_intent_snapshot: SemanticIntentSnapshot,
        actions_snapshot: Tuple[Any, ...],
        pre_action_snapshots: Tuple[SemanticActionSnapshot, ...],
        locked_action_snapshots: Optional[Sequence[Optional[SemanticActionSnapshot]]] = None,
        validating_index: Optional[int] = None,
    ) -> Tuple[bool, ExecutionStatus, FailureCategory, str]:
        """Verify immutable semantic plan/action snapshots, dependencies, freeze, authorization, compatibility, trust, and boundary invariants."""
        ok_i, cur_intent, i_err = self._safe_read_attr(plan, "intent", None)
        if not ok_i or cur_intent is not intent_snapshot:
            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                i_err or "Plan intent object was replaced or mutated during execution lifecycle."
            )
        try:
            cur_intent_snap = SemanticIntentSnapshot.from_intent(cur_intent)
        except Exception as exc:
            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                f"Plan intent snapshot inspection failed ({type(exc).__name__}: {exc})."
            )
        if cur_intent_snap != semantic_intent_snapshot:
            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                "Plan intent semantic fields (goal, entities, constraints, context, or bindings) were modified during execution lifecycle."
            )

        ok_a, cur_actions, a_err = self._safe_read_attr(plan, "actions", None)
        if not ok_a or not isinstance(cur_actions, (list, tuple)) or tuple(cur_actions) != actions_snapshot:
            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                a_err or "Plan actions collection was replaced, reordered, or mutated during execution lifecycle."
            )

        for idx, act in enumerate(actions_snapshot):
            try:
                cur_act_snap = SemanticActionSnapshot.from_action(act)
            except Exception as exc:
                return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                    f"Action snapshot inspection failed ({type(exc).__name__}: {exc})."
                )
            locked_snap = locked_action_snapshots[idx] if locked_action_snapshots is not None else None
            if locked_snap is not None:
                if cur_act_snap != locked_snap:
                    return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                        f"Locked semantic snapshot or dependency mismatch for action '{cur_act_snap.action_name}'."
                    )
            else:
                pre_snap = pre_action_snapshots[idx]
                if (
                    cur_act_snap.action_id != pre_snap.action_id
                    or cur_act_snap.action_type != pre_snap.action_type
                    or cur_act_snap.action_name != pre_snap.action_name
                    or cur_act_snap.risk_level != pre_snap.risk_level
                    or cur_act_snap.parameters != pre_snap.parameters
                    or cur_act_snap.dependency_bindings != pre_snap.dependency_bindings
                ):
                    return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                        f"Action identity, parameters, risk level, or dependencies modified during validation for '{pre_snap.action_name}'."
                    )
                pre_map = dict(pre_snap.semantic_fields)
                cur_map = dict(cur_act_snap.semantic_fields)
                none_frozen = ("NoneType", None)
                if validating_index is None or idx != validating_index:
                    # Actions not currently being validated must remain completely unchanged
                    if cur_map != pre_map:
                        return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                            f"Cross-step state mutation detected on action '{pre_snap.action_name}' during validation."
                        )
                else:
                    for key in self._PRE_PHASE1D_IMMUTABLE_ATTRS:
                        if key in pre_map and cur_map.get(key) != pre_map.get(key):
                            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                                f"Protected semantic attribute '{key}' was modified during validation."
                            )
                    for key in cur_map:
                        if cur_map.get(key) != pre_map.get(key) and key not in self._PERMITTED_VALIDATION_FIELDS:
                            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                                f"Disallowed attribute '{key}' mutated during validation."
                            )
                    for key, pre_val in pre_map.items():
                        if pre_val != none_frozen and cur_map.get(key) != pre_val:
                            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
                                f"Pre-bound semantic attribute '{key}' was modified during validation."
                            )

        policy_ok, policy_status, policy_cat, policy_msg = self._check_freeze_and_authorization(actions_snapshot)
        if not policy_ok:
            return False, policy_status, policy_cat, policy_msg

        compat_ok, compat_msg = self._validate_intent_action_compatibility(intent_snapshot, actions_snapshot)
        if not compat_ok:
            return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, compat_msg

        for act in actions_snapshot:
            trust_ok, trust_msg = self._validate_action_trust(act)
            if not trust_ok:
                return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, trust_msg
            bound_ok, bound_msg = self._validate_action_boundary(act)
            if not bound_ok:
                return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, bound_msg

        return True, ExecutionStatus.SUCCESS, FailureCategory.UNKNOWN, ""

    # ---- M10: permission prompt --------------------------------------------------------------------------

    def _ask_permission(self, command: str, steps: Sequence[PlanStep], exact_open: bool = False) -> _CheckResult:
        """Show the plan and wait for the answer. Anything but an explicit APPROVED denies."""
        def denied(message: str) -> _CheckResult:
            return False, ExecutionStatus.BLOCKED, FailureCategory.PERMISSION_DENIED, message

        try:
            approver = self._plan_approver or default_plan_approver()
            decision = approver.decide(PermissionRequest(command, tuple(steps), exact_open))
        except Exception as exc:
            return denied(PROMPT_FAILED_MESSAGE.format(reason=f"{type(exc).__name__}: {exc}"))
        if decision is ApprovalDecision.APPROVED:
            return _CHECK_PASSED
        return denied(NO_USER_MESSAGE if decision is ApprovalDecision.NO_USER else DENIED_MESSAGE)

    @staticmethod
    def _recheck_after_answer(actions: Sequence[Any], shown: Sequence[SemanticActionSnapshot]) -> _CheckResult:
        """
        The user may take minutes to answer. Validate every action again and require each one to be exactly
        what was shown, before the first side effect. Phase 2 still revalidates each action at dispatch.
        """
        def unchanged() -> bool:
            return tuple(SemanticActionSnapshot.from_action(a) for a in actions) == tuple(shown)

        problem = None
        try:
            # Compared before validating too: validate() would silently repair a tampered field.
            if not unchanged():
                problem = "The plan is no longer the one you approved."
            for action in actions if problem is None else ():
                valid, message = action.validate()
                if not valid:
                    problem = message
                    break
            if problem is None and not unchanged():
                problem = "The plan is no longer the one you approved."
        except Exception as exc:
            problem = f"{type(exc).__name__}: {exc}"
        if problem is None:
            return _CHECK_PASSED
        return False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED, (
            f"Not run: something changed while ARC waited for your answer. {problem}"
        )

    def _approve_locked_plan(self, command: str, actions: Tuple[Any, ...],
                             snapshots: Tuple[SemanticActionSnapshot, ...]) -> _CheckResult:
        """Gate between Phase 1 and Phase 2: use the chain approval covering this step, or ask now."""
        scope = _APPROVAL_SCOPE.get()
        if scope is not None and scope[0] is self:
            _engine, approval, step, expected_identity = scope
            if not approval.needs_new_answer(step):
                covered, message = approval.use(step, actions, snapshots, expected_identity)
                if covered:
                    return _CHECK_PASSED
                return False, ExecutionStatus.BLOCKED, FailureCategory.PERMISSION_DENIED, message
        try:
            steps = [describe_action(a) for a in actions]
        except Exception as exc:
            return False, ExecutionStatus.BLOCKED, FailureCategory.PERMISSION_DENIED, (
                PROMPT_FAILED_MESSAGE.format(reason=f"{type(exc).__name__}: {exc}")
            )
        answer = self._ask_permission(command, steps, self._names_exactly(actions))
        return self._recheck_after_answer(actions, snapshots) if answer[0] else answer

    def _names_exactly(self, actions: Tuple[Any, ...]) -> bool:
        """Did the user type exactly this one app or website? Never true in a chain, or when it cannot be told."""
        typed = _TYPED_LINE.get()
        if typed is None or typed[0] is not self or _APPROVAL_SCOPE.get() is not None:
            return False
        try:
            return is_exact_open(typed[1], actions)
        except Exception:  # not sure, so ask
            return False

    @contextlib.contextmanager
    def typed_line_scope(self, typed: Optional[str]):
        """
        Run a plan that ARC's own parser made from the whole line ``typed``. The approver is then told when the line
        names exactly what opens. Pass None for anything else, such as a model's plan.
        """
        token = _TYPED_LINE.set((self, typed) if typed is not None else None)
        try:
            yield
        finally:
            _TYPED_LINE.reset(token)

    def request_chain_approval(self, prepared_steps: Sequence[Tuple[str, Optional[Plan], Sequence[Intent]]],
                               bindings: Mapping[int, int], known_windows: Mapping[int, int] = MappingProxyType({}),
                               ) -> Tuple[Optional[ChainApproval], _CheckResult]:
        """
        Ask once for a whole chain, before its first step. ``prepared_steps`` are (command, plan, intents),
        with plan None for steps like "close it" whose window does not exist yet; ``bindings`` maps those to
        the earlier step they refer to. ``known_windows`` maps a step to the handle of the one window it is about: the
        plan shown for it is made again when it runs, and may then only be the same action on that window.
        Returns the approval to run each step under, or None and the reason.
        """
        shown: List[PlanStep] = []
        approved: Dict[int, ApprovedStep] = {}
        actions: List[Any] = []
        snapshots: List[SemanticActionSnapshot] = []
        try:
            check_steps_fit_together([(number, action) for number, (_command, plan, _intents)
                                      in enumerate(prepared_steps, 1) if plan is not None for action in plan.actions])
        except FileAccessError as exc:
            return None, (False, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED,
                          f"Nothing was run: {exc}")
        try:
            for number, (command, plan, intents) in enumerate(prepared_steps, 1):
                if plan is None:
                    if number not in bindings:
                        shown.append(describe_ask_again_step(command))
                        approved[number] = ApprovedStep()
                        continue
                    intent = intents[0]
                    capability = self.action_registry.classify_intent_goal(intent.goal)["action"]
                    if self.action_registry.is_close_action(capability):
                        # "close it" may only ever close the bound window, never every window of the app.
                        capability = "WindowClose"
                    params = {k: intent.entities[k] for k in ("x", "y", "width", "height") if k in intent.entities}
                    shown.append(describe_bound_step(capability, bindings[number], params))
                    approved[number] = ApprovedStep(capability=capability, params=params)
                elif not plan.actions:
                    shown.append(PlanStep("No desktop action (turns ARC on or off)", (("You typed", command),)))
                else:
                    step_snapshots = tuple(SemanticActionSnapshot.from_action(a) for a in plan.actions)
                    described = [describe_action(a) for a in plan.actions]
                    # Keep one number per chain step, so "the window that step 1 opens" is unambiguous.
                    shown.append(described[0] if len(described) == 1 else PlanStep(
                        f"Do {len(described)} actions",
                        tuple(pair for d in described for pair in (("Action", d.title),) + d.details
                              + ((("Warning", d.warning),) if d.warning else ())),
                    ))
                    if number in known_windows:
                        (action,) = plan.actions
                        approved[number] = ApprovedStep(
                            capability=action.name, hwnd=known_windows[number],
                            params={k: v for k, v in action.parameters.items() if k != "target"})
                        continue
                    approved[number] = ApprovedStep(snapshots=step_snapshots)
                    actions.extend(plan.actions)
                    snapshots.extend(step_snapshots)
        except Exception as exc:
            return None, (False, ExecutionStatus.BLOCKED, FailureCategory.PERMISSION_DENIED,
                          PROMPT_FAILED_MESSAGE.format(reason=f"{type(exc).__name__}: {exc}"))
        if approved:
            result = self._ask_permission(", then ".join(step[0] for step in prepared_steps), shown)
            if result[0]:
                result = self._recheck_after_answer(actions, snapshots)
            if not result[0]:
                return None, result
        return ChainApproval(approved), _CHECK_PASSED

    @contextlib.contextmanager
    def approval_scope(self, approval: ChainApproval, step: int,
                       expected_identity: Optional[Dict[str, Any]] = None):
        """Run one chain step under an approval from request_chain_approval."""
        token = _APPROVAL_SCOPE.set((self, approval, step, expected_identity))
        try:
            yield
        finally:
            _APPROVAL_SCOPE.reset(token)

    def execute_plan(self, plan: Plan) -> ExecutionResult:
        """
        Execute an Action Plan using strict two-phase execution:
        Phase 1 validates the entire plan, all targets, authorization, compatibility,
        and action preconditions BEFORE any action executes in Phase 2.
        Between them (M10) the user must approve the validated plan; a denied plan has zero side effects.
        """
        if plan is None:
            trace = self.trace_logger.start_trace("", None, [])
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.UNKNOWN)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message="No plan provided to ExecutionEngine.",
                failure_category=FailureCategory.UNKNOWN,
                error="NullPlan",
                trace_id=trace.execution_id,
            )

        if not isinstance(plan, Plan):
            trace = self.trace_logger.start_trace("", None, [])
            err = f"Invalid plan object: expected Plan, got {type(plan).__name__}."
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=err,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                error=err,
                trace_id=trace.execution_id,
            )

        ok_int, intent_obj, int_err = self._safe_read_attr(plan, "intent", None)
        if not ok_int:
            trace = self.trace_logger.start_trace("", None, [])
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=int_err or "Malformed plan intent.",
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                error=int_err or "MalformedIntent",
                trace_id=trace.execution_id,
            )

        ok_rc, raw_cmd_val, _ = self._safe_read_attr(intent_obj, "raw_command", "") if isinstance(intent_obj, Intent) else (True, "", None)
        ok_ig, ig_val, _ = self._safe_read_attr(intent_obj, "goal", None) if isinstance(intent_obj, Intent) else (True, None, None)
        raw_cmd = raw_cmd_val if ok_rc and isinstance(raw_cmd_val, str) else ""
        intent_goal = ig_val if ok_ig and isinstance(ig_val, str) else None

        ok_acts, raw_actions, acts_err = self._safe_read_attr(plan, "actions", None)
        if not ok_acts:
            trace = self.trace_logger.start_trace(raw_cmd, intent_goal, [])
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=acts_err or "Malformed plan actions collection.",
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                error=acts_err or "MalformedActions",
                trace_id=trace.execution_id,
            )

        if isinstance(raw_actions, (list, tuple)):
            action_names = []
            for a in raw_actions:
                ok_n, n_val, _ = self._safe_read_attr(a, "name", None)
                if ok_n and isinstance(n_val, str) and (isinstance(a, Action) or self._is_duck_typed_test_action(a)):
                    action_names.append(n_val)
                else:
                    action_names.append(type(a).__name__)
        else:
            action_names = []

        # Start lifecycle trace
        trace = self.trace_logger.start_trace(raw_cmd, intent_goal, action_names)

        ok_valid, plan_is_valid, valid_err = self._safe_read_attr(plan, "is_valid", False)
        if not ok_valid or not plan_is_valid:
            # Determine if plan validation failed due to safety or parameters
            val_err = valid_err or (getattr(plan, "validation_error", None) if ok_valid else None) or "Plan validation failed."
            if "disabled in development mode" in str(val_err).lower() or "safety" in str(val_err).lower():
                status = ExecutionStatus.BLOCKED
                category = FailureCategory.SAFETY_BLOCKED
            else:
                status = ExecutionStatus.FAILED
                category = FailureCategory.ACTION_VALIDATION_FAILED

            self.trace_logger.end_trace(trace.execution_id, status, category)
            return ExecutionResult(
                status=status,
                message=str(val_err),
                failure_category=category,
                error=str(val_err),
                trace_id=trace.execution_id
            )

        if not isinstance(intent_obj, Intent) or not isinstance(intent_goal, str) or not intent_goal.strip():
            err = "Malformed plan intent: expected Intent with non-empty goal."
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=err,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                error=err,
                trace_id=trace.execution_id,
            )

        if not isinstance(raw_actions, (list, tuple)):
            err = f"Malformed plan actions collection: expected list or tuple, got {type(raw_actions).__name__}."
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=err,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                error=err,
                trace_id=trace.execution_id,
            )

        if not raw_actions:
            # Special system intents like ACTIVATE or EXIT with no actions
            if intent_goal == "ACTIVATE":
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.SUCCESS, None)
                return ExecutionResult(
                    status=ExecutionStatus.SUCCESS,
                    message="ARC online. Awaiting commands.",
                    trace_id=trace.execution_id
                )
            elif intent_goal == "EXIT":
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.SUCCESS, None)
                return ExecutionResult(
                    status=ExecutionStatus.SUCCESS,
                    message="Shutting down. Goodbye.",
                    trace_id=trace.execution_id
                )
            else:
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message="I didn't understand that command. Try 'open [app/file/website]' or type 'exit' to quit.",
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    error="NoActionsFound",
                    trace_id=trace.execution_id
                )

        # Capture immutable plan & action semantic snapshots before ANY validation runs
        intent_snapshot = intent_obj
        actions_snapshot: Tuple[Any, ...] = tuple(raw_actions)
        try:
            semantic_intent_snapshot = SemanticIntentSnapshot.from_intent(intent_snapshot)
            pre_action_snapshots = tuple(SemanticActionSnapshot.from_action(a) for a in actions_snapshot)
        except Exception as exc:
            snap_err = f"Malformed plan state during snapshot capture ({type(exc).__name__}: {exc})."
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=snap_err,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                error=f"{type(exc).__name__}: {exc}",
                trace_id=trace.execution_id,
            )

        action_results: List[Dict[str, Any]] = []
        observations: List[Dict[str, Any]] = []
        verification_results: List[VerificationResult] = []

        # ======================================================================
        # PHASE 1 — WHOLE-PLAN VALIDATION BEFORE ANY EXECUTION OR MUTATION
        # ======================================================================

        # Phase 1.0: Initial snapshot, property safety, freeze, authorization, compatibility, trust & schemas
        inv_ok, inv_status, inv_cat, inv_msg = self._check_plan_snapshot_and_invariants(
            plan,
            intent_snapshot,
            semantic_intent_snapshot,
            actions_snapshot,
            pre_action_snapshots,
        )
        if not inv_ok:
            self.trace_logger.end_trace(trace.execution_id, inv_status, inv_cat)
            return ExecutionResult(
                status=inv_status,
                message=inv_msg,
                failure_category=inv_cat,
                action_results=action_results,
                observations=observations,
                verification_results=verification_results,
                error=inv_msg,
                trace_id=trace.execution_id,
            )

        # Phase 1D: Incremental per-action validation and locking across the snapshot.
        locked_action_snapshots: List[Optional[SemanticActionSnapshot]] = [None] * len(actions_snapshot)
        for step_idx, action in enumerate(actions_snapshot):
            # Confirm previously locked steps and upcoming unvalidated steps are clean before running validate()
            pre_step_ok, pre_step_status, pre_step_cat, pre_step_msg = self._check_plan_snapshot_and_invariants(
                plan,
                intent_snapshot,
                semantic_intent_snapshot,
                actions_snapshot,
                pre_action_snapshots,
                locked_action_snapshots=locked_action_snapshots,
            )
            if not pre_step_ok:
                self.trace_logger.end_trace(trace.execution_id, pre_step_status, pre_step_cat)
                return ExecutionResult(
                    status=pre_step_status,
                    message=pre_step_msg,
                    failure_category=pre_step_cat,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=pre_step_msg,
                    trace_id=trace.execution_id,
                )

            try:
                valid, val_msg = action.validate()
            except Exception as exc:
                val_msg = f"Validation failed due to unexpected error ({type(exc).__name__}: {exc})."
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=val_msg,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=f"{type(exc).__name__}: {exc}",
                    trace_id=trace.execution_id,
                )

            if not valid:
                if "disabled in development mode" in val_msg.lower() or "safety" in val_msg.lower():
                    status = ExecutionStatus.BLOCKED
                    category = FailureCategory.SAFETY_BLOCKED
                else:
                    status = ExecutionStatus.FAILED
                    category = FailureCategory.ACTION_VALIDATION_FAILED

                self.trace_logger.end_trace(trace.execution_id, status, category)
                return ExecutionResult(
                    status=status,
                    message=val_msg,
                    failure_category=category,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=val_msg,
                    trace_id=trace.execution_id
                )

            if getattr(action, "risk_level", None) == RiskLevel.HIGH and "disabled in development mode" in val_msg.lower():
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED)
                return ExecutionResult(
                    status=ExecutionStatus.BLOCKED,
                    message=val_msg,
                    failure_category=FailureCategory.SAFETY_BLOCKED,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    trace_id=trace.execution_id
                )

            # Verify only permitted validation fields on step_idx changed and earlier locked/future steps were untouched
            post_ok, post_status, post_cat, post_msg = self._check_plan_snapshot_and_invariants(
                plan,
                intent_snapshot,
                semantic_intent_snapshot,
                actions_snapshot,
                pre_action_snapshots,
                locked_action_snapshots=locked_action_snapshots,
                validating_index=step_idx,
            )
            if not post_ok:
                self.trace_logger.end_trace(trace.execution_id, post_status, post_cat)
                return ExecutionResult(
                    status=post_status,
                    message=post_msg,
                    failure_category=post_cat,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=post_msg,
                    trace_id=trace.execution_id,
                )

            try:
                locked_action_snapshots[step_idx] = SemanticActionSnapshot.from_action(action)
            except Exception as exc:
                snap_err = f"Failed to lock validated action state ({type(exc).__name__}: {exc})."
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=snap_err,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=f"{type(exc).__name__}: {exc}",
                    trace_id=trace.execution_id,
                )

        # Every action in the plan is now permanently locked before Phase 2 starts
        validated_action_snapshots: Tuple[SemanticActionSnapshot, ...] = tuple(
            s for s in locked_action_snapshots if s is not None
        )
        if len(validated_action_snapshots) != len(actions_snapshot):
            snap_err = "Incomplete Phase 1D action validation locking."
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=snap_err,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                error=snap_err,
                trace_id=trace.execution_id,
            )

        # M10: the user approves exactly the plan that Phase 1 locked.
        perm_ok, perm_status, perm_cat, perm_msg = self._approve_locked_plan(
            raw_cmd, actions_snapshot, validated_action_snapshots
        )
        if not perm_ok:
            self.trace_logger.end_trace(trace.execution_id, perm_status, perm_cat)
            return ExecutionResult(
                status=perm_status,
                message=perm_msg,
                failure_category=perm_cat,
                error=perm_msg,
                trace_id=trace.execution_id,
            )

        # ======================================================================
        # PHASE 2 — EXECUTION (only after 100% of Phase 1 & snapshot checks pass)
        # ======================================================================
        for action in actions_snapshot:
            # Re-verify full semantic snapshot, dependencies, freeze, authorization, trust, and boundary invariants before each step.
            step_inv_ok, step_inv_status, step_inv_cat, step_inv_msg = self._check_plan_snapshot_and_invariants(
                plan,
                intent_snapshot,
                semantic_intent_snapshot,
                actions_snapshot,
                pre_action_snapshots,
                locked_action_snapshots=validated_action_snapshots,
            )
            if not step_inv_ok:
                self.trace_logger.end_trace(trace.execution_id, step_inv_status, step_inv_cat)
                return ExecutionResult(
                    status=step_inv_status,
                    message=step_inv_msg,
                    failure_category=step_inv_cat,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=step_inv_msg,
                    trace_id=trace.execution_id,
                )

            # For subsequent steps in a multi-action plan, verify target still exists/matches Phase 1's
            # immutable identity using NON-MUTATING _revalidate_target_before_execute()
            if action_results and isinstance(action, BaseWindowAction):
                try:
                    ok_t, _, safe_tgt = action._safe_target_param()
                    if not ok_t:
                        reval_ok, reval_msg = False, "Window target is invalid prior to step execution."
                    else:
                        reval_ok, reval_msg, _, _, _ = action._revalidate_target_before_execute(safe_tgt)
                except Exception as exc:
                    reval_ok = False
                    reval_msg = f"Target revalidation failed unexpectedly ({type(exc).__name__}: {exc})."
                if not reval_ok:
                    self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=reval_msg,
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                        action_results=action_results,
                        observations=observations,
                        verification_results=verification_results,
                        error=reval_msg,
                        trace_id=trace.execution_id,
                    )

            # Capture pre-execution baseline for actions requiring before/after delta verification
            pre_snapshot: Optional[Dict[str, Any]] = None
            capture_fn = getattr(self.observer, "capture_pre_execution_snapshot", None)
            if callable(capture_fn):
                try:
                    pre_expected = action.get_expected_state()
                    if pre_expected is not None and getattr(pre_expected, "action_kind", None) in (
                        "uwp_launch", "file_open", "web_open", "app_launch"
                    ) or getattr(pre_expected, "requires_launch_delta_for_success", False) is True:
                        snap = capture_fn(pre_expected)
                        if isinstance(snap, dict):
                            pre_snapshot = snap
                except Exception as exc:
                    pre_err_msg = f"Pre-execution baseline observation failed ({type(exc).__name__}: {exc})."
                    self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.OBSERVATION_FAILED)
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=pre_err_msg,
                        failure_category=FailureCategory.OBSERVATION_FAILED,
                        action_results=action_results,
                        observations=observations,
                        verification_results=verification_results,
                        error=f"{type(exc).__name__}: {exc}",
                        trace_id=trace.execution_id,
                    )

            # Execute action (issue pipeline-bound close authorization grant ONLY for allowlisted close actions)
            spec = self._lookup_capability_spec(action.name)
            perm_key = spec.required_permission if spec is not None else self.action_registry.get_permission_key_for_action(action.name)
            requires_close_grant = (
                isinstance(action, (AppCloseAction, WindowCloseAction))
                and not isinstance(action, Mock)
                and (
                    perm_key == "close"
                    or self.action_registry.is_close_action(action.name)
                    or self.action_registry.is_destructive_action(action.name)
                )
            )
            try:
                if requires_close_grant:
                    proof_token = _ACTIVE_ISSUANCE_PROOF.set((id(self), id(action), str(action.name)))
                    try:
                        with authorize_close_execution(
                            engine=self,
                            action=action,
                            plan=plan,
                            _engine_secret=self.__issuer_secret,
                            _action_validated=True,
                        ):
                            exec_success, exec_msg, exec_data = action.execute()
                    except PermissionError as exc:
                        p_msg = str(exc) or "Close authorization denied."
                        is_freeze_err = "development" in p_msg.lower() or "freeze" in p_msg.lower()
                        status = ExecutionStatus.BLOCKED if is_freeze_err else ExecutionStatus.FAILED
                        cat = FailureCategory.SAFETY_BLOCKED if is_freeze_err else FailureCategory.EXECUTION_FAILED
                        # M7 (audit J1): the step reached the close-authorization boundary; record it so the
                        # report never claims "rejected before execution" for a dispatched step.
                        self.trace_logger.record_step(
                            trace.execution_id, action.name,
                            {"status": "CLOSE_AUTHORIZATION_DENIED", "failure_stage": "close_authorization", "message": p_msg},
                            None,
                        )
                        self.trace_logger.end_trace(trace.execution_id, status, cat)
                        return ExecutionResult(
                            status=status,
                            message=p_msg,
                            failure_category=cat,
                            action_results=action_results,
                            observations=observations,
                            verification_results=verification_results,
                            error=p_msg,
                            trace_id=trace.execution_id,
                        )
                    finally:
                        _ACTIVE_ISSUANCE_PROOF.reset(proof_token)
                else:
                    with file_dispatch(action) if isinstance(action, BaseFileAction) else contextlib.nullcontext():
                        exec_success, exec_msg, exec_data = action.execute()
            except Exception as exc:
                diag = f"{type(exc).__name__}: {exc}"
                is_expected = isinstance(exc, (WindowResolverError, OSError, RuntimeError))
                exec_success = False
                exec_msg = f"{action.name} failed during execution ({diag})."
                exec_data = {
                    "status": "RESOLVER_ERROR" if is_expected else "UNEXPECTED_EXECUTION_ERROR",
                    "failure_stage": "execution_attempted",
                    "execution_attempted": True,
                    "exception_class": type(exc).__name__,
                    "diagnostic": diag,
                }
            action_results.append({
                "action": action.name,
                "success": exec_success,
                "message": exec_msg,
                "data": exec_data
            })

            if not exec_success:
                # M7 (audit J1): the action was dispatched, so the trace must show the attempted step.
                self.trace_logger.record_step(trace.execution_id, action.name, exec_data, None)
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.EXECUTION_FAILED)
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=exec_msg,
                    failure_category=FailureCategory.EXECUTION_FAILED,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=exec_msg,
                    trace_id=trace.execution_id
                )

            # Get ExpectedState, observe telemetry, and verify invariants without hiding post-mutation errors
            try:
                expected_state = action.get_expected_state()
                if pre_snapshot is not None and expected_state is not None and hasattr(expected_state, "baseline_observation"):
                    expected_state.baseline_observation = pre_snapshot
                obs_data = self.observer.observe_state(expected_state)
            except Exception as exc:
                diag = f"{type(exc).__name__}: {exc}"
                obs_err_msg = f"{exec_msg} Post-execution observation failed ({diag}); outcome cannot be verified."
                ver_fail = VerificationResult(
                    verified=False,
                    status=ExecutionStatus.NOT_VERIFIED,
                    category=FailureCategory.OBSERVATION_FAILED,
                    details=obs_err_msg,
                )
                verification_results.append(ver_fail)
                self.trace_logger.record_step(trace.execution_id, action.name, exec_data, ver_fail)
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.NOT_VERIFIED, FailureCategory.OBSERVATION_FAILED)
                return ExecutionResult(
                    status=ExecutionStatus.NOT_VERIFIED,
                    message=obs_err_msg,
                    failure_category=FailureCategory.OBSERVATION_FAILED,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=diag,
                    trace_id=trace.execution_id,
                )
            observations.append({
                "action": action.name,
                "telemetry": obs_data
            })

            try:
                ver_result = self.verifier.verify(expected_state, obs_data, action.name)
            except Exception as exc:
                diag = f"{type(exc).__name__}: {exc}"
                ver_err_msg = f"{exec_msg} Post-execution verification failed ({diag}); outcome cannot be verified."
                ver_fail = VerificationResult(
                    verified=False,
                    status=ExecutionStatus.NOT_VERIFIED,
                    category=FailureCategory.OBSERVATION_FAILED,
                    details=ver_err_msg,
                )
                verification_results.append(ver_fail)
                self.trace_logger.record_step(trace.execution_id, action.name, exec_data, ver_fail)
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.NOT_VERIFIED, FailureCategory.OBSERVATION_FAILED)
                return ExecutionResult(
                    status=ExecutionStatus.NOT_VERIFIED,
                    message=ver_err_msg,
                    failure_category=FailureCategory.OBSERVATION_FAILED,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=diag,
                    trace_id=trace.execution_id,
                )
            verification_results.append(ver_result)

            # Record step in execution trace
            self.trace_logger.record_step(trace.execution_id, action.name, exec_data, ver_result)

            # Check if verification failed or was not verified
            if ver_result.status == ExecutionStatus.FAILED:
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, ver_result.category)
                if exec_success and ver_result.category == FailureCategory.TIMEOUT:
                    msg = f"{exec_msg} Launch initiated, but process confirmation timed out."
                else:
                    msg = ver_result.details

                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=msg,
                    failure_category=ver_result.category,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=ver_result.details,
                    trace_id=trace.execution_id
                )

            if ver_result.status == ExecutionStatus.NOT_VERIFIED:
                self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.NOT_VERIFIED, ver_result.category)
                if exec_success:
                    detail_text = (ver_result.details or "Verification could not reliably determine outcome state.").strip()
                    msg = f"{exec_msg} {detail_text}".strip()
                else:
                    msg = ver_result.details

                return ExecutionResult(
                    status=ExecutionStatus.NOT_VERIFIED,
                    message=msg,
                    failure_category=ver_result.category or FailureCategory.OBSERVATION_FAILED,
                    action_results=action_results,
                    observations=observations,
                    verification_results=verification_results,
                    error=ver_result.details,
                    trace_id=trace.execution_id
                )

        # Aggregate overall status across action steps
        final_status = ExecutionStatus.SUCCESS
        final_category = None

        if any(v.status == ExecutionStatus.PARTIAL for v in verification_results):
            final_status = ExecutionStatus.PARTIAL
        elif any(v.status == ExecutionStatus.NOT_VERIFIED for v in verification_results):
            final_status = ExecutionStatus.NOT_VERIFIED
            final_category = FailureCategory.OBSERVATION_FAILED

        self.trace_logger.end_trace(trace.execution_id, final_status, final_category)
        
        final_msg = action_results[-1]["message"] if action_results else "Plan executed successfully."
        return ExecutionResult(
            status=final_status,
            message=final_msg,
            failure_category=final_category,
            action_results=action_results,
            observations=observations,
            verification_results=verification_results,
            trace_id=trace.execution_id
        )
