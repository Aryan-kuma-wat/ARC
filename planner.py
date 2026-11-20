from typing import Optional, List, Union
from models import Intent, Plan
from actions import Action
from action_registry import ActionRegistry
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver


class Planner:
    """Converts structured Intent instances into validated Action Plans"""

    def __init__(
        self,
        app_resolver: Optional[AppResolver] = None,
        file_resolver: Optional[FileResolver] = None,
        web_resolver: Optional[WebResolver] = None,
        action_registry: Optional[ActionRegistry] = None
    ):
        self.app_resolver = app_resolver or AppResolver()
        self.file_resolver = file_resolver or FileResolver()
        self.web_resolver = web_resolver or WebResolver()
        self.action_registry = action_registry or ActionRegistry()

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

        for i in intents:
            mapped_actions = self.action_registry.create_action(
                i,
                app_resolver=self.app_resolver,
                file_resolver=self.file_resolver,
                web_resolver=self.web_resolver
            )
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
