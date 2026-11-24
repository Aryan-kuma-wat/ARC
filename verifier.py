"""
ARC Verifier Component - Milestone 1B
Evaluates raw ObservationData telemetry against ExpectedState to produce VerificationResult.
"""

from typing import Dict, Any, Optional
from models import ExpectedState, VerificationResult, ExecutionStatus, FailureCategory


class Verifier:
    """Evaluates raw ObservationData against ExpectedState invariants"""

    def verify(self, expected_state: Optional[ExpectedState], observation_data: Dict[str, Any], action_name: str) -> VerificationResult:
        """
        Compare expected_state against observation_data to produce a VerificationResult.
        
        Args:
            expected_state: Expected invariants after action execution
            observation_data: Raw telemetry gathered by Observer
            action_name: Name of the action being verified
            
        Returns:
            VerificationResult instance
        """
        if not expected_state:
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.NOT_VERIFIED,
                category=FailureCategory.UNKNOWN,
                details="No expected state provided for verification.",
                telemetry_available=False
            )

        telemetry_available = observation_data.get("telemetry_available", True)
        if not telemetry_available:
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.NOT_VERIFIED,
                category=FailureCategory.OBSERVATION_FAILED,
                details="Observation telemetry unavailable or unsupported on this OS.",
                telemetry_available=False,
                unmatched_conditions=["telemetry_query_failed"]
            )

        matched_conditions = []
        unmatched_conditions = []

        # 1. Process invariant verification
        if expected_state.process_name:
            proc_running = observation_data.get("process_running")
            if expected_state.expect_process_running:
                if proc_running is True:
                    matched_conditions.append(f"Process '{expected_state.process_name}' is running")
                else:
                    unmatched_conditions.append(f"Process '{expected_state.process_name}' is NOT running")
            else:
                if proc_running is False:
                    matched_conditions.append(f"Process '{expected_state.process_name}' is terminated")
                else:
                    unmatched_conditions.append(f"Process '{expected_state.process_name}' is still running")

        # 2. File path invariant verification
        if expected_state.file_path:
            file_exists = observation_data.get("file_exists")
            if file_exists is True:
                matched_conditions.append(f"Target path '{expected_state.file_path}' exists")
            else:
                unmatched_conditions.append(f"Target path '{expected_state.file_path}' does NOT exist")

        # Check if process verification was unsupported/uncertain (no process name and no file path)
        if not expected_state.process_name and not expected_state.file_path:
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.NOT_VERIFIED,
                category=FailureCategory.OBSERVATION_FAILED,
                details=expected_state.description or f"Process verification unsupported or uncertain for {action_name}.",
                telemetry_available=False
            )

        # Evaluate conditions
        if unmatched_conditions:
            # Verification failed or timed out
            category = FailureCategory.VERIFICATION_FAILED
            if expected_state.file_path and observation_data.get("file_exists") is False:
                category = FailureCategory.FILE_NOT_FOUND
            elif expected_state.process_name and observation_data.get("process_running") is False:
                if observation_data.get("timed_out"):
                    category = FailureCategory.TIMEOUT
                else:
                    category = FailureCategory.APP_NOT_FOUND

            if category == FailureCategory.TIMEOUT:
                details = f"Verification timed out for {action_name}: Process '{expected_state.process_name}' did not appear within observation settlement window."
            else:
                details = f"Verification failed for {action_name}: {', '.join(unmatched_conditions)}"

            return VerificationResult(
                verified=False,
                status=ExecutionStatus.FAILED,
                category=category,
                details=details,
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=unmatched_conditions
            )

        # Check if state represents intermediate preparation (PARTIAL)
        if expected_state.is_intermediate:
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.PARTIAL,
                category=None,
                details=expected_state.description or "Intermediate state verified. Full outcome incomplete.",
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[]
            )

        # Full verification match (SUCCESS)
        return VerificationResult(
            verified=True,
            status=ExecutionStatus.SUCCESS,
            category=None,
            details=expected_state.description or f"Verified expected state for {action_name}.",
            telemetry_available=True,
            matched_conditions=matched_conditions,
            unmatched_conditions=[]
        )
