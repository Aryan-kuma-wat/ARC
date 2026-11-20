"""
ARC Engine - Milestone 1A
Manages state, orchestrates Intent parsing, Planning, and Execution via ExecutionEngine.
"""

import os
import time
from typing import Optional, Tuple, List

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
from reasoner import MockReasoner
from plan_validator import PlanValidator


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
    
    def __init__(self):
        self.state = self.STATE_INACTIVE
        self.intent_parser = IntentParser()
        self.app_resolver = AppResolver()
        self.file_resolver = FileResolver()
        self.web_resolver = WebResolver()
        self.executor = Executor()
        self.app_closer = AppCloser()
        
        self.action_registry = ActionRegistry()
        self.reasoner = MockReasoner()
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

    def get_last_trace(self):
        """Retrieve the most recent execution trace"""
        return self.execution_engine.trace_logger.get_last_trace()

    def get_trace_history(self):
        """Retrieve full in-memory execution trace history"""
        return self.execution_engine.trace_logger.get_history()

    def process_command(self, command: str) -> str:
        """
        Process a user command through the Intent -> Plan -> Execution pipeline
        
        Args:
            command: User input string (may be chained)
            
        Returns:
            Human-readable response message from ExecutionResult
        """
        # Parse command into action chain
        actions = ChainParser.parse_chain(command)
        
        # Single action
        if len(actions) == 1:
            return self._execute_single_action(actions[0])
        
        # Multi-action chain
        return self._execute_action_chain(actions)

    def _is_direct_command(self, intent: Intent) -> bool:
        """Determine if intent is a direct recognized command or requires reasoning"""
        if not intent or intent.goal == "UNKNOWN":
            return False
        if intent.goal == "OPEN_TARGET":
            target = intent.entities.get("target", "").strip().lower()
            if not target or target in ["file", "document", "a file", "some file"]:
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
            if not path_ref or path_ref in ["file", "document", "the file", "that file"]:
                return False
            if self.file_resolver.resolve(path_ref):
                return True
            return False
        return True

    def process_command_to_result(self, command: str) -> ExecutionResult:
        """
        Process command and return raw ExecutionResult object
        """
        intent = self.intent_parser.parse(command)

        # Fast-Path vs Reasoner check
        if self._is_direct_command(intent):
            intents_to_plan = [intent]
        else:
            req = ReasoningRequest(raw_command=command, context=self.context_store.get_context())
            proposal = self.reasoner.propose(req)
            if proposal.status in [ProposalStatus.CLARIFICATION_REQUIRED, ProposalStatus.UNSUPPORTED, ProposalStatus.INVALID]:
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=proposal.clarification_message or "Reasoning proposal stopped execution.",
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

    def _preflight_check_action(self, action_cmd: str) -> Tuple[bool, str]:
        """
        Statically validate an action command in a chain before execution begins.
        Returns (is_valid, error_message).
        Legitimate context-dependent references are permitted to pass preflight.
        """
        intent = self.intent_parser.parse(action_cmd)
        if not intent:
            return False, "Failed to parse command."

        goal = intent.goal
        if goal in [IntentParser.INTENT_ACTIVATE, IntentParser.INTENT_EXIT]:
            return True, ""

        # Safety freeze check: Close actions are disabled in development mode
        is_controller_mode = os.environ.get('ANTIGRAVITY_AGENT') is not None or self.controller_mode
        if is_controller_mode and goal in [IntentParser.INTENT_CLOSE, IntentParser.INTENT_CLOSE_APP, IntentParser.INTENT_CLOSE_TAB]:
            return False, "Close actions are disabled in development mode."

        # Check for contextual references
        target_entity = (
            intent.entities.get("target")
            or intent.entities.get("target_app")
            or intent.entities.get("path_ref")
            or intent.entities.get("website")
        )
        if target_entity and self.context_resolver._is_contextual_reference(target_entity):
            # Legitimate context-dependent reference: allow to pass preflight
            return True, ""

        # If target_entity is empty and goal is a close action (e.g. bare "close")
        if not target_entity and goal in [IntentParser.INTENT_CLOSE, IntentParser.INTENT_CLOSE_APP, IntentParser.INTENT_CLOSE_TAB]:
            if is_controller_mode:
                return False, "Close actions are disabled in development mode."
            # In normal mode, bare close refers to context (active_app), allow preflight
            return True, ""

        # Direct command preflight validation
        if self._is_direct_command(intent):
            plan = self.planner.create_plan([intent])
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
            if not is_valid:
                return False, val_msg
            return True, ""

        # Non-direct command: check reasoner proposal
        req = ReasoningRequest(raw_command=action_cmd, context=self.context_store.get_context())
        proposal = self.reasoner.propose(req)
        if proposal.status in [ProposalStatus.UNSUPPORTED, ProposalStatus.INVALID]:
            return False, proposal.clarification_message or "Unsupported or invalid request."

        if proposal.status == ProposalStatus.PROPOSED:
            plan = self.planner.create_plan(proposal.proposed_intents)
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
            if not is_valid:
                return False, val_msg
            return True, ""

        if proposal.status == ProposalStatus.CLARIFICATION_REQUIRED:
            return False, proposal.clarification_message or "Clarification required."

        return True, ""

    def _execute_single_action_structured(self, command: str) -> StepExecutionResult:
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

        # Fast-Path vs Reasoner Check
        if self._is_direct_command(intent):
            intents_to_plan = [intent]
        else:
            req = ReasoningRequest(raw_command=command, context=self.context_store.get_context())
            proposal = self.reasoner.propose(req)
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
        return self._execute_single_action_structured(command).message

    def _execute_action_chain(self, actions: list) -> str:
        """Execute multiple actions sequentially with step feedback"""
        total_actions = len(actions)

        # Whole-chain static preflight before executing any step
        for i, action_cmd in enumerate(actions, 1):
            is_valid, err_msg = self._preflight_check_action(action_cmd)
            if not is_valid:
                results = [(action_cmd, err_msg)]
                return self._format_partial_failure(results, total_actions, failed_step_index=i)

        self._chain_context = ExecutionContext()

        try:
            results = []

            for i, action_cmd in enumerate(actions, 1):
                step_msg = f"[Step {i}/{total_actions}] {action_cmd}"
                print(step_msg)

                intent = self.intent_parser.parse(action_cmd)
                step_res = self._execute_single_action_structured(action_cmd)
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
