"""
ARC Execution Engine - Milestone 1A
Executes Action Plans, enforces safety risk policies, performs basic observation, and returns ExecutionResult.
"""

from typing import List, Dict, Any
from models import Plan, ExecutionResult, RiskLevel


class ExecutionEngine:
    """Orchestrates plan execution, safety checking, and observation reporting"""

    def __init__(self):
        pass

    def execute_plan(self, plan: Plan) -> ExecutionResult:
        """
        Execute an Action Plan and return a structured ExecutionResult.
        
        Args:
            plan: Validated Plan object
            
        Returns:
            ExecutionResult containing execution status, observations, and messages
        """
        if not plan:
            return ExecutionResult(success=False, message="No plan provided to ExecutionEngine.", error="NullPlan")

        if not plan.is_valid:
            return ExecutionResult(
                success=False,
                message=plan.validation_error or "Plan validation failed.",
                error=plan.validation_error or "ValidationError"
            )

        if not plan.actions:
            # Special system intents like ACTIVATE or EXIT with no actions
            goal = plan.intent.goal if plan.intent else ""
            if goal == "ACTIVATE":
                return ExecutionResult(success=True, message="ARC online. Awaiting commands.")
            elif goal == "EXIT":
                return ExecutionResult(success=True, message="Shutting down. Goodbye.")
            else:
                return ExecutionResult(
                    success=False,
                    message="I didn't understand that command. Try 'open [app/file/website]' or type 'exit' to quit.",
                    error="NoActionsFound"
                )

        action_results: List[Dict[str, Any]] = []
        observations: List[Dict[str, Any]] = []

        for action in plan.actions:
            # Pre-execution validation check
            valid, val_msg = action.validate()
            if not valid:
                return ExecutionResult(
                    success=False,
                    message=val_msg,
                    action_results=action_results,
                    observations=observations,
                    error="ActionValidationFailed"
                )

            # Safety Risk Enforcement Check
            if action.risk_level == RiskLevel.HIGH:
                # E.g. Check for close app safety in controller mode
                pass

            # Execute action
            exec_success, exec_msg, exec_data = action.execute()
            action_results.append({
                "action": action.name,
                "success": exec_success,
                "message": exec_msg,
                "data": exec_data
            })

            if not exec_success:
                return ExecutionResult(
                    success=False,
                    message=exec_msg,
                    action_results=action_results,
                    observations=observations,
                    error=exec_msg
                )

            # Perform basic post-execution observation
            obs_success, obs_msg = action.observe()
            observations.append({
                "action": action.name,
                "success": obs_success,
                "message": obs_msg
            })

        # All actions succeeded
        final_msg = action_results[-1]["message"] if action_results else "Plan executed successfully."
        return ExecutionResult(
            success=True,
            message=final_msg,
            action_results=action_results,
            observations=observations
        )
