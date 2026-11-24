"""
ARC Execution Engine - Milestone 1B
Executes Action Plans, enforces safety risk policies, orchestrates Observer & Verifier, records ExecutionTrace, and produces ExecutionResult.
"""

from typing import List, Dict, Any, Optional
from models import (
    Plan, ExecutionResult, ExecutionStatus, FailureCategory,
    RiskLevel, VerificationResult
)
from observer import Observer
from verifier import Verifier
from trace_logger import TraceLogger


class ExecutionEngine:
    """Orchestrates plan execution, safety enforcement, state verification, and lifecycle tracing"""

    def __init__(self, observer: Optional[Observer] = None, verifier: Optional[Verifier] = None, trace_logger: Optional[TraceLogger] = None):
        self.observer = observer or Observer()
        self.verifier = verifier or Verifier()
        self.trace_logger = trace_logger or TraceLogger()

    def execute_plan(self, plan: Plan) -> ExecutionResult:
        """
        Execute an Action Plan, verify expected states, capture traces, and return ExecutionResult.
        
        Args:
            plan: Validated Plan object
            
        Returns:
            ExecutionResult containing execution status, verification outcomes, and trace_id
        """
        raw_cmd = plan.intent.raw_command if plan and plan.intent else ""
        intent_goal = plan.intent.goal if plan and plan.intent else None
        action_names = [a.name for a in plan.actions] if plan and plan.actions else []
        
        # Start lifecycle trace
        trace = self.trace_logger.start_trace(raw_cmd, intent_goal, action_names)

        if not plan:
            self.trace_logger.end_trace(trace.execution_id, ExecutionStatus.FAILED, FailureCategory.UNKNOWN)
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message="No plan provided to ExecutionEngine.",
                failure_category=FailureCategory.UNKNOWN,
                error="NullPlan",
                trace_id=trace.execution_id
            )

        if not plan.is_valid:
            # Determine if plan validation failed due to safety or parameters
            val_err = plan.validation_error or "Plan validation failed."
            if "disabled in development mode" in val_err.lower() or "safety" in val_err.lower():
                status = ExecutionStatus.BLOCKED
                category = FailureCategory.SAFETY_BLOCKED
            else:
                status = ExecutionStatus.FAILED
                category = FailureCategory.ACTION_VALIDATION_FAILED

            self.trace_logger.end_trace(trace.execution_id, status, category)
            return ExecutionResult(
                status=status,
                message=val_err,
                failure_category=category,
                error=val_err,
                trace_id=trace.execution_id
            )

        if not plan.actions:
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

        action_results: List[Dict[str, Any]] = []
        observations: List[Dict[str, Any]] = []
        verification_results: List[VerificationResult] = []

        for action in plan.actions:
            # Pre-execution validation check
            valid, val_msg = action.validate()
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

            # Safety Risk Level Policy Check
            if action.risk_level == RiskLevel.HIGH and "disabled in development mode" in val_msg.lower():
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

            # Execute action
            exec_success, exec_msg, exec_data = action.execute()
            action_results.append({
                "action": action.name,
                "success": exec_success,
                "message": exec_msg,
                "data": exec_data
            })

            if not exec_success:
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

            # Get ExpectedState, observe telemetry, and verify invariants
            expected_state = action.get_expected_state()
            obs_data = self.observer.observe_state(expected_state)
            observations.append({
                "action": action.name,
                "telemetry": obs_data
            })

            ver_result = self.verifier.verify(expected_state, obs_data, action.name)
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
                    msg = f"{exec_msg} Launch initiated, but verification could not reliably determine process state."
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
