"""
ARC Engine - Milestone 1A
Manages state, orchestrates Intent parsing, Planning, and Execution via ExecutionEngine.
"""

import copy
import json
import os
import time
from typing import Optional, Tuple, List, Dict, Any

from intent_parser import IntentParser
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver
from executor import Executor
from chain_parser import ChainParser
from app_closer import AppCloser
from planner import Planner
from execution_engine import ExecutionEngine
from models import (
    Intent, Plan, ExecutionResult, ResolutionStatus, ProposalStatus,
    ReasoningRequest, ReasoningProposal, ExecutionStatus, FailureCategory,
    StepExecutionResult
)
from context_store import ContextStore
from context_resolver import ContextResolver
from action_registry import ActionRegistry
from reasoner import BaseReasoner, MockReasoner
from gemini_reasoner import GeminiReasoner
from reasoning_transport import ReasoningTransport, MockTransport, TransportError, TransportTimeoutError
from plan_validator import PlanValidator


class DefaultEngineTransport(MockTransport):
    """
    Default mock transport providing standard canned offline responses for ARC test goals.
    Allows ARC to run end-to-end offline without live external provider dependencies.
    """

    def send(self, payload: Dict[str, Any]) -> str:
        # Record an immutable snapshot via deep copy
        self.recorded_payloads.append(copy.deepcopy(payload))

        if self.error_to_raise is not None:
            raise self.error_to_raise

        if self.responses:
            return self.responses.pop(0)

        user_goal = payload.get("user_goal", "").strip().lower()

        # Predefined offline goal responses matching ARC canonical goals
        if user_goal in ["prepare dev environment", "setup workspace", "prepare project for demonstration"]:
            return json.dumps({
                "status": "PROPOSED",
                "reasoning_summary": "Decomposed project setup goal into app launch intents.",
                "intents": [
                    {"goal": "OPEN_APP", "entities": {"target_app": "notepad"}},
                    {"goal": "OPEN_APP", "entities": {"target_app": "calc"}}
                ]
            })

        if user_goal in ["fly drone", "drive car", "cook dinner"]:
            return json.dumps({
                "status": "UNSUPPORTED",
                "clarification_message": "ARC does not support the requested capability."
            })

        if user_goal in ["invalid request", "malformed payload"]:
            return json.dumps({
                "status": "INVALID",
                "clarification_message": "Invalid or malformed request proposal."
            })

        if self.default_response:
            return self.default_response

        # Default fallback for unmapped abstract goals
        return json.dumps({
            "status": "UNSUPPORTED",
            "clarification_message": f"I didn't understand '{user_goal}'. Try 'open [app/file/website]' or type 'exit' to quit."
        })


class ExecutionContext:
    """Temporary context for command chain execution"""
    
    def __init__(self):
        self.last_opened_app: Optional[str] = None
        self.last_opened_browser: Optional[str] = None
        self.last_opened_app_name: Optional[str] = None
    
    def reset(self):
        """Clear all context"""
        self.last_opened_app = None
        self.last_opened_browser = None
        self.last_opened_app_name = None


