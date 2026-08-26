"""
ARC Planner Component - Milestone 1A
Transforms structured Intent objects into validated Plan instances containing Action sequences.
"""

from typing import Optional
from models import Intent, Plan
from actions import (
    Action, AppLaunchAction, FileOpenAction, WebOpenAction,
    AppCloseAction, CreateFilePrepareAction
)
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver


class Planner:
    """Converts structured Intent instances into validated Action Plans"""

    def __init__(self, app_resolver: Optional[AppResolver] = None, file_resolver: Optional[FileResolver] = None, web_resolver: Optional[WebResolver] = None):
        self.app_resolver = app_resolver or AppResolver()
        self.file_resolver = file_resolver or FileResolver()
        self.web_resolver = web_resolver or WebResolver()

    def create_plan(self, intent: Intent) -> Plan:
        """
        Create a validated Plan from a structured Intent object.
        
        Args:
            intent: Structured Intent instance
            
        Returns:
            Plan instance containing sequence of Actions and validation status
        """
        plan = Plan(intent=intent)
        
        if not intent or intent.goal == "UNKNOWN":
            plan.is_valid = False
            plan.validation_error = "Unknown or empty intent."
            return plan

        actions = self._map_intent_to_actions(intent)
        plan.actions = actions

        # Validate actions in plan
        for action in actions:
            valid, msg = action.validate()
            if not valid:
                plan.is_valid = False
                plan.validation_error = msg
                break

        return plan

    def _map_intent_to_actions(self, intent: Intent) -> list:
        """Map intent goal and entities to concrete Action objects"""
        goal = intent.goal
        entities = intent.entities
        context = intent.context

        # 1. Application launch
        if goal == "OPEN_APP":
            app_name = entities.get("target_app") or entities.get("target") or ""
            return [AppLaunchAction(app_name=app_name, app_resolver=self.app_resolver)]

        # 2. File or folder opening
        if goal == "OPEN_FILE":
            path_ref = entities.get("path_ref") or entities.get("target") or ""
            return [FileOpenAction(path_ref=path_ref, file_resolver=self.file_resolver)]

        # 3. Website navigation
        if goal == "OPEN_WEBSITE":
            website_ref = entities.get("website") or entities.get("target") or ""
            return [WebOpenAction(website_ref=website_ref, web_resolver=self.web_resolver, app_resolver=self.app_resolver)]

        # 4. Direct browser specification ("open youtube in edge")
        if goal == "OPEN_IN_BROWSER":
            website_ref = entities.get("website") or ""
            browser_name = entities.get("browser")
            return [WebOpenAction(website_ref=website_ref, browser_name=browser_name, web_resolver=self.web_resolver, app_resolver=self.app_resolver)]

        # 5. Create new file / prepare application
        if goal == "CREATE_NEW_FILE":
            target_app = entities.get("target_app") or context.get("app")
            if target_app:
                return [CreateFilePrepareAction(target_app=target_app, app_resolver=self.app_resolver)]
            # If no target app specified, return generic app launch or target action
            return [CreateFilePrepareAction(target_app="notepad", app_resolver=self.app_resolver)]

        # 6. Close application or window/tab
        if goal in ["CLOSE_APP", "CLOSE", "CLOSE_TAB"]:
            app_name = entities.get("target_app") or entities.get("target") or "active window"
            return [AppCloseAction(app_name=app_name)]

        # 7. Ambiguous OPEN_TARGET - resolve priority (App -> Website -> Path -> File search)
        if goal == "OPEN_TARGET":
            target = entities.get("target") or ""
            
            # Check if target is a known app or browser
            if self.app_resolver.is_known_app_or_browser(target):
                return [AppLaunchAction(app_name=target, app_resolver=self.app_resolver)]
            
            # Check if target looks like a website
            if any(target.lower().startswith(p) for p in ["http://", "https://", "www."]) or any(tld in target.lower() for tld in [".com", ".org", ".net"]):
                return [WebOpenAction(website_ref=target, web_resolver=self.web_resolver, app_resolver=self.app_resolver)]
            
            # Check file resolution
            if self.file_resolver.resolve(target):
                return [FileOpenAction(path_ref=target, file_resolver=self.file_resolver)]
            
            # Search by name fallback
            results = self.file_resolver.search_by_name(target)
            if results:
                top_match_path = results[0][0]
                return [FileOpenAction(path_ref=top_match_path, file_resolver=self.file_resolver)]
            
            # Fallback to AppLaunch attempt
            return [AppLaunchAction(app_name=target, app_resolver=self.app_resolver)]

        # Return empty list if no action mapped
        return []
