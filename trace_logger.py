"""
ARC Trace Logger Component - Milestone 1B
Manages decoupled in-memory execution traces for execution lifecycle tracking.
"""

import uuid
import time
from typing import Dict, Any, List, Optional
from models import ExecutionTrace, ExecutionStatus, FailureCategory, VerificationResult


class TraceLogger:
    """Manages in-memory creation, step recording, and retrieval of ExecutionTrace instances"""

    def __init__(self, max_history: int = 100):
        self.max_history = max_history
        self._traces: Dict[str, ExecutionTrace] = {}
        self._history_order: List[str] = []

    def start_trace(self, raw_command: str, intent_goal: Optional[str] = None, plan_action_names: Optional[List[str]] = None) -> ExecutionTrace:
        """
        Create and record a new ExecutionTrace with a unique UUID.
        
        Args:
            raw_command: Raw user command string
            intent_goal: Parsed intent goal string
            plan_action_names: List of action names in plan
            
        Returns:
            New ExecutionTrace instance
        """
        execution_id = f"trace-{uuid.uuid4().hex[:8]}"
        trace = ExecutionTrace(
            execution_id=execution_id,
            raw_command=raw_command,
            intent_goal=intent_goal,
            plan_action_names=plan_action_names or [],
            start_time=time.time(),
            status=ExecutionStatus.NOT_VERIFIED
        )
        
        self._traces[execution_id] = trace
        self._history_order.append(execution_id)
        
        # Enforce in-memory history cap
        if len(self._history_order) > self.max_history:
            oldest_id = self._history_order.pop(0)
            self._traces.pop(oldest_id, None)
            
        return trace

    def record_no_dispatch(
        self,
        raw_command: str,
        message: str,
        status: Optional[ExecutionStatus] = None,
        failure_category: Optional[FailureCategory] = None,
    ) -> ExecutionTrace:
        """
        M7.1: record a command that finished without reaching ExecutionEngine.execute_plan (rejected or
        handled earlier). ``dispatched`` is False, there are no steps, and ``status`` is the outcome the
        caller reported when it has one (the string entry point has none, so it is None).
        """
        trace = self.start_trace(raw_command if isinstance(raw_command, str) else "", None, [])
        trace.dispatched = False
        trace.outcome_message = message if isinstance(message, str) else None
        trace.end_time = trace.start_time
        # Unknown outcome (string entry point) is stored as None, never as a guessed status.
        trace.status = status if isinstance(status, ExecutionStatus) else None
        trace.failure_category = failure_category if isinstance(failure_category, FailureCategory) else None
        return trace

    def record_chain(
        self,
        raw_command: str,
        planned_commands: List[str],
        step_log: List[Dict[str, Any]],
        status: Optional[ExecutionStatus],
        failure_category: Optional[FailureCategory] = None,
    ) -> ExecutionTrace:
        """
        M8: summary trace for a chain that reached execution. Lists every planned step: executed ones with
        their status and the engine traces they created, the rest as not run (status None).
        """
        trace = self.start_trace(raw_command if isinstance(raw_command, str) else "", "CHAIN",
                                 [str(c) for c in planned_commands])
        steps: List[Dict[str, Any]] = []
        for n, command in enumerate(planned_commands, 1):
            entry = next((s for s in step_log if s.get("index") == n), None)
            if entry is None:
                steps.append({"index": n, "command": str(command), "status": None, "category": None,
                              "dispatched": False, "trace_ids": []})
            else:
                steps.append({
                    "index": n,
                    "command": str(command),
                    "status": entry.get("status") if isinstance(entry.get("status"), ExecutionStatus) else None,
                    "category": entry.get("category") if isinstance(entry.get("category"), FailureCategory) else None,
                    "dispatched": bool(entry.get("dispatched")),
                    "trace_ids": [str(t) for t in entry.get("trace_ids") or []],
                })
        trace.chain_steps = steps
        trace.end_time = time.time()
        trace.status = status if isinstance(status, ExecutionStatus) else None
        trace.failure_category = failure_category if isinstance(failure_category, FailureCategory) else None
        return trace

    def record_step(self, execution_id: str, action_name: str, action_data: Dict[str, Any], verification: Optional[VerificationResult] = None):
        """Append step trace telemetry and verification outcome to an active trace"""
        trace = self._traces.get(execution_id)
        if not trace:
            return

        trace.action_traces.append({
            "action": action_name,
            "timestamp": time.time(),
            "data": action_data
        })
        
        if verification:
            trace.verification_results.append(verification)

    def end_trace(self, execution_id: str, status: ExecutionStatus, failure_category: Optional[FailureCategory] = None) -> Optional[ExecutionTrace]:
        """Finalize an active trace with end timestamp and final ExecutionStatus"""
        trace = self._traces.get(execution_id)
        if not trace:
            return None

        trace.end_time = time.time()
        trace.status = status
        trace.failure_category = failure_category
        return trace

    def get_trace(self, execution_id: str) -> Optional[ExecutionTrace]:
        """Retrieve trace by ID"""
        return self._traces.get(execution_id)

    def get_history(self) -> List[ExecutionTrace]:
        """Retrieve all in-memory traces in execution order"""
        return [self._traces[tid] for tid in self._history_order if tid in self._traces]

    def get_last_trace(self) -> Optional[ExecutionTrace]:
        """Retrieve the most recent execution trace"""
        if self._history_order:
            return self._traces.get(self._history_order[-1])
        return None
