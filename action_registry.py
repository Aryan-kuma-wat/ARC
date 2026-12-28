"""
ARC Action Capability Registry - Milestone 2A
Single source of truth for action registration, metadata, parameter schemas, and instantiation.
"""

import re
from types import MappingProxyType
from typing import Dict, Any, List, Optional, Tuple
from models import ActionSpec, RiskLevel, Intent, validate_foreground_identity_object
from actions import (
    Action, AppLaunchAction, FileOpenAction, WebOpenAction, WebSearchAction,
    AppCloseAction, CreateFilePrepareAction,
    WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction,
    WindowCloseAction, WindowMoveAction, WindowResizeAction,
    validate_app_close_target, validate_window_close_target,
)
from window_resolver import IWindowResolver
from file_actions import FileCopyAction, FileMoveAction, FileRenameAction, FolderCreateAction
from file_access import ApprovedFolders
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver
from app_closer import AppCloser
from executor import Executor


class ActionRegistry:
    """Authoritative registry for supported ARC action capabilities"""

    CANONICAL_PERMISSION_KEYS = frozenset({
        "focus",
        "minimize",
        "maximize",
        "restore",
        "close",
        "move",
        "resize",
        "files",
    })

    RESERVED_CLOSE_ALIASES = frozenset({
        "AppClose",
        "AppCloseAction",
        "WindowClose",
        "WindowCloseAction",
        "CLOSE",
        "CLOSE_APP",
        "CLOSE_TAB",
        "CLOSE_WINDOW",
        "WINDOW_CLOSE",
    })

    # Explicit authoritative mapping for every IntentParser output goal (M6.2 Phase 5)
    # Classifications:
    # - "supported": Maps directly to a registered ActionRegistry capability
    # - "system": Engine lifecycle command (no OS Action required)
    # - "unsupported_recognized": Recognized by IntentParser grammar, not registered as executable capability
    # - "rejected_control": Explicit fail-closed safety sentinel (NEGATED)
    # - "unknown": Unrecognized command sentinel (UNKNOWN)
    INTENT_CAPABILITY_MAP = MappingProxyType({
        "OPEN_APP": MappingProxyType({"classification": "supported", "action": "AppLaunch"}),
        "OPEN_FILE": MappingProxyType({"classification": "supported", "action": "FileOpen"}),
        "OPEN_WEBSITE": MappingProxyType({"classification": "supported", "action": "WebOpen"}),
        "OPEN_IN_BROWSER": MappingProxyType({"classification": "supported", "action": "WebOpen"}),
        "CREATE_NEW_FILE": MappingProxyType({"classification": "supported", "action": "CreateFilePrepare"}),
        "OPEN_TARGET": MappingProxyType({"classification": "supported", "action": "OpenTargetResolution"}),
        "CLOSE": MappingProxyType({"classification": "supported", "action": "AppClose"}),
        "CLOSE_APP": MappingProxyType({"classification": "supported", "action": "AppClose"}),
        "CLOSE_TAB": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "FOCUS_WINDOW": MappingProxyType({"classification": "supported", "action": "WindowFocus"}),
        "MINIMIZE_WINDOW": MappingProxyType({"classification": "supported", "action": "WindowMinimize"}),
        "MAXIMIZE_WINDOW": MappingProxyType({"classification": "supported", "action": "WindowMaximize"}),
        "RESTORE_WINDOW": MappingProxyType({"classification": "supported", "action": "WindowRestore"}),
        "CLOSE_WINDOW": MappingProxyType({"classification": "supported", "action": "WindowClose"}),
        "MOVE_WINDOW": MappingProxyType({"classification": "supported", "action": "WindowMove"}),
        "RESIZE_WINDOW": MappingProxyType({"classification": "supported", "action": "WindowResize"}),
        # M12. Not in PLANNER_GOAL_SPECS: search text leaves the computer, so it only ever comes from the user.
        "WEB_SEARCH": MappingProxyType({"classification": "supported", "action": "WebSearch"}),
        # M11. Deliberately not in PLANNER_GOAL_SPECS: the model cannot propose a change to the user's files.
        "CREATE_FOLDER": MappingProxyType({"classification": "supported", "action": "FolderCreate"}),
        "MOVE_FILE": MappingProxyType({"classification": "supported", "action": "FileMove"}),
        "COPY_FILE": MappingProxyType({"classification": "supported", "action": "FileCopy"}),
        "RENAME_FILE": MappingProxyType({"classification": "supported", "action": "FileRename"}),
        "ACTIVATE": MappingProxyType({"classification": "system", "action": None}),
        "EXIT": MappingProxyType({"classification": "system", "action": None}),
        "SAVE_FILE": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "NEW_TAB": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "MINIMIZE": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "MAXIMIZE": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "COPY": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "PASTE": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "UNDO": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "REDO": MappingProxyType({"classification": "unsupported_recognized", "action": None}),
        "NEGATED": MappingProxyType({"classification": "rejected_control", "action": None}),
        "UNKNOWN": MappingProxyType({"classification": "unknown", "action": None}),
    })

    # M9: single source for every LLM-plannable goal. Capability descriptors (prompt),
    # proposal entity rules (local validator) and the provider response schema are all
    # derived from this table, so the three cannot drift apart. Order is prompt order.
    # Each entry: goal, backing action, description, ordered entity -> type, int bounds.
    PLANNER_GOAL_SPECS: Tuple[MappingProxyType, ...] = tuple(MappingProxyType(e) for e in (
        {"goal": "OPEN_APP", "action": "AppLaunch",
         "description": "Launch a desktop application by name.",
         "entities": (("target_app", str),)},
        {"goal": "OPEN_FILE", "action": "FileOpen",
         "description": "Open a local file or document by path or filename.",
         "entities": (("path_ref", str),)},
        {"goal": "OPEN_WEBSITE", "action": "WebOpen",
         "description": "Open a URL or web domain in the default browser.",
         "entities": (("website", str),)},
        {"goal": "OPEN_IN_BROWSER", "action": "WebOpen",
         "description": "Open a URL or web domain in a specific browser.",
         "entities": (("website", str), ("browser", str))},
        {"goal": "CREATE_NEW_FILE", "action": "CreateFilePrepare",
         "description": "Prepare a new blank file in an editor application.",
         "entities": (("target_app", str),)},
        {"goal": "CLOSE_APP", "action": "AppClose",
         "description": "Terminate or close a running application.",
         "entities": (("target_app", str),)},
        {"goal": "FOCUS_WINDOW", "action": "WindowFocus",
         "description": "Bring a uniquely identified visible desktop window to the foreground.",
         "entities": (("target", str),)},
        {"goal": "MINIMIZE_WINDOW", "action": "WindowMinimize",
         "description": "Minimize a uniquely identified desktop window.",
         "entities": (("target", str),)},
        {"goal": "MAXIMIZE_WINDOW", "action": "WindowMaximize",
         "description": "Maximize a uniquely identified desktop window.",
         "entities": (("target", str),)},
        {"goal": "RESTORE_WINDOW", "action": "WindowRestore",
         "description": "Restore a uniquely identified desktop window from minimized or maximized state.",
         "entities": (("target", str),)},
        {"goal": "CLOSE_WINDOW", "action": "WindowClose",
         "description": "Close a uniquely identified visible desktop window (protected by authorization and freeze policy).",
         "entities": (("target", str),)},
        {"goal": "MOVE_WINDOW", "action": "WindowMove",
         "description": "Move a uniquely identified desktop window to integer screen coordinates (x, y).",
         "entities": (("target", str), ("x", int), ("y", int)),
         "int_bounds": {"x": (-100_000, 100_000), "y": (-100_000, 100_000)}},
        {"goal": "RESIZE_WINDOW", "action": "WindowResize",
         "description": "Resize a uniquely identified desktop window to positive integer dimensions (width, height).",
         "entities": (("target", str), ("width", int), ("height", int)),
         "int_bounds": {"width": (1, 50_000), "height": (1, 50_000)}},
    ))

    def __init__(self):
        self._specs: Dict[str, ActionSpec] = {}
        self._alias_to_spec: Dict[str, str] = {}
        self._register_defaults()

    def _register_defaults(self):
        """Register standard ARC Milestone 1A/1B/1C and Gate 5D action capabilities"""
        self.register_action(ActionSpec(
            name="AppLaunch",
            action_class=AppLaunchAction,
            param_schema={"app_name": str},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))

        self.register_action(ActionSpec(
            name="FileOpen",
            action_class=FileOpenAction,
            param_schema={"path_ref": str},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))

        self.register_action(ActionSpec(
            name="WebOpen",
            action_class=WebOpenAction,
            param_schema={"website_ref": str},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))

        self.register_action(ActionSpec(
            name="WebSearch",
            action_class=WebSearchAction,
            param_schema={"query": str},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))

        self.register_action(ActionSpec(
            name="AppClose",
            action_class=AppCloseAction,
            param_schema={"app_name": str},
            risk_level=RiskLevel.HIGH,
            required_permission="close",
            is_destructive=True,
            is_protected=True,
            aliases=("AppCloseAction", "CLOSE", "CLOSE_APP", "CLOSE_TAB"),
        ))

        self.register_action(ActionSpec(
            name="CreateFilePrepare",
            action_class=CreateFilePrepareAction,
            param_schema={"target_app": str},
            risk_level=RiskLevel.LOW,
            required_permission=None,
            is_destructive=False,
            is_protected=False,
        ))

        self.register_action(ActionSpec(
            name="WindowFocus",
            action_class=WindowFocusAction,
            param_schema={"target": str},
            risk_level=RiskLevel.LOW,
            required_permission="focus",
            is_destructive=False,
            is_protected=True,
            aliases=("WindowFocusAction",),
        ))

        self.register_action(ActionSpec(
            name="WindowMinimize",
            action_class=WindowMinimizeAction,
            param_schema={"target": str},
            risk_level=RiskLevel.LOW,
            required_permission="minimize",
            is_destructive=False,
            is_protected=True,
            aliases=("WindowMinimizeAction",),
        ))

        self.register_action(ActionSpec(
            name="WindowMaximize",
            action_class=WindowMaximizeAction,
            param_schema={"target": str},
            risk_level=RiskLevel.LOW,
            required_permission="maximize",
            is_destructive=False,
            is_protected=True,
            aliases=("WindowMaximizeAction",),
        ))

        self.register_action(ActionSpec(
            name="WindowRestore",
            action_class=WindowRestoreAction,
            param_schema={"target": str},
            risk_level=RiskLevel.LOW,
            required_permission="restore",
            is_destructive=False,
            is_protected=True,
            aliases=("WindowRestoreAction",),
        ))

        self.register_action(ActionSpec(
            name="WindowClose",
            action_class=WindowCloseAction,
            param_schema={"target": str},
            risk_level=RiskLevel.LOW,
            required_permission="close",
            is_destructive=True,
            is_protected=True,
            aliases=("WindowCloseAction", "CLOSE_WINDOW", "WINDOW_CLOSE"),
        ))

        self.register_action(ActionSpec(
            name="WindowMove",
            action_class=WindowMoveAction,
            param_schema={"target": str, "x": int, "y": int},
            risk_level=RiskLevel.LOW,
            required_permission="move",
            is_destructive=False,
            is_protected=True,
            aliases=("WindowMoveAction",),
        ))

        self.register_action(ActionSpec(
            name="WindowResize",
            action_class=WindowResizeAction,
            param_schema={"target": str, "width": int, "height": int},
            risk_level=RiskLevel.LOW,
            required_permission="resize",
            is_destructive=False,
            is_protected=True,
            aliases=("WindowResizeAction",),
        ))

        for name, action_class, params in (
            ("FolderCreate", FolderCreateAction, ("path",)),
            ("FileMove", FileMoveAction, ("source", "destination_folder")),
            ("FileCopy", FileCopyAction, ("source", "destination_folder")),
            ("FileRename", FileRenameAction, ("source", "new_name")),
        ):
            self.register_action(ActionSpec(
                name=name,
                action_class=action_class,
                param_schema={p: str for p in params},
                risk_level=RiskLevel.MEDIUM,
                required_permission="files",
                is_destructive=False,  # nothing is deleted or replaced
                is_protected=True,
            ))

    def register_action(self, spec: ActionSpec):
        """
        Register a new action capability specification after strict metadata,
        duplicate canonical name, and alias collision validation.
        """
        meta_ok, meta_err = self.validate_spec_metadata(spec)
        if not meta_ok:
            raise ValueError(meta_err)

        if spec.name in self._specs or spec.name in self._alias_to_spec:
            raise ValueError(f"Duplicate or conflicting action capability name '{spec.name}'.")

        aliases = getattr(spec, "aliases", ())
        for alias in aliases:
            if alias == spec.name:
                continue
            if alias in self._specs or alias in self._alias_to_spec:
                raise ValueError(f"Conflicting action alias '{alias}' cannot shadow an existing capability.")

        self._specs[spec.name] = spec
        for alias in aliases:
            if alias != spec.name:
                self._alias_to_spec[alias] = spec.name

    def snapshot_capabilities(self) -> Tuple[MappingProxyType, MappingProxyType]:
        """Return immutable snapshots of registered ActionSpecs and aliases."""
        return (
            MappingProxyType(dict(self._specs)),
            MappingProxyType(dict(self._alias_to_spec)),
        )

    def is_registered(self, name: str) -> bool:
        """Check if action name is registered."""
        return name in self._specs

    def get_spec(self, name: str) -> Optional[ActionSpec]:
        """Retrieve ActionSpec for an action name or declared alias."""
        if not isinstance(name, str) or not name:
            return None
        if name in self._specs:
            return self._specs[name]
        canonical = self._alias_to_spec.get(name)
        if canonical:
            return self._specs.get(canonical)
        return None

    def get_supported_actions(self) -> List[ActionSpec]:
        """Return list of all registered action specs"""
        return list(self._specs.values())

    def validate_spec_metadata(self, spec: Optional[ActionSpec]) -> Tuple[bool, str]:
        """
        Validate that an ActionSpec carries coherent, well-typed capability metadata.
        Destructive/high-risk, close-class, or protected actions missing valid
        permission metadata fail closed.
        """
        if not isinstance(spec, ActionSpec):
            return False, "Capability specification is missing or not an ActionSpec."
        if not isinstance(spec.name, str) or not spec.name.strip():
            return False, "Capability specification name is missing or invalid."
        if spec.name in self.CANONICAL_PERMISSION_KEYS:
            return False, f"Action name '{spec.name}' cannot collide with canonical permission key."
        if not isinstance(spec.action_class, type):
            return False, f"Invalid action_class on ActionSpec '{spec.name}'."
        if not isinstance(spec.risk_level, RiskLevel):
            return False, f"Invalid risk_level type on ActionSpec '{spec.name}'."
        if not isinstance(spec.is_destructive, bool):
            return False, f"Invalid is_destructive type on ActionSpec '{spec.name}'."
        if not isinstance(spec.is_protected, bool):
            return False, f"Invalid is_protected type on ActionSpec '{spec.name}'."
        if spec.required_permission is not None and (
            not isinstance(spec.required_permission, str) or not spec.required_permission.strip()
        ):
            return False, f"Invalid required_permission on ActionSpec '{spec.name}'."
        aliases = getattr(spec, "aliases", ())
        if not isinstance(aliases, (tuple, list)) or any(not isinstance(a, str) or not a.strip() for a in aliases):
            return False, f"Invalid aliases metadata on ActionSpec '{spec.name}'."

        # Known destructive close Action classes must declare matching close/destructive metadata
        if issubclass(spec.action_class, (AppCloseAction, WindowCloseAction)):
            if not spec.is_destructive or not spec.is_protected or spec.required_permission != "close":
                return (
                    False,
                    f"Close capability '{spec.name}' ({spec.action_class.__name__}) must declare is_destructive=True, is_protected=True, required_permission='close'.",
                )
            if issubclass(spec.action_class, AppCloseAction) and spec.risk_level != RiskLevel.HIGH:
                return False, f"AppClose capability '{spec.name}' must declare RiskLevel.HIGH."

        # Known protected Window classes must declare matching window permission
        window_class_perms = {
            WindowFocusAction: "focus",
            WindowMinimizeAction: "minimize",
            WindowMaximizeAction: "maximize",
            WindowRestoreAction: "restore",
            WindowMoveAction: "move",
            WindowResizeAction: "resize",
        }
        for wcls, expected_perm in window_class_perms.items():
            if issubclass(spec.action_class, wcls):
                if not spec.is_protected or spec.required_permission != expected_perm:
                    return (
                        False,
                        f"Window capability '{spec.name}' must declare is_protected=True and required_permission='{expected_perm}'.",
                    )

        # Canonical close alias protection & alias-permission coherence
        for alias in aliases:
            if alias in self.CANONICAL_PERMISSION_KEYS:
                return False, f"Alias '{alias}' on '{spec.name}' cannot collide with canonical permission key."
            if alias in self.RESERVED_CLOSE_ALIASES and (
                spec.required_permission != "close" or not spec.is_destructive or not spec.is_protected
            ):
                return (
                    False,
                    f"Alias permission mismatch: reserved close alias '{alias}' requires 'close', is_destructive=True, is_protected=True.",
                )

        if spec.is_destructive or spec.risk_level == RiskLevel.HIGH:
            if not spec.is_protected:
                return False, f"Destructive or HIGH-risk capability '{spec.name}' must set is_protected=True."
            if not spec.required_permission or spec.required_permission not in self.CANONICAL_PERMISSION_KEYS:
                return (
                    False,
                    f"Destructive or HIGH-risk capability '{spec.name}' lacks a valid required_permission.",
                )

        if spec.required_permission is not None:
            if spec.required_permission not in self.CANONICAL_PERMISSION_KEYS:
                return False, f"Unknown required_permission '{spec.required_permission}' on ActionSpec '{spec.name}'."
            if not spec.is_protected:
                return False, f"Capability '{spec.name}' with required_permission must set is_protected=True."

        if spec.is_protected and not spec.required_permission:
            return False, f"Protected capability '{spec.name}' must declare required_permission."

        return True, "Capability metadata valid."

    def is_window_action(self, action_name: str) -> bool:
        """Check if an action name maps to a registered authoritative Window capability."""
        spec = self.get_spec(action_name)
        if spec is None:
            return False
        return spec.name.startswith("Window") and spec.is_protected

    def is_close_action(self, action_name: str) -> bool:
        """Check if an action name maps to an authoritative registered close capability."""
        spec = self.get_spec(action_name)
        if spec is None:
            return False
        ok, _ = self.validate_spec_metadata(spec)
        return ok and spec.required_permission == "close"

    def is_destructive_action(self, action_name: str) -> bool:
        """Check authoritative metadata for whether an action is destructive."""
        spec = self.get_spec(action_name)
        if spec is None:
            return False
        ok, _ = self.validate_spec_metadata(spec)
        if not ok:
            return True
        return bool(spec.is_destructive or spec.risk_level == RiskLevel.HIGH)

    def is_protected_action(self, action_name: str) -> bool:
        """
        Check if an action is protected under centralized engine authorization.
        Driven by authoritative ActionSpec metadata; unknown/unregistered or
        invalidly configured capabilities fail closed (protected = True).
        """
        if not isinstance(action_name, str) or not action_name.strip():
            return True
        spec = self.get_spec(action_name)
        if spec is None:
            return True
        ok, _ = self.validate_spec_metadata(spec)
        if not ok:
            return True
        return bool(
            spec.is_protected
            or spec.is_destructive
            or spec.risk_level == RiskLevel.HIGH
            or spec.required_permission is not None
        )

    def get_permission_key_for_action(self, action_name: str) -> Optional[str]:
        """Return canonical permission key from authoritative metadata, or None if unmapped/invalid."""
        if not isinstance(action_name, str) or not action_name.strip():
            return None
        if action_name in self.CANONICAL_PERMISSION_KEYS:
            return action_name
        spec = self.get_spec(action_name)
        if spec is None:
            return None
        ok, _ = self.validate_spec_metadata(spec)
        if not ok:
            return None
        return spec.required_permission

    def _planner_goal_specs(self) -> List[MappingProxyType]:
        """PLANNER_GOAL_SPECS entries whose backing action is registered in this registry."""
        return [e for e in self.PLANNER_GOAL_SPECS if self.is_registered(e["action"])]

    def get_capability_descriptors(self) -> List[Dict[str, Any]]:
        """
        Return authoritative capability descriptors for reasoning prompt construction.
        Derived from PLANNER_GOAL_SPECS, filtered to registered actions.
        """
        type_names = {str: "string", int: "integer"}
        return [
            {
                "goal": e["goal"],
                "description": e["description"],
                "required_entities": [name for name, _ in e["entities"]],
                "entity_types": {name: type_names[t] for name, t in e["entities"]},
            }
            for e in self._planner_goal_specs()
        ]

    def get_planner_entity_rules(self) -> Dict[str, Dict[str, Any]]:
        """
        Return per-goal proposal validation rules (required keys, types, int bounds) for the
        local proposal validator. Derived from PLANNER_GOAL_SPECS, filtered to registered actions.
        """
        return {
            e["goal"]: {
                "required": frozenset(name for name, _ in e["entities"]),
                "types": dict(e["entities"]),
                "int_bounds": dict(e.get("int_bounds", {})),
            }
            for e in self._planner_goal_specs()
        }

    def get_proposal_response_schema(self, max_intents: int, max_text_length: int) -> Dict[str, Any]:
        """
        Return the JSON schema sent to the provider for constrained decoding.

        Deliberately flat: goal is an enum and entities is the union of all planner entity keys,
        each optional, with no per-goal anyOf and no numeric bounds. Gemini documents 400 errors
        for schemas with many anyOf alternatives or numeric bounds. This schema only narrows what
        the provider generates; it is NOT trusted. parse_and_validate_proposal re-validates every
        field per goal (exact keys, types, bounds) and stays the authoritative check.
        """
        specs = self._planner_goal_specs()
        json_types = {str: "string", int: "integer"}
        entity_props: Dict[str, Dict[str, str]] = {}
        for e in specs:
            for name, t in e["entities"]:
                entity_props.setdefault(name, {"type": json_types[t]})
        return {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["PROPOSED", "CLARIFICATION_REQUIRED", "UNSUPPORTED"]},
                "clarification_message": {"type": "string", "maxLength": max_text_length},
                "intents": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": max_intents,
                    "items": {
                        "type": "object",
                        "properties": {
                            "goal": {"type": "string", "enum": [e["goal"] for e in specs]},
                            "entities": {
                                "type": "object",
                                "properties": entity_props,
                                "additionalProperties": False,
                            },
                        },
                        "required": ["goal", "entities"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["status"],
            "additionalProperties": False,
        }

    def get_intent_capability_table(self) -> MappingProxyType:
        """Return the authoritative IntentParser-to-ActionRegistry classification table."""
        return self.INTENT_CAPABILITY_MAP

    def classify_intent_goal(self, goal: Optional[str]) -> Dict[str, Any]:
        """Classify any intent goal into supported, system, unsupported_recognized, rejected_control, or unknown."""
        if not goal or not isinstance(goal, str) or not goal.strip():
            return {"goal": goal, "classification": "unknown", "action": None, "registered": False}

        goal_key = goal.strip().upper()
        entry = self.INTENT_CAPABILITY_MAP.get(goal_key)
        if entry is None:
            return {"goal": goal_key, "classification": "unregistered", "action": None, "registered": False}

        action_name = entry.get("action")
        is_reg = True
        if entry["classification"] == "supported" and action_name not in (None, "OpenTargetResolution"):
            is_reg = self.is_registered(action_name)

        return {
            "goal": goal_key,
            "classification": entry["classification"],
            "action": action_name,
            "registered": is_reg,
        }

    def validate_schema(self, name: str, parameters: Dict[str, Any]) -> Tuple[bool, str]:
        """Validate parameter existence against registered schema"""
        spec = self.get_spec(name)
        if not spec:
            return False, f"Action capability '{name}' is not registered in ActionRegistry."

        for param_name, param_type in spec.param_schema.items():
            if param_name not in parameters or parameters[param_name] is None or parameters[param_name] == "":
                return False, f"Missing required parameter '{param_name}' for action '{name}'."

        return True, "Schema validation successful."

    @staticmethod
    def _is_registry_unsafe_tab_or_placeholder(target: Any, is_app_close: bool = False) -> bool:
        """ActionRegistry independent check rejecting tab references and placeholder targets before instantiation."""
        if not isinstance(target, str):
            return True
        s = re.sub(r"\s+", " ", target.strip()).rstrip(".,;!? \t").lower().replace("\u2019", "'")
        if not s:
            return True
        if " - " not in s and re.search(r"\btabs?\b", s):
            owners = (
                r"(?:google\s+chrome|chrome|microsoft\s+edge|ms\s+edge|edge|mozilla\s+firefox|firefox|"
                r"brave\s+browser|brave|opera|safari|vivaldi|arc\s+browser|arc|comet\s+browser|browser|"
                r"(?:(?:this|that|the|my|active|current|focused|foreground|same)\s+)?windows?)"
            )
            mods = (
                r"(?:current|active|present|focused|previous|last|open|other|new|first|second|third|fourth|fifth|"
                r"\d+(?:st|nd|rd|th)|next|pinned|unpinned|incognito|private|duplicate|rightmost|leftmost|"
                r"main|primary|inactive|background|browser)"
            )
            cur = s
            prev = None
            while cur != prev:
                prev = cur
                cur = re.sub(r"(?:,\s*|\s+)(?:right\s+now|now|please|immediately|quickly|already|pls|plz)$", "", cur).strip(" ,.;!?\t")
                cur = re.sub(r"\s+(?:that|which)\s+(?:is|are|was|were)(?:\s+\w+){0,2}\s+(?:open|active|focused|selected|current|pinned|duplicated)$", "", cur).strip(" ,.;!?\t")
                cur = re.sub(r"\s+(?:(?:on|to|at|from)\s+(?:the\s+)?(?:left|right|far\s+left|far\s+right|front|back|end)|to\s+the\s+(?:left|right))$", "", cur).strip(" ,.;!?\t")
                cur = re.sub(rf"^(?:in|on|of|from|inside|for|within)\s+(?:the\s+|my\s+)?{owners}\s+(.+)$", r"\1", cur).strip()
                cur = re.sub(rf"\s+(?:in|on|of|from|inside|for|within)\s+(?:the\s+|my\s+)?{owners}$", "", cur).strip()
            if re.match(
                rf"^(?:(?:the|a|an|this|that|my|all|another|each|every)\s+)?(?:(?:the|my)\s+)?(?:{owners}(?:'s|s')?\s+)?"
                rf"(?:{mods}\s+){{0,3}}tabs?(?:\s+#?\d+)?$",
                cur,
            ):
                return True
        if is_app_close and s in {
            "it", "this", "that", "them", "these", "those", "window", "the window",
            "this window", "that window", "active window", "current window",
            "app", "the app", "application", "the application", "active app", "current app",
        }:
            return True
        return False

    def create_action(
        self,
        intent: Intent,
        app_resolver: Optional[AppResolver] = None,
        file_resolver: Optional[FileResolver] = None,
        web_resolver: Optional[WebResolver] = None,
        app_closer: Optional[AppCloser] = None,
        executor: Optional[Executor] = None,
        window_resolver: Optional[IWindowResolver] = None,
        approved_folders: Optional[ApprovedFolders] = None,
    ) -> List[Action]:
        """
        Instantiate concrete Action instances from structured Intent using registered specs.
        """
        if not intent:
            return []

        goal = intent.goal
        entities = intent.entities
        context = intent.context

        app_res = app_resolver or AppResolver()
        file_res = file_resolver or FileResolver()
        web_res = web_resolver or WebResolver()
        app_cls = app_closer
        exec_dep = executor

        intent_match_mode = "title" if getattr(intent, "match_mode", "process") == "title" else "process"

        if goal == "OPEN_APP":
            app_name = entities.get("target_app") or entities.get("target") or ""
            return [AppLaunchAction(app_name=app_name, app_resolver=app_res, executor=exec_dep, app_closer=app_cls,
                                    folder=entities.get("folder"), file_resolver=file_res)]

        elif goal == "OPEN_FILE":
            path_ref = entities.get("path_ref") or entities.get("target") or ""
            return [FileOpenAction(path_ref=path_ref, file_resolver=file_res, executor=exec_dep)]

        elif goal == "OPEN_WEBSITE":
            website_ref = entities.get("website") or entities.get("target") or ""
            return [WebOpenAction(website_ref=website_ref, web_resolver=web_res, app_resolver=app_res, executor=exec_dep)]

        elif goal == "OPEN_IN_BROWSER":
            website_ref = entities.get("website") or ""
            browser_name = entities.get("browser")
            return [WebOpenAction(website_ref=website_ref, browser_name=browser_name, web_resolver=web_res, app_resolver=app_res, executor=exec_dep)]

        elif goal == "WEB_SEARCH":
            return [WebSearchAction(entities.get("query") or "", entities.get("engine"), web_resolver=web_res,
                                    app_resolver=app_res, executor=exec_dep)]

        elif goal == "CREATE_NEW_FILE":
            target_app = entities.get("target_app") or context.get("app") or "notepad"
            return [CreateFilePrepareAction(target_app=target_app, app_resolver=app_res, executor=exec_dep, app_closer=app_cls)]

        elif goal in ["CLOSE_APP", "CLOSE"]:
            raw_app = entities.get("target_app") or entities.get("target")
            if self._is_registry_unsafe_tab_or_placeholder(raw_app, is_app_close=True):
                return []
            ok_app, _ = validate_app_close_target(raw_app, closer=app_cls)
            if not ok_app:
                return []
            app_name = raw_app.strip()
            return [AppCloseAction(app_name=app_name, app_closer=app_cls)]

        elif goal == "CLOSE_TAB":
            return []

        elif goal == "CREATE_FOLDER":
            return [FolderCreateAction(entities.get("path") or "", approved_folders)]

        elif goal in ("MOVE_FILE", "COPY_FILE"):
            transfer = FileMoveAction if goal == "MOVE_FILE" else FileCopyAction
            return [transfer(entities.get("source") or "", entities.get("destination_folder") or "", approved_folders)]

        elif goal == "RENAME_FILE":
            return [FileRenameAction(entities.get("source") or "", entities.get("new_name") or "", approved_folders)]

        elif goal == "OPEN_TARGET":
            target = entities.get("target") or ""
            if app_res.is_known_app_or_browser(target):
                return [AppLaunchAction(app_name=target, app_resolver=app_res, executor=exec_dep, app_closer=app_cls)]

            t_lower = target.lower()
            if any(t_lower.startswith(p) for p in ["http://", "https://", "www."]) or any(tld in t_lower for tld in [".com", ".org", ".net"]):
                return [WebOpenAction(website_ref=target, web_resolver=web_res, app_resolver=app_res, executor=exec_dep)]

            if file_res.resolve(target):
                return [FileOpenAction(path_ref=target, file_resolver=file_res, executor=exec_dep)]

            results = file_res.search_by_name(target)
            if results:
                if len(results) == 1:
                    top_match_path = results[0][0]
                    return [FileOpenAction(path_ref=top_match_path, file_resolver=file_res, executor=exec_dep)]
                return [FileOpenAction(path_ref=target, file_resolver=file_res, executor=exec_dep)]

            return [AppLaunchAction(app_name=target, app_resolver=app_res, executor=exec_dep, app_closer=app_cls)]

        elif goal in ["FOCUS_WINDOW", "SWITCH_TO_WINDOW", "ACTIVATE_WINDOW"]:
            target = entities.get("target") or entities.get("target_app") or ""
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowFocusAction(target=target, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal == "MINIMIZE_WINDOW":
            target = entities.get("target") or entities.get("target_app") or ""
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowMinimizeAction(target=target, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal == "MINIMIZE":
            target = (entities.get("target") or entities.get("target_app") or "").strip()
            if not target:
                # Bare MINIMIZE terminal intent has no registered executable capability
                return []
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowMinimizeAction(target=target, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal == "MAXIMIZE_WINDOW":
            target = entities.get("target") or entities.get("target_app") or ""
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowMaximizeAction(target=target, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal == "MAXIMIZE":
            target = (entities.get("target") or entities.get("target_app") or "").strip()
            if not target:
                # Bare MAXIMIZE terminal intent has no registered executable capability
                return []
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowMaximizeAction(target=target, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal in ["SAVE_FILE", "NEW_TAB", "COPY", "PASTE", "UNDO", "REDO", "NEGATED", "UNKNOWN"]:
            return []

        elif goal in ["RESTORE_WINDOW", "RESTORE"]:
            target = entities.get("target") or entities.get("target_app") or ""
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowRestoreAction(target=target, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal in ["CLOSE_WINDOW", "WINDOW_CLOSE"]:
            target = entities.get("target") or entities.get("target_app") or ""
            fg_id = getattr(intent, "_foreground_binding", None)
            if self._is_registry_unsafe_tab_or_placeholder(target, is_app_close=False):
                return []
            if fg_id is not None:
                ok_fg, _ = validate_foreground_identity_object(fg_id)
                if not ok_fg:
                    return []
            ok_win, _ = validate_window_close_target(target, fg_id)
            if not ok_win:
                return []
            return [WindowCloseAction(target=target, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal in ["MOVE_WINDOW", "WINDOW_MOVE"]:
            target = entities.get("target") or entities.get("target_app") or ""
            x = entities.get("x")
            y = entities.get("y")
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowMoveAction(target=target, x=x, y=y, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        elif goal in ["RESIZE_WINDOW", "WINDOW_RESIZE"]:
            target = entities.get("target") or entities.get("target_app") or ""
            width = entities.get("width")
            height = entities.get("height")
            fg_id = getattr(intent, "_foreground_binding", None)
            return [WindowResizeAction(target=target, width=width, height=height, window_resolver=window_resolver, foreground_identity=fg_id, match_mode=intent_match_mode)]

        return []
