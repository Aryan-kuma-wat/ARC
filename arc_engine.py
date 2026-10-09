"""
ARC Engine - Milestone 1A
Manages state, orchestrates Intent parsing, Planning, and Execution via ExecutionEngine.
"""

import os
import time
from typing import Optional

from intent_parser import IntentParser
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver
from executor import Executor
from chain_parser import ChainParser
from app_closer import AppCloser
from planner import Planner
from execution_engine import ExecutionEngine
from models import Intent, Plan, ExecutionResult, ResolutionStatus
from context_store import ContextStore
from context_resolver import ContextResolver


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
        
        self.planner = Planner(
            app_resolver=self.app_resolver,
            file_resolver=self.file_resolver,
            web_resolver=self.web_resolver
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

    def process_command_to_result(self, command: str) -> ExecutionResult:
        """
        Process command and return raw ExecutionResult object
        """
        from models import ExecutionStatus, FailureCategory
        intent = self.intent_parser.parse(command)
        intent, res_result = self.context_resolver.resolve(intent, self.context_store.get_context())
        if res_result.status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]:
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=res_result.clarification_message,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED
            )
        plan = self.planner.create_plan(intent)
        result = self.execution_engine.execute_plan(plan)
        self.context_store.update_from_execution(result, intent)
        return result

    def _execute_single_action(self, command: str) -> str:
        """Execute a single action via Intent -> Plan -> Action pipeline"""
        # Parse intent
        intent = self.intent_parser.parse(command)
        goal = intent.goal
        
        # Handle activation
        if goal == IntentParser.INTENT_ACTIVATE:
            if self.state == self.STATE_INACTIVE:
                self.state = self.STATE_ACTIVE
                return "ARC online. Awaiting commands."
            else:
                return "ARC is already active."
        
        # Handle exit
        if goal == IntentParser.INTENT_EXIT:
            if self.state == self.STATE_ACTIVE:
                self.state = self.STATE_INACTIVE
                return "Shutting down. Goodbye."
            else:
                return "ARC is not active. Type 'start' to activate."
        
        # Require activation for other commands
        if self.state == self.STATE_INACTIVE:
            return "ARC is offline. Type 'start' to activate."
        
        # Context reference resolution
        intent, res_result = self.context_resolver.resolve(intent, self.context_store.get_context())
        if res_result.status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]:
            return res_result.clarification_message

        entity = intent.entities.get("target") or intent.entities.get("target_app") or intent.entities.get("path_ref") or intent.entities.get("website")

        # Check if user is selecting from a previous list
        if hasattr(self, 'pending_selection') and self.pending_selection:
            if entity and entity.isdigit():
                return self._handle_selection(int(entity))
            elif command.isdigit():
                return self._handle_selection(int(command))
        
        # Create plan and execute via ExecutionEngine
        plan = self.planner.create_plan(intent)
        
        # Check for multiple file search matches during planning for ambiguous targets
        if intent.goal == IntentParser.INTENT_OPEN_TARGET and entity:
            if not self.app_resolver.is_known_app_or_browser(entity) and not self._looks_like_website(entity) and not self.file_resolver.resolve(entity):
                search_results = self.file_resolver.search_by_name(entity)
                if search_results and len(search_results) > 1:
                    return self._present_selection(search_results, entity)

        result = self.execution_engine.execute_plan(plan)
        self.context_store.update_from_execution(result, intent)
        return result.message

    def _execute_action_chain(self, actions: list) -> str:
        """Execute multiple actions sequentially with step feedback"""
        self._chain_context = ExecutionContext()
        
        try:
            results = []
            total_actions = len(actions)
            
            for i, action_cmd in enumerate(actions, 1):
                step_msg = f"[Step {i}/{total_actions}] {action_cmd}"
                print(step_msg)
                
                intent = self.intent_parser.parse(action_cmd)
                result_msg = self._execute_single_action(action_cmd)
                results.append((action_cmd, result_msg))
                
                # Check for failures
                if any(k in result_msg.lower() for k in ["failed", "error", "didn't understand", "not found"]):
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

    def _format_partial_failure(self, results: list, total: int) -> str:
        completed = len(results) - 1
        failed_action, failed_msg = results[-1]
        summary = f"\n[WARNING] Chain stopped at step {len(results)} of {total}\n"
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
