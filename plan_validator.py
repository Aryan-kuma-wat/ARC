"""
ARC Plan Validator Component - Milestone 2A
Performs static, whole-sequence preflight validation across all proposed plan actions before execution.
"""

import os
from typing import Tuple, Optional
from models import Plan, ExecutionStatus, FailureCategory, RiskLevel
from action_registry import ActionRegistry


class PlanValidator:
    """Preflight static validator enforcing whole-sequence action integrity and safety policies"""

    def __init__(self, action_registry: Optional[ActionRegistry] = None):
        self.action_registry = action_registry or ActionRegistry()

    def validate_plan(self, plan: Plan) -> Tuple[bool, str, Optional[ExecutionStatus], Optional[FailureCategory]]:
        """
        Validate every action in a proposed sequence upfront before step 1 executes.

        Args:
            plan: Proposed Plan instance

        Returns:
            Tuple of (is_valid, validation_message, status, failure_category)
        """
        if not plan:
            return False, "Null or empty plan provided.", ExecutionStatus.FAILED, FailureCategory.UNKNOWN

        if not plan.is_valid:
            err = plan.validation_error or "Plan validation failed."
            if "disabled in development mode" in err.lower() or "safety" in err.lower():
                return False, err, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED
            return False, err, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED

        if not plan.actions:
            return True, "Empty action list.", None, None

        for action in plan.actions:
            # 1. ActionRegistry Capability & Metadata Integrity Check
            if not self.action_registry.is_registered(action.name):
                msg = f"Action capability '{action.name}' is not registered in ActionRegistry."
                plan.is_valid = False
                plan.validation_error = msg
                return False, msg, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED

            spec = self.action_registry.get_spec(action.name)
            meta_ok, meta_err = self.action_registry.validate_spec_metadata(spec)
            if not meta_ok:
                msg = f"Action capability '{action.name}' has invalid metadata: {meta_err}"
                plan.is_valid = False
                plan.validation_error = msg
                return False, msg, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED

            # 2. Schema Parameter Check
            schema_valid, schema_msg = self.action_registry.validate_schema(action.name, action.parameters)
            if not schema_valid:
                plan.is_valid = False
                plan.validation_error = schema_msg
                return False, schema_msg, ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED

            # 3. Action Precondition & Parameter Validation
            valid, val_msg = action.validate()
            if not valid:
                if "disabled in development mode" in val_msg.lower() or "safety" in val_msg.lower():
                    status = ExecutionStatus.BLOCKED
                    category = FailureCategory.SAFETY_BLOCKED
                else:
                    status = ExecutionStatus.FAILED
                    category = FailureCategory.ACTION_VALIDATION_FAILED

                plan.is_valid = False
                plan.validation_error = val_msg
                return False, val_msg, status, category

            # 4. Static Safety Freeze & Destructive Policy Check (M5D.27 authoritative metadata)
            is_destructive_or_close = (
                action.risk_level == RiskLevel.HIGH
                or self.action_registry.is_close_action(action.name)
                or self.action_registry.is_destructive_action(action.name)
                or (spec is not None and (spec.is_destructive or spec.required_permission == "close"))
            )
            if is_destructive_or_close and os.environ.get('ANTIGRAVITY_AGENT') is not None:
                msg = "Close actions are disabled in development mode."
                plan.is_valid = False
                plan.validation_error = msg
                return False, msg, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED

        return True, "Plan preflight validation passed.", None, None