class ArcEngine:
    """Main ARC engine orchestrating Intent -> Plan -> Execution pipeline"""
    
    STATE_INACTIVE = "INACTIVE"
    STATE_ACTIVE = "ACTIVE"
    
    def __init__(self, reasoner: Optional[BaseReasoner] = None):
        self.state = self.STATE_INACTIVE
        self.intent_parser = IntentParser()
        self.app_resolver = AppResolver()
        self.file_resolver = FileResolver()
        self.web_resolver = WebResolver()
        self.executor = Executor()
        self.app_closer = AppCloser()
        
        self.action_registry = ActionRegistry()
        if reasoner is not None:
            self.reasoner = reasoner
        else:
            self.reasoner = GeminiReasoner(
                transport=DefaultEngineTransport(),
                action_registry=self.action_registry
            )
        self.plan_validator = PlanValidator(action_registry=self.action_registry)

        self.planner = Planner(
            app_resolver=self.app_resolver,
            file_resolver=self.file_resolver,
            web_resolver=self.web_resolver,
            action_registry=self.action_registry
        )
        self.execution_engine = ExecutionEngine()
        self.context_store = ContextStore()
        self.context_resolver = ContextResolver()
        
        # CONTROLLER MODE DETECTION (SAFETY FREEZE)
        self.controller_mode = os.environ.get('ANTIGRAVITY_AGENT') is not None

        # Request-scoped temporary handoff for reasoning proposals and preflight failures
        self._request_proposals: Optional[Dict[int, ReasoningProposal]] = None
        self._request_failures: Optional[Dict[int, StepExecutionResult]] = None

    def get_last_trace(self):
        """Retrieve the most recent execution trace"""
        return self.execution_engine.trace_logger.get_last_trace()

    def get_trace_history(self):
        """Retrieve full in-memory execution trace history"""
        return self.execution_engine.trace_logger.get_history()

    def _safe_propose(self, raw_command: str) -> Tuple[Optional[ReasoningProposal], Optional[StepExecutionResult]]:
        """
        Invoke reasoner with typed exception mapping.
        Returns (proposal, failure_step_result).
        Catches TransportTimeoutError -> FailureCategory.TIMEOUT.
        Catches TransportError -> FailureCategory.REASONING_FAILED.
        Does NOT catch broad Exception so programmer errors raise naturally.
        """
        req = ReasoningRequest(raw_command=raw_command, context=self.context_store.get_context())
        try:
            proposal = self.reasoner.propose(req)
            return proposal, None
        except TransportTimeoutError as exc:
            err_res = StepExecutionResult(
                message=f"Reasoning request timed out: {exc}",
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.TIMEOUT,
                proposal_status=None
            )
            return None, err_res
        except TransportError as exc:
            err_res = StepExecutionResult(
                message=f"Reasoning transport failure: {exc}",
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.REASONING_FAILED,
                proposal_status=None
            )
            return None, err_res

    def _is_missing_required_entity(self, intent: Intent) -> bool:
        """
        Check if intent is a direct open command missing a concrete target.
        E.g. 'open file', 'open document', 'open a file', 'open some file'.
        """
        if not intent or intent.goal == "UNKNOWN":
            return False

        target = (
            intent.entities.get("target", "")
            or intent.entities.get("path_ref", "")
            or intent.entities.get("target_app", "")
        ).strip().lower()

        if intent.goal in [IntentParser.INTENT_OPEN_TARGET, IntentParser.INTENT_OPEN_FILE]:
            if not target or target in [
                "file", "document", "a file", "some file", "the file", "that file", "a document", "some document"
            ]:
                return True

        if intent.goal in [IntentParser.INTENT_OPEN_TARGET, IntentParser.INTENT_OPEN_APP]:
            if target in ["app", "an app", "application", "some app"]:
                return True

        return False

    def _get_missing_entity_clarification(self, intent: Intent) -> str:
        """Return user-facing clarification message for missing required entity."""
        target = (
            intent.entities.get("target", "")
            or intent.entities.get("path_ref", "")
            or intent.entities.get("target_app", "")
        ).strip().lower()
        if target in ["app", "an app", "application", "some app"]:
            return "Which app would you like to open? Please specify the application name."
        return "Which file would you like to open? Please specify the file name or path."

    def _is_direct_command(self, intent: Intent) -> bool:
        """Determine if intent is a direct recognized command or requires reasoning"""
        if not intent or intent.goal == "UNKNOWN":
            return False
        if self._is_missing_required_entity(intent):
            return False

        # Contextual pronoun reference (e.g. "open it", "close it")
        target_entity = (
            intent.entities.get("target")
            or intent.entities.get("target_app")
            or intent.entities.get("path_ref")
            or intent.entities.get("website")
        )
        if target_entity and self.context_resolver._is_contextual_reference(target_entity):
            return True

        if intent.goal == "OPEN_TARGET":
            target = intent.entities.get("target", "").strip().lower()
            if not target:
                return False
            if self.app_resolver.is_known_app_or_browser(target):
                return True
            if self._looks_like_website(target):
                return True
            if self.file_resolver.resolve(target):
                return True
            return False
        if intent.goal == "OPEN_FILE":
            path_ref = intent.entities.get("path_ref", "").strip()
            if not path_ref:
                return False
            if self.file_resolver.resolve(path_ref):
                return True
            return False
        return True

    def process_command(self, command: str) -> str:
        """
        Process a user command through the Intent -> Plan -> Execution pipeline

        Args:
            command: User input string (may be chained)

        Returns:
            Human-readable response message from ExecutionResult
        """
        is_outermost = (self._request_proposals is None)
        if is_outermost:
            self._request_proposals = {}
            self._request_failures = {}
        try:
            # Parse command into action chain
            actions = ChainParser.parse_chain(command)

            # Single action
            if len(actions) == 1:
                return self._execute_single_action(actions[0])

            # Multi-action chain
            return self._execute_action_chain(actions)
        finally:
            if is_outermost:
                self._request_proposals = None
                self._request_failures = None

    def process_command_to_result(self, command: str) -> ExecutionResult:
        """
        Process command and return raw ExecutionResult object
        """
        is_outermost = (self._request_proposals is None)
        if is_outermost:
            self._request_proposals = {}
            self._request_failures = {}
        try:
            intent = self.intent_parser.parse(command)

            # Safety freeze check for close actions in development mode
            is_controller_mode = os.environ.get('ANTIGRAVITY_AGENT') is not None or self.controller_mode
            if is_controller_mode and intent and intent.goal in [
                IntentParser.INTENT_CLOSE, IntentParser.INTENT_CLOSE_APP, IntentParser.INTENT_CLOSE_TAB
            ]:
                return ExecutionResult(
                    status=ExecutionStatus.BLOCKED,
                    message="Close actions are disabled in development mode.",
                    failure_category=FailureCategory.SAFETY_BLOCKED
                )

            # Missing required entity check (intercept BEFORE reasoner)
            if self._is_missing_required_entity(intent):
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=self._get_missing_entity_clarification(intent),
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                )

            # Fast-Path vs Reasoner check
            if self._is_direct_command(intent):
                intents_to_plan = [intent]
            else:
                proposal, failure_res = self._safe_propose(command)
                if failure_res is not None:
                    return ExecutionResult(
                        status=failure_res.execution_status or ExecutionStatus.FAILED,
                        message=failure_res.message,
                        failure_category=failure_res.failure_category
                    )
                if proposal is None or proposal.status in [
                    ProposalStatus.CLARIFICATION_REQUIRED,
                    ProposalStatus.UNSUPPORTED,
                    ProposalStatus.INVALID
                ]:
                    msg = proposal.clarification_message if proposal else "Reasoning proposal stopped execution."
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=msg or "Reasoning proposal stopped execution.",
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                    )
                intents_to_plan = proposal.proposed_intents

            # Resolve context for each intent
            resolved_intents = []
            for i_obj in intents_to_plan:
                r_intent, res_result = self.context_resolver.resolve(i_obj, self.context_store.get_context())
                if res_result.status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]:
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=res_result.clarification_message,
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                    )
                resolved_intents.append(r_intent)

            plan = self.planner.create_plan(resolved_intents)
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
            if not is_valid:
                return ExecutionResult(
                    status=val_status or ExecutionStatus.FAILED,
                    message=val_msg,
                    failure_category=val_cat or FailureCategory.ACTION_VALIDATION_FAILED
                )

            result = self.execution_engine.execute_plan(plan)
            if resolved_intents:
                self.context_store.update_from_execution(result, resolved_intents[0])
            return result
        finally:
            if is_outermost:
                self._request_proposals = None
                self._request_failures = None

    def _preflight_check_action(self, action_cmd: str, step_index: int = 1) -> Tuple[bool, str]:
        """
        Statically validate an action command in a chain before execution begins.
        Returns (is_valid, error_message).
        Legitimate context-dependent references are permitted to pass preflight.
        Stores generated reasoning proposal in self._request_proposals[step_index] on success.
        """
        intent = self.intent_parser.parse(action_cmd)
        if not intent:
            return False, "Failed to parse command."

        goal = intent.goal
        if goal in [IntentParser.INTENT_ACTIVATE, IntentParser.INTENT_EXIT]:
            return True, ""

        # Check for contextual references (legitimate context-dependent references pass preflight)
        target_entity = (
            intent.entities.get("target")
            or intent.entities.get("target_app")
            or intent.entities.get("path_ref")
            or intent.entities.get("website")
        )
        if target_entity and self.context_resolver._is_contextual_reference(target_entity):
            return True, ""

        # Safety freeze check: Close actions are disabled in development mode
        is_controller_mode = os.environ.get('ANTIGRAVITY_AGENT') is not None or self.controller_mode
        if is_controller_mode and goal in [IntentParser.INTENT_CLOSE, IntentParser.INTENT_CLOSE_APP, IntentParser.INTENT_CLOSE_TAB]:
            return False, "Close actions are disabled in development mode."

        # If target_entity is empty and goal is a close action (e.g. bare "close")
        if not target_entity and goal in [IntentParser.INTENT_CLOSE, IntentParser.INTENT_CLOSE_APP, IntentParser.INTENT_CLOSE_TAB]:
            # In normal mode, bare close refers to context (active_app), allow preflight
            return True, ""

        # Missing required entity check (intercept BEFORE reasoner)
        if self._is_missing_required_entity(intent):
            return False, self._get_missing_entity_clarification(intent)

        # Direct command preflight validation
        if self._is_direct_command(intent):
            plan = self.planner.create_plan([intent])
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
            if not is_valid:
                return False, val_msg
            return True, ""

        # Non-direct command: check reasoner proposal with safe error handling
        proposal, failure_res = self._safe_propose(action_cmd)
        if failure_res is not None:
            if self._request_failures is not None:
                self._request_failures[step_index] = failure_res
            return False, failure_res.message

        if proposal is None:
            return False, "Reasoning proposal generation failed."

        if proposal.status in [ProposalStatus.UNSUPPORTED, ProposalStatus.INVALID]:
            if self._request_proposals is not None:
                self._request_proposals[step_index] = proposal
            return False, proposal.clarification_message or "Unsupported or invalid request."

        if proposal.status == ProposalStatus.CLARIFICATION_REQUIRED:
            if self._request_proposals is not None:
                self._request_proposals[step_index] = proposal
            return False, proposal.clarification_message or "Clarification required."

        if proposal.status == ProposalStatus.PROPOSED:
            plan = self.planner.create_plan(proposal.proposed_intents)
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
            if not is_valid:
                return False, val_msg
            if self._request_proposals is not None:
                self._request_proposals[step_index] = proposal
            return True, ""

        return True, ""

    def _execute_single_action_structured(self, command: str, step_index: int = 1) -> StepExecutionResult:
        """Execute a single action returning structured StepExecutionResult"""
        intent = self.intent_parser.parse(command)
        goal = intent.goal

        # Handle activation
        if goal == IntentParser.INTENT_ACTIVATE:
            if self.state == self.STATE_INACTIVE:
                self.state = self.STATE_ACTIVE
                return StepExecutionResult(
                    message="ARC online. Awaiting commands.",
                    success=True,
                    execution_status=ExecutionStatus.SUCCESS
                )
            else:
                return StepExecutionResult(
                    message="ARC is already active.",
                    success=True,
                    execution_status=ExecutionStatus.SUCCESS
                )

        # Handle exit
        if goal == IntentParser.INTENT_EXIT:
            if self.state == self.STATE_ACTIVE:
                self.state = self.STATE_INACTIVE
                return StepExecutionResult(
                    message="Shutting down. Goodbye.",
                    success=True,
                    execution_status=ExecutionStatus.SUCCESS
                )
            else:
                return StepExecutionResult(
                    message="ARC is not active. Type 'start' to activate.",
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                )

        # Require activation for other commands
        if self.state == self.STATE_INACTIVE:
            return StepExecutionResult(
                message="ARC is offline. Type 'start' to activate.",
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED
            )

        # Missing required entity check (intercept BEFORE reasoner)
        if self._is_missing_required_entity(intent):
            return StepExecutionResult(
                message=self._get_missing_entity_clarification(intent),
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                proposal_status=None
            )

        # Fast-Path vs Reasoner Check
        if self._is_direct_command(intent):
            intents_to_plan = [intent]
        else:
            # Check for failure recorded during preflight
            if self._request_failures is not None and step_index in self._request_failures:
                return self._request_failures[step_index]

            # Invariant: Must consume preflight proposal. Never regenerate.
            if self._request_proposals is not None and step_index in self._request_proposals:
                proposal = self._request_proposals[step_index]
            else:
                return StepExecutionResult(
                    message="No preflighted reasoning proposal available.",
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.REASONING_FAILED,
                    proposal_status=None
                )

            if proposal.status in [ProposalStatus.CLARIFICATION_REQUIRED, ProposalStatus.UNSUPPORTED, ProposalStatus.INVALID]:
                return StepExecutionResult(
                    message=proposal.clarification_message or "Unable to process request.",
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    proposal_status=proposal.status
                )
            intents_to_plan = proposal.proposed_intents

        # Resolve context references for all intents
        resolved_intents = []
        for i_obj in intents_to_plan:
            r_intent, res_result = self.context_resolver.resolve(i_obj, self.context_store.get_context())
            if res_result.status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]:
                return StepExecutionResult(
                    message=res_result.clarification_message or "Context resolution required.",
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    resolution_status=res_result.status
                )
            resolved_intents.append(r_intent)

        if not resolved_intents:
            return StepExecutionResult(
                message="I didn't understand that command. Try 'open [app/file/website]' or type 'exit' to quit.",
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED
            )

        primary_intent = resolved_intents[0]
        entity = (
            primary_intent.entities.get("target")
            or primary_intent.entities.get("target_app")
            or primary_intent.entities.get("path_ref")
            or primary_intent.entities.get("website")
        )

        # Check if user is selecting from a previous list
        if hasattr(self, 'pending_selection') and self.pending_selection:
            if entity and entity.isdigit():
                sel_msg = self._handle_selection(int(entity))
                return StepExecutionResult(message=sel_msg, success=True, execution_status=ExecutionStatus.SUCCESS)
            elif command.isdigit():
                sel_msg = self._handle_selection(int(command))
                return StepExecutionResult(message=sel_msg, success=True, execution_status=ExecutionStatus.SUCCESS)

        # Create plan and validate whole sequence preflight
        plan = self.planner.create_plan(resolved_intents)
        is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
        if not is_valid:
            return StepExecutionResult(
                message=val_msg,
                success=False,
                execution_status=val_status or ExecutionStatus.FAILED,
                failure_category=val_cat or FailureCategory.ACTION_VALIDATION_FAILED
            )

        # Check for multiple file search matches during planning for ambiguous targets
        if primary_intent.goal == IntentParser.INTENT_OPEN_TARGET and entity:
            if not self.app_resolver.is_known_app_or_browser(entity) and not self._looks_like_website(entity) and not self.file_resolver.resolve(entity):
                search_results = self.file_resolver.search_by_name(entity)
                if search_results and len(search_results) > 1:
                    sel_prompt = self._present_selection(search_results, entity)
                    return StepExecutionResult(message=sel_prompt, success=True, execution_status=ExecutionStatus.SUCCESS)

        result = self.execution_engine.execute_plan(plan)
        self.context_store.update_from_execution(result, primary_intent)
        return StepExecutionResult(
            message=result.message,
            success=result.success,
            execution_status=result.status,
            failure_category=result.failure_category,
            resolution_status=ResolutionStatus.RESOLVED
        )

    def _execute_single_action(self, command: str) -> str:
        """Execute a single action via Intent -> Plan -> Action pipeline"""
        is_outermost = (self._request_proposals is None)
        if is_outermost:
            self._request_proposals = {}
            self._request_failures = {}
        try:
            intent = self.intent_parser.parse(command)
            goal = intent.goal if intent else None
            # If ARC is offline and command is not activation or exit, reject early
            if self.state == self.STATE_INACTIVE and goal not in [IntentParser.INTENT_ACTIVATE, IntentParser.INTENT_EXIT]:
                return "ARC is offline. Type 'start' to activate."

            # Preflight single command
            is_valid, err_msg = self._preflight_check_action(command, step_index=1)
            if not is_valid:
                return err_msg
            return self._execute_single_action_structured(command, step_index=1).message
        finally:
            if is_outermost:
                self._request_proposals = None
                self._request_failures = None

    def _execute_action_chain(self, actions: list) -> str:
        """Execute multiple actions sequentially with step feedback"""
        total_actions = len(actions)

        is_outermost = (self._request_proposals is None)
        if is_outermost:
            self._request_proposals = {}
            self._request_failures = {}

        try:
            # Whole-chain static preflight before executing any step
            for i, action_cmd in enumerate(actions, 1):
                is_valid, err_msg = self._preflight_check_action(action_cmd, step_index=i)
                if not is_valid:
                    results = [(action_cmd, err_msg)]
                    return self._format_partial_failure(results, total_actions, failed_step_index=i)

            self._chain_context = ExecutionContext()

            results = []

            for i, action_cmd in enumerate(actions, 1):
                step_msg = f"[Step {i}/{total_actions}] {action_cmd}"
                print(step_msg)

                intent = self.intent_parser.parse(action_cmd)
                step_res = self._execute_single_action_structured(action_cmd, step_index=i)
                result_msg = step_res.message
                results.append((action_cmd, result_msg))

                # Structured check: halt on AMBIGUOUS, UNAVAILABLE, FAILED, BLOCKED, NOT_VERIFIED
                if (
                    step_res.resolution_status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]
                    or step_res.execution_status in [ExecutionStatus.FAILED, ExecutionStatus.BLOCKED, ExecutionStatus.NOT_VERIFIED]
                    or not step_res.success
                ):
                    return self._format_partial_failure(results, total_actions)

                # Terminal intent check
                if self._is_terminal_intent(intent.goal):
                    return self._format_chain_success(results)

                if i < total_actions:
                    time.sleep(0.5)

            return self._format_chain_success(results)

        finally:
            self._chain_context = None
            if is_outermost:
                self._request_proposals = None
                self._request_failures = None

    def _format_chain_success(self, results: list) -> str:
        total = len(results)
        return f"\n[SUCCESS] Completed {total} action{'s' if total > 1 else ''} successfully"

    def _format_partial_failure(self, results: list, total: int, failed_step_index: Optional[int] = None) -> str:
        completed = len(results) - 1 if failed_step_index is None else 0
        failed_action, failed_msg = results[-1]
        step_num = failed_step_index if failed_step_index is not None else len(results)
        summary = f"\n[WARNING] Chain stopped at step {step_num} of {total}\n"
        summary += f"Completed: {completed} action{'s' if completed != 1 else ''}\n"
        summary += f"Failed: {failed_action}\n"
        summary += f"Reason: {failed_msg}"
        return summary

    def _looks_like_website(self, target: str) -> bool:
        t_lower = target.lower()
        return any(t_lower.startswith(p) for p in ['http://', 'https://', 'www.']) or any(tld in t_lower for tld in ['.com', '.org', '.net'])

    def _present_selection(self, results, target: str) -> str:
        self.pending_selection = results
        response = f"Found {len(results)} matches for '{target}':\n\n"
        for i, (path, is_exact, is_folder) in enumerate(results[:10], 1):
            item_type = "[Folder]" if is_folder else "[File]  "
            match_type = "(exact)" if is_exact else "(partial)"
            response += f"  [{i}] {item_type} {path} {match_type}\n"
        if len(results) > 10:
            response += f"\n  ... and {len(results) - 10} more matches\n"
        response += "\nType the number to open, or type a new command."
        return response

    def _handle_selection(self, selection: int) -> str:
        if not hasattr(self, 'pending_selection') or not self.pending_selection:
            return "No active selection. Please search for a file or folder first."
        if selection < 1 or selection > len(self.pending_selection):
            return f"Invalid selection. Please choose a number between 1 and {len(self.pending_selection)}."
        
        path, is_exact, is_folder = self.pending_selection[selection - 1]
        self.pending_selection = None
        
        success, message = self.executor.execute_file(path)
        if success:
            item_type = "folder" if is_folder else "file"
            return f"Opening {item_type} '{os.path.basename(path)}'..."
        else:
            return f"Error opening: {message}"

    def _is_terminal_intent(self, goal: str) -> bool:
        terminal_intents = [
            IntentParser.INTENT_CREATE_NEW_FILE,
            IntentParser.INTENT_SAVE_FILE,
            IntentParser.INTENT_CLOSE,
            IntentParser.INTENT_CLOSE_APP,
            IntentParser.INTENT_MINIMIZE,
            IntentParser.INTENT_MAXIMIZE,
            IntentParser.INTENT_NEW_TAB,
            IntentParser.INTENT_CLOSE_TAB,
            IntentParser.INTENT_COPY,
            IntentParser.INTENT_PASTE,
            IntentParser.INTENT_UNDO,
            IntentParser.INTENT_REDO,
        ]
        return goal in terminal_intents

    def is_active(self) -> bool:
        return self.state == self.STATE_ACTIVE

    def should_exit(self) -> bool:
        return self.state == self.STATE_INACTIVE and hasattr(self, '_exit_requested')

    def request_exit(self):
        self._exit_requested = True
