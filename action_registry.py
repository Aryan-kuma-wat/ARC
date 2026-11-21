"""
ARC Action Capability Registry - Milestone 2A
Single source of truth for action registration, metadata, parameter schemas, and instantiation.
"""

from typing import Dict, Any, List, Optional, Tuple
from models import ActionSpec, RiskLevel, Intent
from actions import (
    Action, AppLaunchAction, FileOpenAction, WebOpenAction,
    AppCloseAction, CreateFilePrepareAction
)
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver
from app_closer import AppCloser


class ActionRegistry:
    """Authoritative registry for supported ARC action capabilities"""

    def __init__(self):
        self._specs: Dict[str, ActionSpec] = {}
        self._register_defaults()

    def _register_defaults(self):
        """Register standard ARC Milestone 1A/1B/1C action capabilities"""
        self.register_action(ActionSpec(
            name="AppLaunch",
            action_class=AppLaunchAction,
            param_schema={"app_name": str},
            risk_level=RiskLevel.LOW
        ))

        self.register_action(ActionSpec(
            name="FileOpen",
            action_class=FileOpenAction,
            param_schema={"path_ref": str},
            risk_level=RiskLevel.LOW
        ))

        self.register_action(ActionSpec(
            name="WebOpen",
            action_class=WebOpenAction,
            param_schema={"website_ref": str},
            risk_level=RiskLevel.LOW
        ))

        self.register_action(ActionSpec(
            name="AppClose",
            action_class=AppCloseAction,
            param_schema={"app_name": str},
            risk_level=RiskLevel.HIGH
        ))

        self.register_action(ActionSpec(
            name="CreateFilePrepare",
            action_class=CreateFilePrepareAction,
            param_schema={"target_app": str},
            risk_level=RiskLevel.LOW
        ))

    def register_action(self, spec: ActionSpec):
        """Register a new action capability specification"""
        self._specs[spec.name] = spec

    def is_registered(self, name: str) -> bool:
        """Check if action name is registered"""
        return name in self._specs

    def get_spec(self, name: str) -> Optional[ActionSpec]:
        """Retrieve ActionSpec for an action name"""
        return self._specs.get(name)

    def get_supported_actions(self) -> List[ActionSpec]:
        """Return list of all registered action specs"""
        return list(self._specs.values())

    def get_capability_descriptors(self) -> List[Dict[str, Any]]:
        """
        Return authoritative capability descriptors for reasoning prompt construction.
        Derived directly from registered actions in ActionRegistry.
        Excludes unregistered capabilities and deprecated/fallback goals.
        """
        descriptors = []
        if self.is_registered("AppLaunch"):
            descriptors.append({
                "goal": "OPEN_APP",
                "description": "Launch a desktop application by name.",
                "required_entities": ["target_app"]
            })
        if self.is_registered("FileOpen"):
            descriptors.append({
                "goal": "OPEN_FILE",
                "description": "Open a local file or document by path or filename.",
                "required_entities": ["path_ref"]
            })
        if self.is_registered("WebOpen"):
            descriptors.append({
                "goal": "OPEN_WEBSITE",
                "description": "Open a URL or web domain in the default browser.",
                "required_entities": ["website"]
            })
            descriptors.append({
                "goal": "OPEN_IN_BROWSER",
                "description": "Open a URL or web domain in a specific browser.",
                "required_entities": ["website", "browser"]
            })
        if self.is_registered("CreateFilePrepare"):
            descriptors.append({
                "goal": "CREATE_NEW_FILE",
                "description": "Prepare a new blank file in an editor application.",
                "required_entities": ["target_app"]
            })
        if self.is_registered("AppClose"):
            descriptors.append({
                "goal": "CLOSE_APP",
                "description": "Terminate or close a running application.",
                "required_entities": ["target_app"]
            })
        return descriptors

    def validate_schema(self, name: str, parameters: Dict[str, Any]) -> Tuple[bool, str]:
        """Validate parameter existence against registered schema"""
        spec = self.get_spec(name)
        if not spec:
            return False, f"Action capability '{name}' is not registered in ActionRegistry."

        for param_name, param_type in spec.param_schema.items():
            if param_name not in parameters or parameters[param_name] is None or parameters[param_name] == "":
                return False, f"Missing required parameter '{param_name}' for action '{name}'."

        return True, "Schema validation successful."

    def create_action(
        self,
        intent: Intent,
        app_resolver: Optional[AppResolver] = None,
        file_resolver: Optional[FileResolver] = None,
        web_resolver: Optional[WebResolver] = None,
        app_closer: Optional[AppCloser] = None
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
        app_cls = app_closer or AppCloser()

        if goal == "OPEN_APP":
            app_name = entities.get("target_app") or entities.get("target") or ""
            return [AppLaunchAction(app_name=app_name, app_resolver=app_res)]

        elif goal == "OPEN_FILE":
            path_ref = entities.get("path_ref") or entities.get("target") or ""
            return [FileOpenAction(path_ref=path_ref, file_resolver=file_res)]

        elif goal == "OPEN_WEBSITE":
            website_ref = entities.get("website") or entities.get("target") or ""
            return [WebOpenAction(website_ref=website_ref, web_resolver=web_res, app_resolver=app_res)]

        elif goal == "OPEN_IN_BROWSER":
            website_ref = entities.get("website") or ""
            browser_name = entities.get("browser")
            return [WebOpenAction(website_ref=website_ref, browser_name=browser_name, web_resolver=web_res, app_resolver=app_res)]

        elif goal == "CREATE_NEW_FILE":
            target_app = entities.get("target_app") or context.get("app") or "notepad"
            return [CreateFilePrepareAction(target_app=target_app, app_resolver=app_res)]

        elif goal in ["CLOSE_APP", "CLOSE", "CLOSE_TAB"]:
            app_name = entities.get("target_app") or entities.get("target") or "active window"
            return [AppCloseAction(app_name=app_name, app_closer=app_cls)]

        elif goal == "OPEN_TARGET":
            target = entities.get("target") or ""
            if app_res.is_known_app_or_browser(target):
                return [AppLaunchAction(app_name=target, app_resolver=app_res)]

            t_lower = target.lower()
            if any(t_lower.startswith(p) for p in ["http://", "https://", "www."]) or any(tld in t_lower for tld in [".com", ".org", ".net"]):
                return [WebOpenAction(website_ref=target, web_resolver=web_res, app_resolver=app_res)]

            if file_res.resolve(target):
                return [FileOpenAction(path_ref=target, file_resolver=file_res)]

            results = file_res.search_by_name(target)
            if results:
                top_match_path = results[0][0]
                return [FileOpenAction(path_ref=top_match_path, file_resolver=file_res)]

            return [AppLaunchAction(app_name=target, app_resolver=app_res)]

        return []
