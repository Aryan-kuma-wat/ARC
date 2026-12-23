from typing import Optional, List, Union
from models import Intent, Plan
from actions import Action
from action_registry import ActionRegistry
from window_resolver import IWindowResolver
from app_resolver import AppResolver
from file_access import ApprovedFolders
from file_resolver import FileResolver
from web_resolver import WebResolver
from app_closer import AppCloser
from executor import Executor


class Planner:
    """Converts structured Intent instances into validated Action Plans"""

    def __init__(
        self,
        app_resolver: Optional[AppResolver] = None,
        file_resolver: Optional[FileResolver] = None,
        web_resolver: Optional[WebResolver] = None,
        action_registry: Optional[ActionRegistry] = None,
        executor: Optional[Executor] = None,
        app_closer: Optional[AppCloser] = None,
        window_resolver: Optional[IWindowResolver] = None,
        approved_folders: Optional[ApprovedFolders] = None,
    ):
        self.app_resolver = app_resolver or AppResolver()
        self.file_resolver = file_resolver or FileResolver()
        self.web_resolver = web_resolver or WebResolver()
        self.action_registry = action_registry or ActionRegistry()
        self.executor = executor
        self.app_closer = app_closer
        self.window_resolver = window_resolver
        self.approved_folders = approved_folders if approved_folders is not None else ApprovedFolders()

    def create_plan(self, intent: Union[Intent, List[Intent]]) -> Plan:
        """
        Create a validated Plan from a single Intent or sequence of Intent objects.
        
        Args:
            intent: Single Intent instance or List of Intent instances
            
        Returns:
            Plan instance containing sequence of Actions and validation status
        """
        if isinstance(intent, list):
            intents = intent
        else:
            intents = [intent] if intent else []

        if not intents or any(not i or i.goal == "UNKNOWN" for i in intents):
            primary = intents[0] if intents and intents[0] else Intent(goal="UNKNOWN")
            plan = Plan(intent=primary)
            plan.is_valid = False
            plan.validation_error = "Unknown or empty intent."
            return plan

        primary_intent = intents[0]
        plan = Plan(intent=primary_intent)
        actions: List[Action] = []

        window_goals = {
            "FOCUS_WINDOW", "SWITCH_TO_WINDOW", "ACTIVATE_WINDOW",
            "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW", "RESTORE_WINDOW", "RESTORE",
            "CLOSE_WINDOW", "WINDOW_CLOSE", "MOVE_WINDOW", "WINDOW_MOVE",
            "RESIZE_WINDOW", "WINDOW_RESIZE",
        }
        for i in intents:
            g_upper = str(getattr(i, "goal", "") or "").upper()
            if g_upper == "CLOSE_TAB":
                plan.is_valid = False
                plan.validation_error = (
                    "Unsupported action goal 'CLOSE_TAB'. ARC cannot address or close individual browser tabs."
                )
                return plan
            if g_upper in window_goals and self.window_resolver is None:
                plan.is_valid = False
                plan.validation_error = (
                    f"Window resolution is unavailable (no window resolver configured) for action '{g_upper}'."
                )
                return plan
            mapped_actions = self.action_registry.create_action(
                i,
                app_resolver=self.app_resolver,
                file_resolver=self.file_resolver,
                web_resolver=self.web_resolver,
                app_closer=self.app_closer,
                executor=self.executor,
                window_resolver=self.window_resolver,
                approved_folders=self.approved_folders,
            )
            if not mapped_actions and g_upper not in {"ACTIVATE", "EXIT"}:
                plan.is_valid = False
                if g_upper in {"CLOSE", "CLOSE_APP", "CLOSE_WINDOW", "WINDOW_CLOSE"}:
                    plan.validation_error = (
                        "Missing close target: please specify which application or window to close."
                    )
                else:
                    plan.validation_error = (
                        f"Unsupported action goal '{g_upper}'. No executable action could be planned."
                    )
                return plan
            actions.extend(mapped_actions)

        plan.actions = actions

        # Precondition validation on created actions
        for action in actions:
            valid, msg = action.validate()
            if not valid:
                plan.is_valid = False
                plan.validation_error = msg
                break

        return plan
