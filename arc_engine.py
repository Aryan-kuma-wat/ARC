"""
ARC Engine - Milestone 1A
Manages state, orchestrates Intent parsing, Planning, and Execution via ExecutionEngine.
"""

import copy
import json
import os
import re
import time
import urllib.parse
from typing import Optional, Sequence, Tuple, List, Dict, Any

from intent_parser import IntentParser
from app_resolver import AppResolver
from file_access import ApprovedFolders
from file_command_parser import FILE_GOALS, without_place_comma
from web_command_parser import SEARCH_GOALS
from file_resolver import FileResolver
from saved_sites import SavedSites
from web_resolver import WebResolver, ends_with_web_address
from executor import Executor
from chain_parser import ChainParser
from app_closer import AppCloser
from planner import Planner
from execution_engine import ExecutionEngine
from models import (
    Intent, Plan, ExecutionResult, ResolutionStatus, ProposalStatus,
    ReasoningRequest, ReasoningProposal, ExecutionStatus, FailureCategory,
    LastUsedWindow, StepExecutionResult, validate_foreground_identity_object, WindowDisplayState,
)
from context_store import ContextStore
from context_resolver import ContextResolver
from action_registry import ActionRegistry
from reasoner import BaseReasoner, MockReasoner
from gemini_reasoner import GeminiReasoner
from reasoning_transport import (
    ReasoningTransport,
    MockTransport,
    HttpTransport,
    MissingKeyError,
    TransportError,
    TransportTimeoutError,
)
from permission import PlanApprover, typed_open
from phrase_normalizer import PhraseNormalizer
from plan_validator import PlanValidator
from window_resolver import IWindowResolver, WindowResolverError, is_app_popup, is_starting_store_app
from offered_replies import MOST_WINDOWS, Offer, Reply, window_offer, yes_offer
from actions import (
    is_positional_or_relational_window_target,
    is_raw_numeric_window_target,
    AppCloseAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMaximizeAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    WindowRestoreAction,
    _resolve_process_name,
    is_tab_close_command,
    is_tab_reference_text,
)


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
    
    def __init__(
        self,
        reasoner: Optional[BaseReasoner] = None,
        live: bool = False,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        executor: Optional[Executor] = None,
        app_closer: Optional[AppCloser] = None,
        window_resolver: Optional[IWindowResolver] = None,
        use_real_windows_resolver: bool = False,
        authorized_window_actions: Optional[Any] = None,
        allow_focus: Optional[bool] = None,
        allow_minimize: Optional[bool] = None,
        allow_maximize: Optional[bool] = None,
        allow_restore: Optional[bool] = None,
        allow_close: Optional[bool] = None,
        allow_move: Optional[bool] = None,
        allow_resize: Optional[bool] = None,
        controller_mode: Optional[bool] = None,
        plan_approver: Optional[PlanApprover] = None,
        allow_files: Optional[bool] = None,
        approved_folders: Optional[ApprovedFolders] = None,
        saved_sites: Optional[SavedSites] = None,
    ):
        self.state = self.STATE_INACTIVE
        self._chain_context: Optional[ExecutionContext] = None  # set while the steps of a chain run
        self.live = live
        self.intent_parser = IntentParser()
        self.app_resolver = AppResolver()
        self.file_resolver = FileResolver()
        self.web_resolver = WebResolver(saved_sites=saved_sites)
        # M11: empty unless the caller passes the user's list. Commands and model output cannot change it.
        self.approved_folders = approved_folders if approved_folders is not None else ApprovedFolders()
        self.executor = executor or Executor()

        if window_resolver is not None:
            self.window_resolver = window_resolver
        elif use_real_windows_resolver:
            from windows_resolver import WindowsApiResolver
            self.window_resolver = WindowsApiResolver()
        else:
            self.window_resolver = None
        self.app_closer = app_closer or AppCloser(window_resolver=self.window_resolver)
        
        self.action_registry = ActionRegistry()
        if reasoner is not None:
            self.reasoner = reasoner
        elif live:
            self.reasoner = GeminiReasoner(
                live=True,
                api_key=api_key,
                model=model,
                action_registry=self.action_registry,
            )
        else:
            self.reasoner = GeminiReasoner(
                transport=DefaultEngineTransport(),
                action_registry=self.action_registry,
            )
        self.plan_validator = PlanValidator(action_registry=self.action_registry)

        self.planner = Planner(
            app_resolver=self.app_resolver,
            file_resolver=self.file_resolver,
            web_resolver=self.web_resolver,
            action_registry=self.action_registry,
            executor=self.executor,
            app_closer=self.app_closer,
            window_resolver=self.window_resolver,
            approved_folders=self.approved_folders,
        )
        # CONTROLLER MODE DETECTION (SAFETY FREEZE): Single authoritative state on ExecutionEngine
        env_freeze = os.environ.get('ANTIGRAVITY_AGENT') is not None
        init_controller_mode = env_freeze or (bool(controller_mode) if controller_mode is not None else False)

        self.execution_engine = ExecutionEngine(
            window_resolver=self.window_resolver,
            action_registry=self.action_registry,
            authorized_window_actions=authorized_window_actions,
            allow_focus=allow_focus,
            allow_minimize=allow_minimize,
            allow_maximize=allow_maximize,
            allow_restore=allow_restore,
            allow_close=allow_close,
            allow_move=allow_move,
            allow_resize=allow_resize,
            controller_mode=init_controller_mode,
            plan_approver=plan_approver,
            allow_files=allow_files,
            approved_folders=self.approved_folders,
        )
        self.context_store = ContextStore()
        self.context_resolver = ContextResolver()

        # The line the user typed, before any rewriting, while process_command runs it
        self._typed_line: Optional[str] = None

        # M39: what the next line may answer, and the reply that is being run
        self._offer: Optional[Offer] = None
        self._reply: Optional[Reply] = None

        # Request-scoped temporary handoff for reasoning proposals and preflight failures
        self._request_proposals: Optional[Dict[int, ReasoningProposal]] = None
        self._request_failures: Optional[Dict[int, StepExecutionResult]] = None

    @property
    def controller_mode(self) -> bool:
        """Authoritative controller-mode state shared directly with ExecutionEngine."""
        return bool(self.execution_engine.controller_mode)

    @controller_mode.setter
    def controller_mode(self, value: bool) -> None:
        self.execution_engine.controller_mode = bool(value)

    def get_last_trace(self):
        """Retrieve the most recent execution trace"""
        return self.execution_engine.trace_logger.get_last_trace()

    def get_trace_history(self):
        """Retrieve full in-memory execution trace history"""
        return self.execution_engine.trace_logger.get_history()

    @property
    def is_live_mode(self) -> bool:
        """Return True if the engine's active reasoner asks a real model, online or on this computer."""
        transport = getattr(self.reasoner, "transport", None)
        return isinstance(transport, HttpTransport)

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
            if isinstance(exc, MissingKeyError):
                message = ("ARC's fixed rules don't know this request, and ARC can't ask Gemini because "
                           "GEMINI_API_KEY is missing or empty. Type 'help' for what works without one.")
            else:
                message = f"Reasoning transport failure: {exc}"
            err_res = StepExecutionResult(
                message=message,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.REASONING_FAILED,
                proposal_status=None
            )
            return None, err_res

    def _is_missing_required_entity(self, intent: Intent) -> bool:
        """
        Check if intent is a direct open or close command missing a concrete target.
        E.g. 'open file', 'close', 'shut down', 'stop'.
        """
        if not intent or intent.goal == "UNKNOWN":
            return False

        target = (
            intent.entities.get("target", "")
            or intent.entities.get("path_ref", "")
            or intent.entities.get("target_app", "")
        ).strip().lower()

        if intent.goal in [
            IntentParser.INTENT_CLOSE,
            IntentParser.INTENT_CLOSE_APP,
            IntentParser.INTENT_CLOSE_WINDOW,
            "WINDOW_CLOSE",
        ]:
            if not target:
                return True

        if intent.goal in [IntentParser.INTENT_OPEN_TARGET, IntentParser.INTENT_OPEN_FILE]:
            if not target or target in [
                "file", "document", "a file", "some file", "the file", "that file", "a document", "some document"
            ]:
                return True

        if intent.goal in [IntentParser.INTENT_OPEN_TARGET, IntentParser.INTENT_OPEN_APP]:
            if target in ["app", "an app", "application", "some app"]:
                return True
            if target in ["editor", "an editor", "the editor", "text editor"]:
                return True

        return False

    def _get_missing_entity_clarification(self, intent: Intent) -> str:
        """Return user-facing clarification message for missing required entity."""
        if intent and intent.goal in [
            IntentParser.INTENT_CLOSE,
            IntentParser.INTENT_CLOSE_APP,
            IntentParser.INTENT_CLOSE_WINDOW,
            "WINDOW_CLOSE",
        ]:
            return (
                "Missing close target: please specify which application or window to close "
                "(e.g., 'close Notepad' or 'close this window')."
            )
        target = (
            intent.entities.get("target", "")
            or intent.entities.get("path_ref", "")
            or intent.entities.get("target_app", "")
        ).strip().lower()
        if target in ["editor", "an editor", "the editor", "text editor"]:
            return "Which editor would you like to open? Please specify the application name (e.g., Notepad, VS Code)."
        if target in ["app", "an app", "application", "some app"]:
            return "Which app would you like to open? Please specify the application name."
        return "Which file would you like to open? Please specify the file name or path."

    _NEGATION_REGEX = re.compile(
        r'^(?:please\s+)?(?:do\s+not|don[\'’]?t|never|cannot|can[\'’]?t|avoid|refrain\s+from|no|not)\b|'
        r'\b(?:do\s+not|don[\'’]?t|never|cannot|can[\'’]?t|wouldn[\'’]?t|shouldn[\'’]?t|doesn[\'’]?t|does\s+not|did\s+not|didn[\'’]?t)\s+(?:want|need|wish|like|prefer|think|ask|asked|tell|told|request|requested|order|ordered|instruct|instructed)\b|'
        r'\b(?:do\s+not|don[\'’]?t|never|cannot|can[\'’]?t|wouldn[\'’]?t|shouldn[\'’]?t|doesn[\'’]?t|does\s+not|did\s+not|didn[\'’]?t)\s+(?:open|launch|start|run|show|close|stop|terminate|kill|quit|exit|shut\s*down)\b|'
        r'\b(?:would\s+rather|prefer)\s+(?:you\s+|that\s+you\s+)?not\b|'
        r'\b(?:should|must|ought\s+to|would|could)\s+not\b|'
        r'\b(?:shouldn[\'’]?t|mustn[\'’]?t|wouldn[\'’]?t|couldn[\'’]?t)\b|'
        r'\b(?:is\s+not|isn[\'’]?t|are\s+not|aren[\'’]?t|was\s+not|wasn[\'’]?t|were\s+not|weren[\'’]?t)\s+(?:supposed|meant|expected|intended)\s+to\b|'
        r'\b(?:not\s+supposed\s+to|not\s+meant\s+to|not\s+expected\s+to|not\s+intended\s+to)\b|'
        r'\b(?:not\s+to\s+|to\s+not\s+)(?:open|launch|start|run|show|close|stop|terminate|kill|quit|exit|shut\s*down)\b|'
        r'\bnot\s+(?:to\s+)?(?:open|launch|start|run|show|close|stop|terminate|kill|quit|exit|shut\s*down|be\s+opened|be\s+closed)\b|'
        r'\bnot\s+[a-zA-Z0-9_.\- ]+\s+(?:opened|launched|started|running|closed|stopped|terminated|killed)\b|'
        r'\b(?:avoid|refrain\s+from)\s+(?:launching|opening|starting|running|closing|stopping)\b|'
        r'\b(?:prevent|keep)\s+[a-zA-Z0-9_.\- ]+\s+from\s+(?:opening|launching|starting|running|closing)\b|'
        r'\bkeep\s+[a-zA-Z0-9_.\- ]+\s+(?:closed|stopped)\b|'
        r'\b(?:remain|stay)\s+(?:closed|stopped|shut)\b|'
        r'\b(?:must|should|ought\s+to|needs?\s+to|has\s+to|have\s+to)\s+(?:remain|stay|be\s+kept)\s+(?:closed|stopped|shut|terminated)\b|'
        r'\b(?:must|should|ought\s+to|would|could|can)\s+not\s+be\s+(?:opened|launched|started|run)\b|'
        r'\b(?:is|are|was|were)\s+(?:[a-zA-Z]+\s+)?(?:not\s+(?:[a-zA-Z]+\s+)?(?:allowed|permitted|acceptable)|forbidden|prohibited|disallowed)\b|'
        r'\b(?:strictly|completely|totally|entirely|expressly|explicitly)\s+(?:forbidden|prohibited|disallowed|not\s+allowed)\b|'
        r'\b(?:forbid|forbids|prohibit|prohibits|disallow|disallows)\b|'
        r'\bstop\s+(?:yourself\s+from\s+|from\s+)(?:opening|launching|starting|running)\b|'
        r'\b(?:make\s+sure|ensure)\s+[a-zA-Z0-9_.\- ]+\s+(?:does\s+not|doesn[\'’]?t|is\s+not|isn[\'’]?t)\s+(?:open|launch|start|run|close|opened|launched|started|running|closed)\b',
        re.IGNORECASE
    )

    def _is_negated_command(self, command: Optional[str]) -> bool:
        """Check if command expresses unsupported negation."""
        if not command:
            return False
        return bool(self._NEGATION_REGEX.search(command.strip().rstrip(".,;!? \t").lower()))

    def _is_malformed_command(self, command: Optional[str]) -> Tuple[bool, Optional[str]]:
        """
        Check if a command is malformed, incomplete, or contains unsupported delimiters.
        Returns: (is_malformed, error_message)
        """
        if command is None:
            return True, "Null command."
        s = command.strip()
        if not s:
            return True, "Empty or whitespace-only command."

        # Punctuation-only check (e.g. '?!', '...', ',,,')
        if not any(c.isalnum() for c in s):
            return True, "Command contains no alphanumeric characters."

        # Embedded newlines
        if re.search(r'[\r\n]', s):
            return True, "Command contains embedded newline characters."

        # Unbalanced delimiters
        if s.count('(') != s.count(')'):
            return True, "Command contains unbalanced parentheses."
        if s.count('[') != s.count(']'):
            return True, "Command contains unbalanced brackets."
        if s.count('{') != s.count('}'):
            return True, "Command contains unbalanced braces."
        if s.count('"') % 2 != 0:
            return True, "Command contains unbalanced double quotes."

        s_lower = s.lower()

        # Ambiguous multi-command punctuation (comma-spliced actions without conjunction)
        if re.search(r',\s*(?:open|launch|start|run|close|stop|terminate|kill|quit|exit|show|goto|go\s+to|visit|create|save|minimize|maximize|copy|paste|undo|redo)\b', s_lower):
            return True, "Command contains ambiguous comma-spliced action clauses."

        # Invalid comma sequences (comma not followed by a recognized connector)
        if re.search(r',\s*(?!(?:and|then|after\s+that|followed\s+by)\b)[^\s,]', s_lower):
            return True, "Command contains invalid comma separator not followed by a chain connector."

        # Connector followed by comma
        if re.search(r'\b(?:and|then|after\s+that|followed\s+by)\s*,', s_lower):
            return True, "Command contains connector directly followed by a comma."

        # Quoted trailing targets without connector
        if re.search(r'\b(?:open|launch|start|run|close|stop|terminate|kill)\s+(?!in\b|with\b|as\b)[a-zA-Z0-9_-]+\s+[\'"][a-zA-Z0-9_\-\. ]+[\'"]', s_lower):
            return True, "Command contains trailing quoted target without a conjunction."
        if re.search(r'[\'"][a-zA-Z0-9_\-\. ]+[\'"]\s+[\'"][a-zA-Z0-9_\-\. ]+[\'"]', s_lower):
            return True, "Command contains adjacent quoted targets without a conjunction."

        # Trailing delimiters / incomplete tokens / non-standard terminal characters
        if re.search(r'[^a-zA-Z0-9.\?!\"\'\s]$', s) and not ends_with_web_address(s):
            return True, "Malformed command with trailing delimiter, operator, or punctuation."
        if re.search(r'(\.\.\.+|\?\?+|!!+)$', s):
            return True, "Malformed command with trailing repeated punctuation."

        # Leading chain connectors (e.g. 'and Open Calculator', 'then Open Calculator', 'after that Open Calculator', 'followed by Open Calculator')
        if re.match(r'^(?:and|then|after\s+that|followed\s+by)\b', s_lower):
            return True, "Command starts with a conjunction or chain connector."

        # Trailing chain connectors (e.g. 'Open Calculator then', 'Open Calculator and', 'Open Calculator, then', 'Open Calculator followed by')
        s_norm = s_lower.rstrip(".,;!? \t")
        if re.search(r'\b(?:and|then|after\s+that|followed\s+by)$', s_norm):
            return True, "Command ends with an uncompleted conjunction or chain connector."

        # Repeated chain connectors (e.g. 'and and', 'then then', 'then and', 'and then then', 'and and then', etc.)
        # Note: 'and then' is recognized as a single valid chain connector.
        if re.search(
            r'\b(?:'
            r'and\s+and|then\s+then|then\s+and|'
            r'and\s+then\s+(?:and|then|after\s+that|followed\s+by)|'
            r'(?:and|then|after\s+that|followed\s+by)\s+and\s+then|'
            r'(?:and|then|after\s+that|followed\s+by)\s+(?:after\s+that|followed\s+by)|'
            r'(?:after\s+that|followed\s+by)\s+(?:and|then)'
            r')\b',
            s_lower
        ):
            return True, "Command contains repeated chain connectors."

        # Internal unsupported delimiters (e.g. ';', '|', '&&', '>', '<')
        if re.search(r'[;|><]|\&\&', s):
            return True, "Command contains unsupported delimiter syntax."

        return False, None

    _AUTHORIZED_OPEN_GOALS = {
        "OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER", "CREATE_NEW_FILE", "OPEN_TARGET",
        "open_app", "open_file", "open_website", "open_in_browser", "create_new_file", "open_target"
    }
    _AUTHORIZED_CLOSE_GOALS = {
        "CLOSE_APP", "CLOSE", "CLOSE_WINDOW",
        "close_app", "close", "close_window"
    }
    _AUTHORIZED_WINDOW_GOALS = {
        "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW",
        "RESTORE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
        "focus_window", "minimize_window", "maximize_window",
        "restore_window", "move_window", "resize_window",
    }
    _AUTHORIZED_SYSTEM_GOALS = {
        "ACTIVATE", "EXIT", "activate", "exit"
    }
    _CLOSE_FREEZE_GOALS = {
        IntentParser.INTENT_CLOSE,
        IntentParser.INTENT_CLOSE_APP,
        IntentParser.INTENT_CLOSE_TAB,
        "CLOSE_WINDOW",
        "WINDOW_CLOSE",
    }
    _ALL_AUTHORIZED_GOALS = (
        _AUTHORIZED_OPEN_GOALS
        | _AUTHORIZED_CLOSE_GOALS
        | _AUTHORIZED_WINDOW_GOALS
        | _AUTHORIZED_SYSTEM_GOALS
        | FILE_GOALS
        | SEARCH_GOALS
    )

    def _validate_intents_supported(self, intents: List[Any]) -> Tuple[bool, Optional[str]]:
        """
        Verify that all intents to be planned have explicitly authorized goals.
        Rejection occurs BEFORE planner invocation.
        """
        if not intents:
            return False, "No intents provided for planning."
        for idx, i_obj in enumerate(intents, 1):
            if not i_obj or not hasattr(i_obj, "goal") or not i_obj.goal:
                return False, f"Malformed or empty intent object at index {idx}."
            g_str = str(i_obj.goal).strip()
            if g_str.upper() in ["UNKNOWN", "NEGATED"]:
                return False, f"Invalid intent goal '{g_str}' cannot be planned."
            info = self.action_registry.classify_intent_goal(g_str)
            if info.get("classification") == "unsupported_recognized":
                return False, (
                    f"Unsupported action goal '{g_str}'. ARC recognizes this intent syntax, "
                    "but no executable capability is supported."
                )
            if g_str.upper() not in {g.upper() for g in self._ALL_AUTHORIZED_GOALS}:
                return False, f"Unsupported action goal '{g_str}'. ARC does not authorize this capability."
            if g_str.upper() in (self._WINDOW_ACTION_FAMILY | {IntentParser.INTENT_CLOSE_WINDOW, "WINDOW_CLOSE", "CLOSE_APP", "CLOSE", "CLOSE_TAB"}):
                raw_target = ""
                if isinstance(getattr(i_obj, "entities", None), dict):
                    raw_target = str(
                        i_obj.entities.get("target") or i_obj.entities.get("target_app") or ""
                    ).strip()
                if (
                    is_tab_reference_text(raw_target)
                    or self.intent_parser._is_tab_reference(raw_target)
                    or (" - " not in raw_target and re.search(r"\btabs?\b", raw_target.lower()))
                ):
                    return False, (
                        f"Unsupported tab close target '{raw_target}'. ARC cannot address or close individual browser tabs."
                    )
                fg_binding = getattr(i_obj, "_foreground_binding", None)
                if fg_binding is not None:
                    ok_fg, fg_msg = validate_foreground_identity_object(fg_binding)
                    if not ok_fg:
                        return False, f"Invalid foreground identity binding: {fg_msg}"
                if is_positional_or_relational_window_target(raw_target) and fg_binding is None:
                    return False, (
                        f"Invalid target '{raw_target}' for '{g_str}': positional or relational words are never valid window targets."
                    )
                if (raw_target.isdigit() or is_raw_numeric_window_target(raw_target)) and fg_binding is None:
                    return False, (
                        f"Invalid target '{raw_target}' for '{g_str}': raw numeric HWNDs are not permitted as public targets."
                    )
        return True, None

    def _is_direct_command(self, intent: Intent) -> bool:
        """Determine if intent is a direct recognized command or requires reasoning"""
        if not intent or intent.goal in ["UNKNOWN", IntentParser.INTENT_NEGATED]:
            return False
        if self._is_negated_command(intent.raw_command):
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
            if target.startswith(("prepare ", "setup ", "configure ", "init ", "initialize ", "clean up ", "cleanup ", "organize ", "restart ", "restore ", "reset ")):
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

    def _engine_trace_ids(self) -> set:
        try:
            return {t.execution_id for t in self.execution_engine.trace_logger.get_history()}
        except Exception:
            return set()

    def _record_no_dispatch_if_untraced(self, before_ids: set, command: Any, message: Any,
                                        status: Optional[ExecutionStatus] = None,
                                        category: Optional[FailureCategory] = None) -> Optional[str]:
        """
        M7.1: if a top-level command finished without ExecutionEngine.execute_plan creating a trace, record a
        no-dispatch trace so every command is explainable. Every desktop side effect is dispatched through
        execute_plan, which always starts a trace (tests/test_trace_report.py guards that arc_engine itself
        calls no executor/subprocess/startfile API), so "no new trace" means no desktop action was dispatched.
        Trace recording must never change the command's outcome, so failures here are swallowed.
        """
        try:
            logger = self.execution_engine.trace_logger
            if any(t.execution_id not in before_ids for t in logger.get_history()):
                return None
            trace = logger.record_no_dispatch(
                command if isinstance(command, str) else "",
                message if isinstance(message, str) else "",
                status, category,
            )
            return trace.execution_id
        except Exception:
            return None

    def process_command(self, command: str) -> str:
        """Process a user command (string result). M7.1: records a no-dispatch trace when nothing was traced."""
        depth = getattr(self, "_trace_wrap_depth", 0)
        before = self._engine_trace_ids() if depth == 0 else None
        self._trace_wrap_depth = depth + 1
        self._typed_line = command if depth == 0 else None
        self._offer = None
        try:
            result = self._process_command_impl(command)
            message = result.message
            if depth == 0:
                message += self._did_you_mean(command, result)
                self._offer = self._offer or self._which_window(command, result)
        finally:
            self._trace_wrap_depth = depth
            self._typed_line = None
        if before is not None:
            self._record_no_dispatch_if_untraced(before, command, message)
        return message

    def process_command_to_result(self, command: str) -> ExecutionResult:
        """Process a command (ExecutionResult). M7.1: records a no-dispatch trace when nothing was traced."""
        depth = getattr(self, "_trace_wrap_depth", 0)
        before = self._engine_trace_ids() if depth == 0 else None
        self._trace_wrap_depth = depth + 1
        self._typed_line = command if depth == 0 else None
        self._offer = None
        try:
            result = self._process_command_impl(command)
            if depth == 0 and isinstance(result, ExecutionResult):
                result.message += self._did_you_mean(command, result)
                self._offer = self._offer or self._which_window(command, result)
        finally:
            self._trace_wrap_depth = depth
            self._typed_line = None
        if before is not None and isinstance(result, ExecutionResult):
            trace_id = self._record_no_dispatch_if_untraced(
                before, command, result.message, result.status, result.failure_category
            )
            if trace_id is not None and result.trace_id is None:
                result.trace_id = trace_id
        return result

    # ---- M39: replies to ARC's own questions (offered_replies.py) ----------------------------------------

    def take_offer(self) -> Optional[Offer]:
        """What the next line may answer. It can be taken once."""
        offer, self._offer = self._offer, None
        return offer

    def process_reply(self, reply: Reply) -> str:
        """Run the command that the user picked. It gets every check that a typed one gets."""
        self.pending_selection = None  # a number now answers the newer question
        self._reply = reply
        try:
            return self.process_command(reply.command)
        finally:
            self._reply = None

    def _chosen_window(self, intent: Intent) -> Optional[LastUsedWindow]:
        """The window that the user chose for the app in this step. Never for a close, which means every window."""
        if self._reply is None or getattr(intent, "goal", None) not in self._ABOUT_IT:
            return None
        return self._reply.windows.get(str((intent.entities or {}).get("target")).lower())

    def _resolve_intent(self, intent: Intent, window: Optional[LastUsedWindow] = None):
        """The intent with its real target: ``window`` or the one the user chose, if any, else what the context says."""
        window = window or self._chosen_window(intent)
        if window is not None:
            return self.context_resolver.bind_window(intent, window, self.window_resolver)
        return self.context_resolver.resolve(
            intent, self.context_store.get_context(), window_resolver=self.window_resolver)

    def _window_known_before(self, steps: List[Intent]) -> Optional[LastUsedWindow]:
        """
        The window of the last of ``steps``, if it is certain before the chain starts: one the user chose, or, while every
        step so far says "it" and ARC's own window is in front, the one that ARC's last command used. Such a step is
        planned and shown now, so that "maximize it then minimize it" asks once. Never for a close.
        """
        chosen = self._chosen_window(steps[-1])
        if chosen is not None:
            return chosen
        if any(step.goal not in self._ABOUT_IT or (step.entities or {}).get("target") not in ("it", "that") for step in steps):
            return None
        last = self.context_store.get_context().last_used_window
        try:
            front = self.window_resolver.get_foreground_window()
            if last is None or last.hwnd is None or self.window_resolver.is_own_window(front) is not True:
                return None
            _intent, found = self._resolve_intent(steps[-1], last)
        except Exception:  # the step then asks for itself, with its own checks
            return None
        return last if found.status is ResolutionStatus.RESOLVED else None

    def _if_in_front(self, window: Optional[LastUsedWindow]) -> Optional[LastUsedWindow]:
        """For a later "close it", which still needs the window that the earlier step used to be in front."""
        try:
            front = self.window_resolver.get_foreground_window() if window is not None else None
        except (WindowResolverError, OSError, RuntimeError):  # the step then looks for itself and refuses
            return None
        return window if front is not None and front.hwnd == window.hwnd else None

    def _which_window(self, command: str, result: ExecutionResult) -> Optional[Offer]:
        """
        The windows to choose from, if the command was refused only because several fit the app in one of its steps.
        Never for a step that closes something.
        """
        if (result.status != ExecutionStatus.FAILED or result.action_results or not isinstance(command, str)
                or "Ambiguous target: " not in result.message):
            return None
        try:
            for step in ChainParser.parse_chain(self._normalize_phrasing(command)):
                intent = self.intent_parser.parse(step)
                app = (intent.entities or {}).get("target") or (intent.entities or {}).get("target_app")
                if not isinstance(app, str) or self._chosen_window(intent) is not None:
                    continue
                windows = WindowFocusAction(
                    app, self.window_resolver, match_mode=getattr(intent, "match_mode", "process")).fitting_windows()
                if not windows:
                    continue
                if intent.goal not in self._ABOUT_IT or len(windows) > MOST_WINDOWS:
                    return None
                chosen = self._reply.windows if self._reply else {}
                return window_offer(app, windows, [
                    Reply(command, {**chosen, app.lower(): LastUsedWindow(
                        app=app, hwnd=w.hwnd, pid=w.pid, process_name=w.process_name)}) for w in windows])
        except Exception:  # only the offer is lost, and the refusal still reaches the user
            pass
        return None

    def _normalize_phrasing(self, command: str) -> str:
        """M10.1: rewrite known everyday phrasings into commands ARC already accepts; anything else is returned
        unchanged."""
        return self._phrases().normalize(without_place_comma(self._with_z(command)))

    @staticmethod
    def _with_z(command: str) -> str:
        return re.sub(r"(^\s*|\bthen\s+)(maxim|minim)ise\b", r"\1\2ize", command, flags=re.IGNORECASE)

    def reads_as(self, command: str) -> Optional[Intent]:
        """What the fixed rules read in ``command`` if it is exactly one step, else None. Nothing runs and no model is asked."""
        if (ChainParser.is_chained_command(command) or self._normalize_phrasing(command) != command
                or self._is_malformed_command(command)[0]):
            return None
        return self.intent_parser.parse(command)

    def knows(self, line: str) -> bool:
        """True if the fixed rules know every step of ``line``, so that no model is needed. Nothing runs."""
        steps = ChainParser.parse_chain(self._normalize_phrasing(line))
        return bool(steps) and all(self._is_direct_command(self.intent_parser.parse(step)) for step in steps)

    def _phrases(self) -> PhraseNormalizer:
        """Resolvers are read here, not stored, because callers may replace them."""
        return PhraseNormalizer(
            self.app_resolver, self.file_resolver, self.web_resolver,
            is_negated=self._is_negated_command,
            is_malformed=lambda text: self._is_malformed_command(text)[0],
            work_area=self._work_area_for,
        )

    def _work_area_for(self, target: str) -> Optional[Tuple[int, int, int, int]]:
        """
        The usable part of the screen that the window ``target`` is on, or of the main screen if that window is not
        there yet or not certain. It only decides the numbers of a move: which window moves is resolved later.
        """
        resolver = self.window_resolver
        if resolver is None:
            return None
        hwnd = None
        chosen = self._reply.windows.get(target.lower()) if self._reply else None
        if chosen is not None:
            hwnd = chosen.hwnd
        elif target != "it":
            hwnd = WindowFocusAction(target, resolver).open_window()
        else:
            front = resolver.get_foreground_window()
            last = self.context_store.get_context().last_used_window
            if front is not None and resolver.is_own_window(front) is not True:
                hwnd = front.hwnd
            elif last is not None:
                hwnd = last.hwnd or (WindowFocusAction(last.app, resolver).open_window() if last.app else None)
        return (resolver.get_work_area(hwnd) if hwnd else None) or resolver.get_work_area()

    def _did_you_mean(self, command: str, result: ExecutionResult) -> str:
        """An extra line for a command that was not understood, so that nothing ran. It runs only if the user says yes."""
        if (result.status != ExecutionStatus.FAILED or result.action_results or not isinstance(command, str)
                or result.failure_category not in self._NOT_UNDERSTOOD):
            return ""
        try:
            meant = self._phrases().suggest(self._with_z(command))
        except Exception:  # only a hint is lost
            return ""
        if not meant:
            return self._never_does(command)
        self._offer = yes_offer(meant)
        return f"\nDid you mean '{meant}'?"

    @staticmethod
    def _never_does(command: str) -> str:
        """Says so when a refused command asked for something that ARC has no action for. It decides nothing."""
        steps = [step.strip().lower() for step in ChainParser.parse_chain(command)]
        if any(re.match(r"(?:please\s+)?(?:delete|erase)\s+\S", step) for step in steps):
            return "\nARC has no command that deletes files or folders."
        if any(re.fullmatch(r"undo(?:\s+(?:it|that|this))?[.!]?", step) for step in steps):
            return "\nARC can't undo a step."
        return ""

    _NOT_UNDERSTOOD = (None, FailureCategory.ACTION_VALIDATION_FAILED, FailureCategory.REASONING_FAILED,
                       FailureCategory.UNKNOWN)

    def _process_command_impl(self, command: str) -> ExecutionResult:
        """
        The one path of every typed command: Intent -> Plan -> Execution. process_command returns only its message.
        """
        is_outermost = (self._request_proposals is None)
        if is_outermost:
            self._request_proposals = {}
            self._request_failures = {}
        try:
            command = self._normalize_phrasing(command)
            # Deterministic unsupported negation detection on non-chain commands (Fail-closed)
            if not ChainParser.is_chained_command(command) and self._is_negated_command(command):
                return self._rejected("Negated commands are not supported. ARC will not perform negated actions.")

            # Deterministic malformed command detection on full raw command (Fail-closed)
            is_mal, mal_err = self._is_malformed_command(command)
            if is_mal:
                return self._rejected(f"Malformed command: {mal_err}")

            # Parse command into action chain
            actions = []
            for a in ChainParser.parse_chain(command):
                a_str = a.strip()
                if a_str.endswith(",") and not a_str.endswith(",,"):
                    a_str = a_str[:-1].strip()
                if a_str:
                    actions.append(a_str)
            if not actions:
                return self._rejected("Malformed command: Empty or invalid command.")
            if len(actions) == 1:
                return self._execute_single_action(actions[0])
            return self._execute_action_chain_to_result(actions)
        finally:
            if is_outermost:
                self._request_proposals = None
                self._request_failures = None

    @staticmethod
    def _rejected(message: str) -> ExecutionResult:
        """A command that ARC refused before anything ran."""
        return ExecutionResult(status=ExecutionStatus.FAILED, message=message,
                               failure_category=FailureCategory.ACTION_VALIDATION_FAILED)

    def _unambiguous_typed_line(self) -> Optional[str]:
        """The line the user typed, or None for a chain or a target that is also a file or folder on this computer."""
        request = typed_open(self._typed_line)
        if request is None or ChainParser.is_chained_command(self._typed_line) or self.file_resolver.resolve(request[1]):
            return None
        return self._typed_line

    def _execute_plan_safely(self, plan: Plan) -> ExecutionResult:
        """Execute a validated plan, converting expected resolver exceptions into structured FAILED outcomes."""
        try:
            return self.execution_engine.execute_plan(plan)
        except (WindowResolverError, OSError, RuntimeError) as exc:
            diag = f"{type(exc).__name__}: {exc}"
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message=f"Window execution failed due to resolver error ({diag}).",
                failure_category=FailureCategory.EXECUTION_FAILED,
                error=diag,
            )

    def _preflight_check_action(self, action_cmd: str, step_index: int = 1) -> Tuple[bool, str]:
        """
        Statically validate an action command in a chain before execution begins.
        Returns (is_valid, error_message).
        Legitimate context-dependent references are permitted to pass preflight.
        Stores generated reasoning proposal in self._request_proposals[step_index] on success.
        """
        if self._is_negated_command(action_cmd):
            return False, "Negated commands are not supported. ARC will not perform negated actions."

        is_mal, mal_err = self._is_malformed_command(action_cmd)
        if is_mal:
            return False, f"Malformed command: {mal_err}"

        intent = self.intent_parser.parse(action_cmd)
        if not intent:
            return False, "Failed to parse command."
        if intent.goal == IntentParser.INTENT_NEGATED:
            return False, "Negated commands are not supported. ARC will not perform negated actions."
        if not intent:
            return False, "Failed to parse command."

        goal = intent.goal
        if goal in [IntentParser.INTENT_ACTIVATE, IntentParser.INTENT_EXIT]:
            return True, ""

        # Safety freeze check: Close actions are disabled in development mode (enforced before contextual check)
        is_controller_mode = os.environ.get('ANTIGRAVITY_AGENT') is not None or self.controller_mode
        if is_controller_mode and goal in self._CLOSE_FREEZE_GOALS:
            return self._preflight_failure(step_index, "Close actions are disabled in development mode.",
                                           ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED)

        # Check for contextual references (legitimate context-dependent references pass preflight)
        target_entity = (
            intent.entities.get("target")
            or intent.entities.get("target_app")
            or intent.entities.get("path_ref")
            or intent.entities.get("website")
        )
        if target_entity and self.context_resolver._is_contextual_reference(target_entity):
            if self._is_direct_command(intent):
                return True, ""

        # Unsupported recognized intent goals fail preflight immediately
        if goal == IntentParser.INTENT_CLOSE_TAB:
            return False, (
                "Unsupported action goal 'CLOSE_TAB'. ARC recognizes this intent syntax, "
                "but individual browser tab closing is not supported."
            )

        # Missing required entity check (intercept BEFORE reasoner)
        if self._is_missing_required_entity(intent):
            return False, self._get_missing_entity_clarification(intent)

        # Direct command preflight validation
        if self._is_direct_command(intent):
            is_goals_valid, goal_err = self._validate_intents_supported([intent])
            if not is_goals_valid:
                return False, goal_err
            if self._chosen_window(intent) is not None:
                intent, found = self._resolve_intent(intent)
                if found.status is not ResolutionStatus.RESOLVED:
                    return False, found.clarification_message or "Context resolution required."
            plan = self.planner.create_plan([intent])
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
            if not is_valid:
                return self._preflight_failure(step_index, val_msg, val_status, val_cat)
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
            # Reconcile target integrity between user command, verified context, and proposed intents
            is_consistent, recon_msg = self._reconcile_target_integrity(action_cmd, proposal)
            if not is_consistent:
                msg = recon_msg or "Proposed action target conflicts with user command or verified context."
                fail_res = StepExecutionResult(
                    message=msg,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    proposal_status=ProposalStatus.INVALID
                )
                if self._request_failures is not None:
                    self._request_failures[step_index] = fail_res
                if self._request_proposals is not None:
                    self._request_proposals[step_index] = proposal
                return False, msg

            # Deterministic entity resolution on proposed intents during preflight
            resolved_intents = []
            for i_obj in proposal.proposed_intents:
                r_intent, res_result = self._resolve_intent(i_obj)
                if res_result.status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]:
                    msg = res_result.clarification_message or "Context resolution required."
                    fail_res = StepExecutionResult(
                        message=msg,
                        success=False,
                        execution_status=ExecutionStatus.FAILED,
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                        resolution_status=res_result.status,
                        proposal_status=proposal.status
                    )
                    if self._request_failures is not None:
                        self._request_failures[step_index] = fail_res
                    if self._request_proposals is not None:
                        self._request_proposals[step_index] = proposal
                    return False, msg
                resolved_intents.append(r_intent)

            # Boundary validation: verify all intents to plan have explicitly authorized goals
            is_goals_valid, goal_err = self._validate_intents_supported(resolved_intents)
            if not is_goals_valid:
                fail_res = StepExecutionResult(
                    message=goal_err,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    proposal_status=proposal.status
                )
                if self._request_failures is not None:
                    self._request_failures[step_index] = fail_res
                if self._request_proposals is not None:
                    self._request_proposals[step_index] = proposal
                return False, goal_err

            plan = self.planner.create_plan(resolved_intents)
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
            if not is_valid:
                fail_res = StepExecutionResult(
                    message=val_msg,
                    success=False,
                    execution_status=val_status or ExecutionStatus.FAILED,
                    failure_category=val_cat or FailureCategory.ACTION_VALIDATION_FAILED,
                    proposal_status=proposal.status
                )
                if self._request_failures is not None:
                    self._request_failures[step_index] = fail_res
                if self._request_proposals is not None:
                    self._request_proposals[step_index] = proposal
                return False, val_msg
            if self._request_proposals is not None:
                self._request_proposals[step_index] = proposal
            return True, ""

        return True, ""

    def _preflight_failure(self, step_index: int, message: str, status: Optional[ExecutionStatus],
                           category: Optional[FailureCategory]) -> Tuple[bool, str]:
        """Keep why a step was refused, with its status, for the caller that reports a single command."""
        if self._request_failures is not None:
            self._request_failures[step_index] = StepExecutionResult(
                message=message, success=False, execution_status=status, failure_category=category)
        return False, message

    def _execute_single_action_structured(self, command: str, step_index: int = 1,
                                          expected_identity: Optional[Dict[str, Any]] = None,
                                          window: Optional[LastUsedWindow] = None) -> StepExecutionResult:
        """
        Execute a single action returning structured StepExecutionResult.

        ``expected_identity`` (M8.2, chains only): {"pids", "hwnds"} of what the step this contextual step
        refers to launched or acted on. When given, the resolved target must be a foreground-bound window
        with one of those HWNDs or PIDs, or the step is rejected before planning. ``window`` is that window, if it was
        certain before the chain started.
        """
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
        typed_line = None
        if self._is_direct_command(intent):
            intents_to_plan = [intent]
            typed_line = self._unambiguous_typed_line()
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
            try:
                r_intent, res_result = self._resolve_intent(i_obj, window)
            except (WindowResolverError, OSError, RuntimeError) as exc:
                diag = f"{type(exc).__name__}: {exc}"
                return StepExecutionResult(
                    message=f"Window resolution failed due to resolver error ({diag}).",
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    resolution_status=ResolutionStatus.UNAVAILABLE,
                )
            if res_result.status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]:
                return StepExecutionResult(
                    message=res_result.clarification_message or "Context resolution required.",
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    resolution_status=res_result.status
                )
            if expected_identity is not None:
                bound_ok, bound_msg = self._check_bound_target(r_intent, expected_identity)
                if not bound_ok:
                    return StepExecutionResult(
                        message=bound_msg,
                        success=False,
                        execution_status=ExecutionStatus.FAILED,
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                        resolution_status=ResolutionStatus.UNAVAILABLE,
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
                return self._handle_selection(int(entity))
            elif command.isdigit():
                return self._handle_selection(int(command))

        # Boundary validation: verify all intents to plan have explicitly authorized goals
        is_goals_valid, goal_err = self._validate_intents_supported(resolved_intents)
        if not is_goals_valid:
            return StepExecutionResult(
                message=goal_err,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED
            )

        # Create plan and validate whole sequence preflight
        try:
            plan = self.planner.create_plan(resolved_intents)
            is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
        except (WindowResolverError, OSError, RuntimeError) as exc:
            return StepExecutionResult(
                message=f"Plan validation failed due to resolver error ({type(exc).__name__}: {exc}).",
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED
            )
        if not is_valid:
            return StepExecutionResult(
                message=val_msg,
                success=False,
                execution_status=val_status or ExecutionStatus.FAILED,
                failure_category=val_cat or FailureCategory.ACTION_VALIDATION_FAILED
            )
        # A chain was checked as a whole, before the user approved it.
        no_effect = None if self._chain_context else self._find_move_without_effect([("", plan, resolved_intents)], {})
        if no_effect is not None:
            return StepExecutionResult(
                message=no_effect[1],
                success=False,
                execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED
            )

        # Check for multiple file search matches during planning for ambiguous targets
        if primary_intent.goal == IntentParser.INTENT_OPEN_TARGET and entity:
            if not self.app_resolver.is_known_app_or_browser(entity) and not self._looks_like_website(entity) and not self.file_resolver.resolve(entity):
                search_results = self.file_resolver.search_by_name(entity)
                if search_results and len(search_results) > 1:
                    sel_prompt = self._present_selection(search_results, entity)
                    return StepExecutionResult(message=sel_prompt, success=True, execution_status=ExecutionStatus.SUCCESS)

        windows_before, last_used = self._open_window_handles(), self._forget_last_used_window()
        with self.execution_engine.typed_line_scope(typed_line):
            result = self._execute_plan_safely(plan)
        self.context_store.update_from_execution(result, primary_intent)
        self._remember_last_used_window(result, resolved_intents, windows_before, last_used)
        return StepExecutionResult(
            message=result.message,
            success=result.success,
            execution_status=result.status,
            failure_category=result.failure_category,
            resolution_status=ResolutionStatus.RESOLVED,
            execution_result=result,
        )

    def _execute_single_action(self, command: str) -> ExecutionResult:
        """Execute a single action via Intent -> Plan -> Action pipeline"""
        # Deterministic unsupported negation and malformed command detection on the step itself (Fail-closed)
        if self._is_negated_command(command):
            return self._rejected("Negated commands are not supported. ARC will not perform negated actions.")
        is_mal, mal_err = self._is_malformed_command(command)
        if is_mal:
            return self._rejected(f"Malformed command: {mal_err}")

        intent = self.intent_parser.parse(command)
        goal = intent.goal if intent else None
        if goal == IntentParser.INTENT_NEGATED:
            return self._rejected("Negated commands are not supported. ARC will not perform negated actions.")
        # If ARC is offline and command is not activation or exit, reject early
        if self.state == self.STATE_INACTIVE and goal not in [IntentParser.INTENT_ACTIVATE, IntentParser.INTENT_EXIT]:
            return self._rejected("ARC is offline. Type 'start' to activate.")

        try:
            is_valid, err_msg = self._preflight_check_action(command, step_index=1)
        except (WindowResolverError, OSError, RuntimeError) as exc:
            return self._rejected(f"Plan validation failed due to resolver error ({type(exc).__name__}: {exc}).")
        if is_valid:
            step = self._execute_single_action_structured(command, step_index=1)
        else:
            step = (self._request_failures or {}).get(1) or StepExecutionResult(message=err_msg, success=False)
        if step.execution_result is not None:
            return step.execution_result
        if step.success:
            return ExecutionResult(status=step.execution_status or ExecutionStatus.SUCCESS, message=step.message)
        return ExecutionResult(
            status=step.execution_status or ExecutionStatus.FAILED,
            message=step.message,
            failure_category=step.failure_category or FailureCategory.ACTION_VALIDATION_FAILED,
        )

    def _execute_action_chain_to_result(self, actions: list) -> ExecutionResult:
        """
        Execute multiple actions atomically through 4 distinct phases:
        Phase 0: Parse & Clean
        Phase 1: Pure Static Prevalidation (0 reasoner calls, 0 execution)
        Phase 2: Pre-Execution Preparation (all steps validated, planned, verified BEFORE any execution)
        Phase 3: Sequential Execution (reached ONLY when 100% of steps are prepared)
        Phase 4: Observation & Context Update
        """
        clean_actions = []
        for a in actions:
            a_str = a.strip()
            if a_str.endswith(",") and not a_str.endswith(",,"):
                a_str = a_str[:-1].strip()
            if a_str:
                clean_actions.append(a_str)
        actions = clean_actions
        total_actions = len(actions)

        if total_actions == 0:
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                message="Malformed command: Empty or invalid command.",
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED
            )

        is_outermost = (self._request_proposals is None)
        if is_outermost:
            self._request_proposals = {}
            self._request_failures = {}

        try:
            # M10.1: a step without a verb means "open", so "close Chrome and Notepad" would open Notepad.
            verbless = self._find_verbless_step_after_other_action(actions)
            if verbless is not None:
                advice = "Repeat the action for each item, for example 'close Chrome and close Notepad'."
                if self.intent_parser.parse(actions[verbless - 2]).goal in SEARCH_GOALS:
                    advice = ("If it belongs to the search, put the whole search text in double quotes, "
                              "for example: search the web for \"cats and dogs\"")
                results = [(actions[verbless - 1],
                            f"It is not clear what to do with '{actions[verbless - 1]}'. {advice}")]
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=self._format_partial_failure(results, total_actions, failed_step_index=verbless),
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                )

            # Phase 1: Pure static prevalidation across the whole chain (0 reasoner calls, 0 execution)
            for i, action_cmd in enumerate(actions, 1):
                if self._is_negated_command(action_cmd):
                    results = [(action_cmd, "Negated commands are not supported. ARC will not perform negated actions.")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                    )
                is_mal, mal_err = self._is_malformed_command(action_cmd)
                if is_mal:
                    results = [(action_cmd, f"Malformed command: {mal_err}")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                    )
                act_intent = self.intent_parser.parse(action_cmd)
                if act_intent and act_intent.goal == IntentParser.INTENT_NEGATED:
                    results = [(action_cmd, "Negated commands are not supported. ARC will not perform negated actions.")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                    )
                # Safety freeze check for close actions in development mode (enforced before Phase 2/3)
                is_controller_mode = os.environ.get('ANTIGRAVITY_AGENT') is not None or self.controller_mode
                if is_controller_mode and act_intent and act_intent.goal in self._CLOSE_FREEZE_GOALS:
                    results = [(action_cmd, "Close actions are disabled in development mode.")]
                    return ExecutionResult(
                        status=ExecutionStatus.BLOCKED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.SAFETY_BLOCKED
                    )
                if self._is_missing_required_entity(act_intent):
                    results = [(action_cmd, self._get_missing_entity_clarification(act_intent))]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                    )
                # Reject unsupported recognized goals & tab-close / raw-numeric close targets before Phase 2/3
                act_goal = act_intent.goal if act_intent else None
                if act_goal == IntentParser.INTENT_CLOSE_TAB or is_tab_close_command(action_cmd) or self.intent_parser._is_tab_close_phrase(action_cmd):
                    results = [(action_cmd, "Unsupported action goal 'CLOSE_TAB'. Individual browser tab closing is not supported.")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    )
                if act_goal and self.action_registry.classify_intent_goal(act_goal).get("classification") == "unsupported_recognized":
                    results = [(action_cmd, f"Unsupported action goal '{act_goal}'. ARC recognizes this intent syntax, but no executable capability is supported.")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    )
                if act_goal in (self._CLOSE_ACTION_FAMILY | self._WINDOW_ACTION_FAMILY) and act_intent:
                    step_target = (
                        act_intent.entities.get("target")
                        or act_intent.entities.get("target_app")
                        or ""
                    )
                    if is_tab_reference_text(step_target) or (" - " not in step_target and re.search(r"\btabs?\b", step_target.lower())):
                        results = [(action_cmd, f"Unsupported tab close target '{step_target}'. ARC cannot address or close individual browser tabs.")]
                        return ExecutionResult(
                            status=ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                        )
                    if (
                        is_positional_or_relational_window_target(
                            step_target,
                            allow_contextual_demonstrative_window=(act_goal in {IntentParser.INTENT_CLOSE_WINDOW, "WINDOW_CLOSE", "CLOSE"}),
                        )
                        and getattr(act_intent, "_foreground_binding", None) is None
                    ):
                        results = [(action_cmd, f"Invalid target '{step_target}' for '{act_goal}': positional or relational words are never valid window targets.")]
                        return ExecutionResult(
                            status=ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                        )
                    if is_raw_numeric_window_target(step_target) and getattr(act_intent, "_foreground_binding", None) is None:
                        results = [(action_cmd, f"Invalid target '{step_target}' for '{act_goal}': raw numeric HWNDs are not permitted as public targets.")]
                        return ExecutionResult(
                            status=ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                        )

            actions = self._name_the_new_window(actions)

            # Phase 2: Pre-Execution Preparation (all steps validated, resolved, planned preflight)
            prepared_steps = []
            step_intents: List[Intent] = []
            known_windows: Dict[int, LastUsedWindow] = {}  # M39: steps whose window is certain already
            for i, action_cmd in enumerate(actions, 1):
                act_intent = self.intent_parser.parse(action_cmd)
                goal = act_intent.goal if act_intent else None

                # Safety freeze check for close actions in development mode (enforced before any deferral or execution)
                is_controller_mode = os.environ.get('ANTIGRAVITY_AGENT') is not None or self.controller_mode
                if is_controller_mode and goal in self._CLOSE_FREEZE_GOALS:
                    results = [(action_cmd, "Close actions are disabled in development mode.")]
                    return ExecutionResult(
                        status=ExecutionStatus.BLOCKED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.SAFETY_BLOCKED
                    )

                # Context-dependent commands (e.g. "close it")
                if goal == IntentParser.INTENT_CLOSE_TAB or is_tab_close_command(action_cmd) or self.intent_parser._is_tab_close_phrase(action_cmd):
                    results = [(action_cmd, "Unsupported action goal 'CLOSE_TAB'. Individual browser tab closing is not supported.")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    )

                target_entity = (
                    act_intent.entities.get("target")
                    or act_intent.entities.get("target_app")
                    or act_intent.entities.get("path_ref")
                    or act_intent.entities.get("website")
                ) if act_intent else None
                if target_entity and goal in (self._CLOSE_ACTION_FAMILY | self._WINDOW_ACTION_FAMILY) and is_tab_reference_text(target_entity):
                    results = [(action_cmd, f"Unsupported tab close target '{target_entity}'. ARC cannot address or close individual browser tabs.")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    )
                is_contextual = bool(target_entity and self.context_resolver._is_contextual_reference(target_entity))

                step_intents.append(act_intent)
                window = self._window_known_before(step_intents)
                if window is not None:
                    known_windows[i] = window
                elif is_contextual and self._is_direct_command(act_intent):
                    # Contextual reference in chain: deferred planning to Phase 3 after predecessor updates context
                    prepared_steps.append((action_cmd, None, [act_intent]))
                    continue

                if self._is_direct_command(act_intent):
                    intents_to_plan = [act_intent]
                else:
                    proposal, failure_res = self._safe_propose(action_cmd)
                    if failure_res is not None:
                        results = [(action_cmd, failure_res.message)]
                        return ExecutionResult(
                            status=failure_res.execution_status or ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=failure_res.failure_category
                        )
                    if proposal is None or proposal.status in [
                        ProposalStatus.CLARIFICATION_REQUIRED,
                        ProposalStatus.UNSUPPORTED,
                        ProposalStatus.INVALID
                    ]:
                        msg = proposal.clarification_message if proposal else "Reasoning proposal stopped execution."
                        results = [(action_cmd, msg or "Reasoning proposal stopped execution.")]
                        return ExecutionResult(
                            status=ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                        )
                    is_consistent, recon_msg = self._reconcile_target_integrity(action_cmd, proposal)
                    if not is_consistent:
                        msg = recon_msg or "Proposed action target conflicts with user command or verified context."
                        results = [(action_cmd, msg)]
                        return ExecutionResult(
                            status=ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                        )
                    intents_to_plan = proposal.proposed_intents

                # Resolve context for intents
                resolved_intents = []
                for i_obj in intents_to_plan:
                    try:
                        r_intent, res_result = self._resolve_intent(i_obj, window)
                    except Exception as exc:
                        diag = f"{type(exc).__name__}: {exc}"
                        results = [(action_cmd, f"Window resolution failed due to resolver error ({diag}).")]
                        return ExecutionResult(
                            status=ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                            error=diag,
                        )
                    if res_result.status in [ResolutionStatus.AMBIGUOUS, ResolutionStatus.UNAVAILABLE]:
                        msg = res_result.clarification_message or "Context resolution required."
                        results = [(action_cmd, msg)]
                        return ExecutionResult(
                            status=ExecutionStatus.FAILED,
                            message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                            failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                        )
                    resolved_intents.append(r_intent)

                # Boundary validation: verify all intents to plan have explicitly authorized goals
                is_goals_valid, goal_err = self._validate_intents_supported(resolved_intents)
                if not is_goals_valid:
                    results = [(action_cmd, goal_err)]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED
                    )

                if is_controller_mode:
                    for r_i in resolved_intents:
                        if r_i.goal in self._CLOSE_FREEZE_GOALS:
                            results = [(action_cmd, "Close actions are disabled in development mode.")]
                            return ExecutionResult(
                                status=ExecutionStatus.BLOCKED,
                                message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                                failure_category=FailureCategory.SAFETY_BLOCKED
                            )

                # Create plan and validate whole sequence preflight
                plan = self.planner.create_plan(resolved_intents)
                is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
                if not is_valid:
                    results = [(action_cmd, val_msg)]
                    return ExecutionResult(
                        status=val_status or ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i),
                        failure_category=val_cat or FailureCategory.ACTION_VALIDATION_FAILED
                    )

                prepared_steps.append((action_cmd, plan, resolved_intents))

            # Phase 2b (M8.1): whole-chain authorization before the first side effect. A step the engine policy
            # is certain to deny (e.g. "focus Notepad" without the focus capability) rejects the whole chain
            # now, instead of after earlier steps already changed the desktop. Deferred contextual steps are
            # checked by the capability their goal maps to. execute_plan still re-checks every plan.
            for i, (action_cmd, pre_plan, pre_intents) in enumerate(prepared_steps, 1):
                auth_ok, auth_status, auth_msg = self._prevalidate_chain_step_authorization(pre_plan, pre_intents)
                if not auth_ok:
                    results = [(action_cmd, auth_msg)]
                    return ExecutionResult(
                        status=auth_status,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i)
                        + "\nNothing was run: the chain was rejected before its first step.",
                        failure_category=(FailureCategory.SAFETY_BLOCKED if auth_status == ExecutionStatus.BLOCKED
                                          else FailureCategory.ACTION_VALIDATION_FAILED),
                    )

            # Phase 2c (M8.2): bind every contextual step ("close it") to the earlier step it refers to,
            # before the first side effect. A pronoun may only refer to an app this chain launches; any
            # other antecedent (website, file, explicit close/window step) rejects the chain now.
            bindings, bind_err = self._bind_chain_contextual_steps(prepared_steps)
            if bind_err is not None:
                bad_index, bad_msg = bind_err
                results = [(prepared_steps[bad_index - 1][0], bad_msg)]
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=self._format_partial_failure(results, total_actions, failed_step_index=bad_index)
                    + "\nNothing was run: the chain was rejected before its first step.",
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                )

            no_effect = self._find_move_without_effect(prepared_steps, bindings)
            if no_effect is not None:
                bad_index, bad_msg = no_effect
                results = [(prepared_steps[bad_index - 1][0], bad_msg)]
                return ExecutionResult(
                    status=ExecutionStatus.FAILED,
                    message=self._format_partial_failure(results, total_actions, failed_step_index=bad_index)
                    + "\nNothing was run: the chain was rejected before its first step.",
                    failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                )

            # Phase 2d (M10): the user approves the whole chain once, before its first step.
            approval, (_ok, perm_status, perm_category, perm_msg) = self.execution_engine.request_chain_approval(
                prepared_steps, bindings, {number: window.hwnd for number, window in known_windows.items()}
            )
            if approval is None:
                return ExecutionResult(status=perm_status, message=perm_msg, failure_category=perm_category,
                                       error=perm_msg)

            for i, window in known_windows.items():  # looked up again now, and once more by each step
                _intent, found = self._resolve_intent(prepared_steps[i - 1][2][0], window)
                if found.status is not ResolutionStatus.RESOLVED:
                    results = [(prepared_steps[i - 1][0], found.clarification_message or "Its window changed.")]
                    return ExecutionResult(
                        status=ExecutionStatus.FAILED,
                        message=self._format_partial_failure(results, total_actions, failed_step_index=i)
                        + "\nNothing was run: the chain was rejected before its first step.",
                        failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
                    )

            # Phase 3: Sequential Execution (reached ONLY when 100% of steps are prepared and approved)
            self._chain_context = ExecutionContext()
            # M8.2: identity of what each verified step opened or acted on (index -> {"pids", "hwnds"}).
            launch_identity: Dict[int, Dict[str, Any]] = {}
            executed_results = []
            all_action_results = []
            all_observations = []
            all_verification_results = []
            # M8: per-step record for honest chain status, the chain summary and the chain trace.
            step_log: List[Dict[str, Any]] = []
            # M8 (audit HIGH-1): once any step was only partly verified, no later deferred contextual step
            # ("close it") may run, however many independent steps sit in between: its target is resolved
            # from context that the partly verified step may have left wrong.
            partial_seen = False

            def _chain_stop(step_status, step_category, error=None):
                status = self._chain_stop_status(step_log, step_status)
                if step_log and step_log[-1].get("held"):
                    # INFO-6: a held step never ran, so it is not reported as "Failed".
                    message = self._format_held_stop(executed_results, total_actions)
                else:
                    message = self._format_partial_failure(executed_results, total_actions)
                message += self._format_chain_step_summary(step_log, actions)
                self._record_chain_trace(actions, step_log, status, step_category)
                return ExecutionResult(
                    status=status,
                    message=message,
                    failure_category=step_category,
                    action_results=all_action_results,
                    observations=all_observations,
                    verification_results=all_verification_results,
                    error=error,
                )

            for i, (action_cmd, pre_plan, pre_intents) in enumerate(prepared_steps, 1):
                step_msg = f"[Step {i}/{total_actions}] {action_cmd}"
                print(step_msg)
                step_before = self._engine_trace_ids()

                # If plan was deferred because it was contextual (e.g. "close it")
                if pre_plan is None or i in known_windows:
                    if partial_seen and i not in known_windows:
                        held_msg = ("Not run: this step depends on an earlier step that could only be partly "
                                    "verified.")
                        executed_results.append((action_cmd, held_msg))
                        self._log_chain_step(step_log, i, action_cmd, None, None, step_before, dispatched=False,
                                             held=True)
                        return _chain_stop(ExecutionStatus.PARTIAL, None)
                    expected_identity = None
                    goal_of_step = getattr(pre_intents[0], "goal", None) if pre_intents else None
                    context = self.context_store.get_context()
                    used_before = context.last_used_window
                    window = known_windows.get(i) or self._if_in_front(known_windows.get(bindings.get(i)))
                    if window is not None:
                        expected_identity = {"pids": [], "hwnds": [window.hwnd]}
                    elif i in bindings:
                        antecedent = bindings[i]
                        expected_identity = self._wait_for_opened_window(
                            launch_identity.get(antecedent), closes=goal_of_step not in self._WINDOW_ACTION_FAMILY)
                        if not expected_identity or not (expected_identity.get("pids") or expected_identity.get("hwnds")):
                            # The antecedent ran, but ARC has no verified PID for what it opened, so the
                            # window this step would act on cannot be tied to it: refuse before dispatch.
                            msg = (f"Cannot confirm which window step {antecedent} opened, so '{action_cmd}' "
                                   f"was not run: {(expected_identity or {}).get('why') or self._HANDED_OFF}. "
                                   f"Once its window is open, you can type this step with the app's name; note that "
                                   f"'close <app>' closes every window of that app.")
                            executed_results.append((action_cmd, msg))
                            self._log_chain_step(step_log, i, action_cmd, ExecutionStatus.FAILED,
                                                 FailureCategory.ACTION_VALIDATION_FAILED, step_before,
                                                 dispatched=False)
                            return _chain_stop(ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)
                        self._note_window_behind_arc(expected_identity)
                    selection_before = getattr(self, "pending_selection", None)
                    step_res = None
                    try:
                        with self.execution_engine.approval_scope(approval, i, expected_identity):
                            step_res = self._execute_single_action_structured(action_cmd, step_index=i,
                                                                              expected_identity=expected_identity,
                                                                              window=window)
                    finally:
                        if not getattr(getattr(step_res, "execution_result", None), "action_results", None):
                            # The step did not run, so a window noted only for it is not what a later "it" means.
                            context.last_used_window = used_before if step_res is not None else None
                    selection_after = getattr(self, "pending_selection", None)
                    # INFO-7: a step that only asked the user to pick a file dispatched nothing, so it must
                    # never be listed as "Already done (verified)".
                    prompted_only = selection_after is not None and selection_after is not selection_before
                    executed_results.append((action_cmd, step_res.message))
                    step_status = step_res.execution_status or (
                        ExecutionStatus.SUCCESS if step_res.success else ExecutionStatus.FAILED
                    )
                    self._log_chain_step(step_log, i, action_cmd, step_status, step_res.failure_category,
                                         step_before, dispatched=False if prompted_only else None)
                    if not step_res.success:
                        return _chain_stop(step_status, step_res.failure_category)
                    if i not in bindings and goal_of_step in self._ABOUT_IT:
                        launch_identity[i] = self._launch_identity_from_result(step_res.execution_result)
                    if i < total_actions:
                        time.sleep(0.5)
                    continue

                primary_intent = pre_intents[0] if pre_intents else None
                goal = primary_intent.goal if primary_intent else None

                # Require activation for commands other than activate/exit
                if self.state == self.STATE_INACTIVE and goal not in [IntentParser.INTENT_ACTIVATE, IntentParser.INTENT_EXIT]:
                    executed_results.append((action_cmd, "ARC is offline. Type 'start' to activate."))
                    self._log_chain_step(step_log, i, action_cmd, ExecutionStatus.FAILED,
                                         FailureCategory.ACTION_VALIDATION_FAILED, step_before, dispatched=False)
                    return _chain_stop(ExecutionStatus.FAILED, FailureCategory.ACTION_VALIDATION_FAILED)

                if goal == IntentParser.INTENT_ACTIVATE:
                    self.state = self.STATE_ACTIVE
                    executed_results.append((action_cmd, "ARC online. Awaiting commands."))
                    self._log_chain_step(step_log, i, action_cmd, ExecutionStatus.SUCCESS, None, step_before,
                                         dispatched=False)
                    continue
                if goal == IntentParser.INTENT_EXIT:
                    self.state = self.STATE_INACTIVE
                    executed_results.append((action_cmd, "Shutting down. Goodbye."))
                    self._log_chain_step(step_log, i, action_cmd, ExecutionStatus.SUCCESS, None, step_before,
                                         dispatched=False)
                    break

                windows_before, last_used = self._open_window_handles(), self._forget_last_used_window()
                with self.execution_engine.approval_scope(approval, i):
                    res = self._execute_plan_safely(pre_plan)
                self._remember_last_used_window(res, pre_intents, windows_before, last_used,
                                                look_for_window=i == total_actions)
                all_action_results.extend(res.action_results)
                all_observations.extend(res.observations)
                all_verification_results.extend(res.verification_results)
                executed_results.append((action_cmd, res.message))
                self._log_chain_step(step_log, i, action_cmd, res.status or ExecutionStatus.FAILED,
                                     res.failure_category, step_before)

                if res.status == ExecutionStatus.PARTIAL:
                    # M8 (owner decision): a step that ran but was only partly verified (e.g. a website whose
                    # exact URL cannot be confirmed) does not stop the chain for independent steps: they were
                    # fully planned and validated in Phase 2 without reference to this step's outcome. Any
                    # later deferred contextual step ("close it") is held (see partial_seen above).
                    partial_seen = True
                    if pre_intents:
                        self.context_store.update_from_execution(res, pre_intents[0])
                    if i < total_actions:
                        time.sleep(0.5)
                    continue

                if not res.success or res.status != ExecutionStatus.SUCCESS:
                    return _chain_stop(res.status or ExecutionStatus.FAILED, res.failure_category, error=res.error)

                # Phase 4: Context Update from execution
                if pre_intents:
                    self.context_store.update_from_execution(res, pre_intents[0])
                identity = self._launch_identity_from_result(res)
                if identity is not None:
                    if windows_before is not None:
                        identity["windows_before"] = windows_before
                    launch_identity[i] = identity

                if i < total_actions:
                    time.sleep(0.5)

            partial_steps = [s for s in step_log if s["status"] == ExecutionStatus.PARTIAL]
            if partial_steps:
                # Every step ran, but at least one could only be partly verified: never report SUCCESS.
                self._record_chain_trace(actions, step_log, ExecutionStatus.PARTIAL, None)
                skipped_after_exit = list(actions[len(step_log):])
                ran = (f"Ran all {total_actions} steps" if not skipped_after_exit
                       else f"Ran {len(step_log)} of {total_actions} steps")
                message = (
                    f"\n[PARTIAL] {ran}; "
                    f"{len(partial_steps)} could only be partly verified: "
                    + "; ".join(s["command"] for s in partial_steps)
                )
                if skipped_after_exit:
                    # LOW-3: the exit skip is reported on the PARTIAL path too.
                    message += "\nNot run (ARC was told to exit): " + "; ".join(skipped_after_exit)
                return ExecutionResult(
                    status=ExecutionStatus.PARTIAL,
                    message=message,
                    action_results=all_action_results,
                    observations=all_observations,
                    verification_results=all_verification_results,
                )
            self._record_chain_trace(actions, step_log, ExecutionStatus.SUCCESS, None)
            success_message = self._format_chain_success(executed_results)
            skipped_after_exit = list(actions[len(step_log):])
            if skipped_after_exit:
                # An 'exit' step ended the chain on purpose; say which steps it skipped instead of
                # implying the whole chain ran.
                success_message += "\nNot run (ARC was told to exit): " + "; ".join(skipped_after_exit)
            return ExecutionResult(
                status=ExecutionStatus.SUCCESS,
                message=success_message,
                action_results=all_action_results,
                observations=all_observations,
                verification_results=all_verification_results
            )

        finally:
            self._chain_context = None
            if is_outermost:
                self._request_proposals = None
                self._request_failures = None

    def _format_chain_success(self, results: list) -> str:
        total = len(results)
        return f"\n[SUCCESS] Completed {total} action{'s' if total > 1 else ''} successfully"

    @staticmethod
    def _format_held_stop(results: list, total: int) -> str:
        """Header for a chain that stopped *before* a step it held (M8): nothing failed at that step."""
        held_action, held_msg = results[-1]
        completed = len(results) - 1
        summary = f"\n[WARNING] Chain stopped before step {len(results)} of {total}\n"
        summary += f"Completed: {completed} action{'s' if completed != 1 else ''}\n"
        summary += f"Held: {held_action}\n"
        summary += f"Reason: {held_msg}"
        return summary

    def _format_partial_failure(self, results: list, total: int, failed_step_index: Optional[int] = None) -> str:
        completed = len(results) - 1 if failed_step_index is None else 0
        failed_action, failed_msg = results[-1]
        step_num = failed_step_index if failed_step_index is not None else len(results)
        summary = f"\n[WARNING] Chain stopped at step {step_num} of {total}\n"
        summary += f"Completed: {completed} action{'s' if completed != 1 else ''}\n"
        summary += f"Failed: {failed_action}\n"
        summary += f"Reason: {failed_msg}"
        return summary

    _DEFERRED_CLOSE_CAPABILITIES = ("AppClose", "WindowClose")

    # ---- M8.2: contextual chain steps bound to the step they refer to ------------------------------------

    def _find_verbless_step_after_other_action(self, actions: list) -> Optional[int]:
        """1-based index of the first step that names only a thing to open right after a close, window, file or search step."""
        previous_goal = None
        for index, step in enumerate(actions, 1):
            intent = self.intent_parser.parse(step)
            words = " ".join(step.lower().split())
            verbless = (
                intent.goal in {"OPEN_TARGET", "OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE"}
                and not any(words.startswith(verb + " ") for verb in self._OPEN_VERBS)
            )
            if verbless and previous_goal in (
                self._CLOSE_ACTION_FAMILY | self._WINDOW_ACTION_FAMILY | FILE_GOALS | SEARCH_GOALS
            ):
                return index
            previous_goal = intent.goal
        return None

    # The same window command about "it".
    _ABOUT_IT = {
        "FOCUS_WINDOW": "focus it", "MINIMIZE_WINDOW": "minimize it", "MAXIMIZE_WINDOW": "maximize it",
        "RESTORE_WINDOW": "restore it", "MOVE_WINDOW": "move it to {x} {y}",
        "RESIZE_WINDOW": "resize it to {width}x{height}",
    }

    def _name_the_new_window(self, actions: List[str]) -> List[str]:
        """
        "open notepad then maximize notepad": while Notepad isn't open, the second step can only mean the window that the
        first one opens, so it becomes "maximize it" and gets the same checks. That is done only if the step directly
        after the open, or after other steps like this one, names the same known app. If the app has a window already,
        or that cannot be told, the step stays as typed. A close is never changed: "close notepad" means every Notepad.
        """
        result, opened = [], None
        for command in actions:
            intent = self.intent_parser.parse(command)
            goal, entities = getattr(intent, "goal", None), getattr(intent, "entities", None) or {}
            name = entities.get("target") or entities.get("target_app")
            process = _resolve_process_name(name) if isinstance(name, str) else None
            if goal in ("OPEN_APP", "OPEN_TARGET"):
                opened = process.lower() if process else None
            elif goal in self._ABOUT_IT and name == "it":
                pass  # still about the same window
            elif goal in self._ABOUT_IT and process and process.lower() == opened:
                about_it = self._ABOUT_IT[goal].format_map(entities)
                again = self.intent_parser.parse(about_it)
                if (again.goal, again.entities) == (goal, {**entities, "target": "it"}) and not self._has_window(name):
                    command = about_it
                else:
                    opened = None
            else:
                opened = None
            result.append(command)
        return result

    def _has_window(self, name: str) -> bool:
        """The named app has a window now, or that cannot be told."""
        try:
            return WindowFocusAction(name, self.window_resolver).is_target_open()
        except Exception:
            return True

    def wait_for_windows(self, apps: Sequence[str], seconds: float = 20.0) -> List[str]:
        """
        Looks until every app in ``apps`` has a window, and returns those that still have none. Read-only: a command that
        follows finds its windows itself and asks as usual.
        """
        missing = list(apps)
        for look in range(int(seconds / self._APPS_INTERVAL)):
            if look:
                time.sleep(self._APPS_INTERVAL)
            missing = [app for app in apps if not self._shows_window(app)]
            if not missing:
                break
        return missing

    def _shows_window(self, app: str) -> bool:
        try:
            wanted = WindowFocusAction(app, self.window_resolver)
            return wanted.open_window() is not None or bool(wanted.fitting_windows())
        except Exception:
            return False

    _APPS_INTERVAL = 0.5

    def _open_window_handles(self) -> Optional[frozenset]:
        try:
            return frozenset(w.hwnd for w in self.window_resolver.enumerate_windows())
        except Exception:
            return None

    _NEW_WINDOW_CHECKS, _NEW_WINDOW_INTERVAL = 150, 0.1  # a home computer can need many seconds to start an app
    _OLD_WINDOW_CHECKS = 50  # looks in a row before a window that was open before, or never settles, is taken
    _HANDED_OFF = "Windows did not tell ARC which program it started"
    _SETTLED_AFTER = 10  # looks in a row at which a new Store window has the same size, place and state

    def _wait_for_opened_window(self, identity: Optional[Dict[str, Any]],
                                closes: bool = True) -> Optional[Dict[str, Any]]:
        """
        What an app launch opened, once its window is in front, or after about 15 seconds ``identity`` as it was, with
        ``why``; the checks that follow then refuse. Read-only.

        ARC cannot follow a Store app by process, because Windows starts it and one shared program owns its window. Its
        window is accepted if it is in front, Windows says that it shows the app that ARC opened, and it is new. A
        window that was open before is accepted only after about five seconds, if it is still the app's only one: until
        then a new one may be on its way. Windows can keep further, hidden windows of the app; those don't count. A step
        that ``closes`` something never gets such a window.

        The app can also open behind ARC's own window, because Windows lets only some programs come to the front (seen
        with Settings on a home computer). Then its one new window, or else its only one, counts as if it were in front.
        That applies only while the window in front is certain to be ARC's own.

        A Store app that is still starting puts its window back to the size it had before, which undoes a step that ran
        too early (seen with Settings on Windows). So any other step waits until the new window stays as it is for
        about a second. That makes this unlikely, not impossible.
        """
        if not identity or identity.get("hwnds"):
            return identity
        pids, app_id = identity.get("pids") or [], identity.get("store_app_id")
        before = identity.get("windows_before")
        shown_again = None  # an old window that is in front and the app's only one, at the last look
        new, last_look, unchanged, usable = None, None, 0, 0
        for look_number in range(1, self._NEW_WINDOW_CHECKS + 1):
            shown_again = new = front = None
            shown: list = []
            try:
                front = self.window_resolver.get_foreground_window()
                if front is not None and front.pid in pids:
                    return identity
                behind_arc = front is not None and self.window_resolver.is_own_window(front) is True
                if pids and look_number >= self._OLD_WINDOW_CHECKS:
                    its = [w.hwnd for w in self.window_resolver.enumerate_windows()
                           if w.pid in pids and w.is_visible and w.title.strip() and not is_app_popup(w)]
                    if its:  # open behind another window; the step's own checks decide
                        return {"pids": [], "hwnds": its} if behind_arc and len(its) == 1 else identity
                if front is not None and app_id and not pids and before is not None:
                    windows = [w for w in self.window_resolver.enumerate_windows()
                               if w.is_visible and (self.window_resolver.get_store_app_id(w) or "").lower() == app_id.lower()]
                    shown = [w.hwnd for w in windows]
                    if behind_arc:
                        only = [w for w in windows if w.hwnd not in before] or windows
                        front = only[0] if len(only) == 1 else front
                    if front.hwnd in shown and front.hwnd not in before:
                        new = {"pids": [], "hwnds": [front.hwnd]}
                        look = (front.hwnd, front.display_state, front.x, front.y, front.width, front.height)
                        unchanged = unchanged + 1 if look == last_look else 0
                        last_look = look
                        if (closes and not behind_arc) or unchanged >= self._SETTLED_AFTER:
                            return new
                    if shown == [front.hwnd]:
                        shown_again = front.hwnd
            except Exception:
                return {**identity, "why": "ARC could not read the open windows"}
            usable = usable + 1 if new is not None or shown_again is not None else 0
            if usable >= self._OLD_WINDOW_CHECKS:
                break
            time.sleep(self._NEW_WINDOW_INTERVAL)
        if new is not None:
            return new
        if shown_again is not None and not closes:
            return {"pids": [], "hwnds": [shown_again]}
        return {**identity, "why": self._why_no_window(app_id, front, shown, before)}

    def _note_window_behind_arc(self, identity: Dict[str, Any]) -> None:
        """
        With ARC's own window in front, "it" is the window noted as used last (ContextResolver). So the one window that
        an earlier step of this chain opened or used is noted, and the step's own checks look at it again.
        """
        hwnds = identity.get("hwnds") or []
        if len(hwnds) != 1:
            return
        try:
            window = self.window_resolver.get_window_by_hwnd(hwnds[0])
        except Exception:
            window = None
        if window is not None:
            self.context_store.get_context().last_used_window = LastUsedWindow(
                app=None, hwnd=window.hwnd, pid=window.pid, process_name=window.process_name)

    def _why_no_window(self, app_id: Any, front: Any, shown: list, before: Any) -> str:
        """What the last look at the windows showed, for the user. Not used when ARC knows the process."""
        seconds = round(self._NEW_WINDOW_CHECKS * self._NEW_WINDOW_INTERVAL)
        in_front = f"'{front.title}' is in front" if front is not None else "no window is in front"
        if not app_id or before is None:
            return self._HANDED_OFF
        if not shown:
            if is_starting_store_app(front):
                return f"after {seconds} seconds Windows still did not say which app the window in front belongs to"
            return f"ARC saw no window of it within {seconds} seconds ({in_front})"
        if front is None or front.hwnd not in shown:
            return f"its window is open, but not in front ({in_front})"
        if len(shown) > 1:
            return "it has several windows that were open before"
        return "its window was already open before this command, and ARC does not close such a window as 'it'"

    def _find_move_without_effect(self, prepared_steps: list, bindings: Dict[int, int]) -> Optional[Tuple[int, str]]:
        """
        The first step (1-based) that moves or resizes a window which is certain to be maximized or minimized by then,
        and why that can't work. Windows refuses such a step, so the command is rejected before anything runs. What an
        earlier step may have changed counts as unknown; WindowMoveAction checks again just before it acts.
        """
        known: Dict[Any, Any] = {}  # window -> its state after the steps so far, None: unknown
        may_have_changed = False    # an earlier step may have changed windows that it does not name
        for k, (_command, plan, intents) in enumerate(prepared_steps, 1):
            if plan is None:
                steps = [(getattr(intents[0], "goal", None) if intents else None, ("step", bindings.get(k, k)))]
                may_have_changed = True  # it may be a window that another step names
            else:
                steps = [(type(action), getattr(action, "resolved_hwnd", None)) for action in plan.actions]
            for kind, window in steps:
                # "it" and a name may mean the same window, so what is known under the other kind of key may be outdated.
                known = {w: state for w, state in known.items() if type(w) is type(window)}
                if kind in (WindowMoveAction, WindowResizeAction, "MOVE_WINDOW", "RESIZE_WINDOW"):
                    state = known.get(window)
                    if window not in known and not may_have_changed:
                        try:
                            state = self.window_resolver.get_window_by_hwnd(window).display_state
                        except Exception:
                            state = None
                    if state in (WindowDisplayState.MAXIMIZED, WindowDisplayState.MINIMIZED):
                        verb = "move" if kind in (WindowMoveAction, "MOVE_WINDOW") else "resize"
                        return k, f"The window is {state.value.lower()}. Restore it first, then {verb} it."
                elif kind in (WindowMaximizeAction, "MAXIMIZE_WINDOW"):
                    known[window] = WindowDisplayState.MAXIMIZED
                elif kind in (WindowMinimizeAction, "MINIMIZE_WINDOW"):
                    known[window] = WindowDisplayState.MINIMIZED
                elif kind in (WindowRestoreAction, WindowFocusAction, "RESTORE_WINDOW", "FOCUS_WINDOW"):
                    known[window] = None
                elif kind not in (AppCloseAction, WindowCloseAction):
                    known, may_have_changed = {}, True
        return None

    def _bind_chain_contextual_steps(self, prepared_steps: list):
        """
        Map each deferred contextual step (1-based index) to the app-launch step it refers to: the nearest
        earlier step that is not an ARC state change ('start'); a contextual antecedent passes its own
        binding on. A contextual step with no earlier step stays unbound (it refers to context from before
        the chain, which is fixed when the chain starts). Returns (bindings, None) or ({}, (index, reason)).
        """
        bindings: Dict[int, int] = {}
        for k, (cmd_k, plan_k, intents_k) in enumerate(prepared_steps, 1):
            if plan_k is not None:
                continue
            goal_k = getattr(intents_k[0], "goal", None) if intents_k else None
            if goal_k not in (self._CLOSE_ACTION_FAMILY | self._WINDOW_ACTION_FAMILY):
                # Only steps that act on a window or close something are bound; a contextual open
                # ("open it") keeps its existing context resolution.
                continue
            if not self.context_resolver.binds_live_foreground_window(intents_k[0]):
                # Audit LOW-2: "close the last app" / "close that app" resolve from stored context by name,
                # which can never be tied to one window, so they are rejected before anything runs.
                return {}, (k, f"'{cmd_k}' would pick its target by name from earlier context, which cannot be "
                               f"tied to one window. Use 'close it', or name the window by its title.")
            j = k - 1
            while j >= 1 and self._is_chain_state_step(prepared_steps[j - 1]):
                j -= 1
            if j < 1:
                continue
            cmd_j, plan_j, intents_j = prepared_steps[j - 1]
            if plan_j is None:
                if j in bindings:
                    bindings[k] = bindings[j]
                    continue
                goal_j = getattr(intents_j[0], "goal", None) if intents_j else None
                if goal_j in self._ABOUT_IT:
                    # "maximize it then minimize it": the very window that step j is found to have acted on.
                    bindings[k] = j
                    continue
                return {}, (k, f"'{cmd_k}' refers to step {j} ('{cmd_j}'), which itself has no app it refers "
                               f"to in this chain. Name the target explicitly.")
            if self._antecedent_kind(plan_j) is not None:
                bindings[k] = j
                continue
            return {}, (k, f"'{cmd_k}' refers to step {j} ('{cmd_j}'), but 'it' can only refer to an app "
                           f"launched, or a window focused, moved or resized, earlier in the same command. "
                           f"Name the target explicitly.")
        return bindings, None

    @staticmethod
    def _is_chain_state_step(step) -> bool:
        _cmd, plan, intents = step
        if plan is None or not intents:
            return False
        return getattr(intents[0], "goal", None) == IntentParser.INTENT_ACTIVATE

    @staticmethod
    def _antecedent_kind(plan: Any) -> Optional[str]:
        """'launch' for a single AppLaunchAction plan, 'window' for a single non-close window action
        (exact type, no subclasses), otherwise None: nothing else can be what 'it' refers to."""
        from actions import (AppLaunchAction, WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction,
                             WindowRestoreAction, WindowMoveAction, WindowResizeAction)
        try:
            acts = list(getattr(plan, "actions", None) or [])
        except Exception:
            return None
        if len(acts) != 1:
            return None
        kind = type(acts[0])
        if kind is AppLaunchAction:
            return "launch"
        if kind in (WindowFocusAction, WindowMinimizeAction, WindowMaximizeAction, WindowRestoreAction,
                    WindowMoveAction, WindowResizeAction):
            return "window"
        return None

    def _forget_last_used_window(self) -> Optional[LastUsedWindow]:
        """Called before a step runs, so that an error on the way can't leave an older window as "it"."""
        context = self.context_store.get_context()
        last_used, context.last_used_window = context.last_used_window, None
        return last_used

    def _remember_last_used_window(self, result: Any, intents: Any, windows_before: Optional[frozenset],
                                   last_used: Optional[LastUsedWindow], look_for_window: bool = True) -> None:
        """
        Keep what "it" means for the next command: one window that is there now. A step that ran and leaves no certain
        window (a website, a file, a close, a failure) leaves nothing, so that "it" never means something older. A step
        that was refused before it ran keeps ``last_used``.
        """
        context = self.context_store.get_context()
        if not getattr(result, "action_results", None):
            context.last_used_window = last_used
            return
        intent = intents[0] if intents and len(intents) == 1 else None
        identity = self._launch_identity_from_result(result)
        if intent is None or identity is None:
            return
        app = window = None
        try:
            if intent.goal in (IntentParser.INTENT_OPEN_APP, IntentParser.INTENT_OPEN_TARGET):
                app = intent.entities.get("target_app") or intent.entities.get("target")
                if look_for_window and app and windows_before is not None:
                    window = self._find_opened_window(app, identity, windows_before)
            elif intent.goal in self._WINDOW_ACTION_FAMILY and identity["hwnds"]:
                window = self.window_resolver.get_window_by_hwnd(identity["hwnds"][0])
        except Exception:
            window = None
        if window is not None:
            context.last_used_window = LastUsedWindow(
                app=app, hwnd=window.hwnd, pid=window.pid, process_name=window.process_name)
        elif app:
            context.last_used_window = LastUsedWindow(app=app)

    _OPENED_WINDOW_CHECKS, _OPENED_WINDOW_STABLE = 50, 3  # looks, _NEW_WINDOW_INTERVAL apart

    def _find_opened_window(self, app: str, identity: Dict[str, Any], before: frozenset) -> Optional[Any]:
        """
        The one new window of the app that ARC just started, or None after about five seconds. Read-only. It must be the
        only one for a few looks in a row, because an app can show a start picture first.
        """
        pids, app_id = identity.get("pids") or [], (identity.get("store_app_id") or "").lower()
        if not pids and not app_id:
            return None
        last = None
        same = 0
        for _ in range(self._OPENED_WINDOW_CHECKS):
            found = []
            for w in self.window_resolver.enumerate_windows():
                if w.hwnd in before or not w.is_visible or not w.title.strip() or not w.process_name \
                        or is_app_popup(w):
                    continue
                if app_id:
                    if (self.window_resolver.get_store_app_id(w) or "").lower() == app_id:
                        found.append(w)
                elif w.pid in pids and self.context_resolver._matches_window_identity(app, w):
                    found.append(w)
            only = found[0].hwnd if len(found) == 1 else None
            same = same + 1 if only is not None and only == last else 0
            last = only
            if only is not None and same + 1 >= self._OPENED_WINDOW_STABLE:
                return found[0]
            time.sleep(self._NEW_WINDOW_INTERVAL)
        return None

    @staticmethod
    def _launch_identity_from_result(res: Any) -> Optional[Dict[str, Any]]:
        """
        Identity of what a verified step opened or acted on: {"pids": verified new PIDs of an app launch,
        "hwnds": the window a window action succeeded on}. None when the step was not SUCCESS or reported
        neither.
        """
        try:
            if getattr(res, "status", None) != ExecutionStatus.SUCCESS:
                return None
            launched_pid = store_app_id = None
            for item in reversed(list(getattr(res, "action_results", None) or [])):
                data = item.get("data") if isinstance(item, dict) else None
                if not isinstance(data, dict):
                    continue
                if data.get("status") == "SUCCESS":
                    hwnd = data.get("hwnd")
                    if isinstance(hwnd, int) and not isinstance(hwnd, bool) and hwnd > 0:
                        return {"pids": [], "hwnds": [hwnd]}
                pid = data.get("launched_pid")
                if launched_pid is None and isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    launched_pid = pid
                if isinstance(data.get("uwp_app_id"), str) and data["uwp_app_id"]:
                    store_app_id = data["uwp_app_id"]
            if store_app_id:
                return {"pids": [], "hwnds": [], "store_app_id": store_app_id}
            for entry in reversed(list(getattr(res, "observations", None) or [])):
                if not isinstance(entry, dict):
                    continue
                # ExecutionEngine records {"action": name, "telemetry": observer_dict}.
                obs = entry.get("telemetry") if isinstance(entry.get("telemetry"), dict) else entry
                outcome = obs.get("app_launch_outcome")
                if not isinstance(outcome, dict):
                    continue
                new_pids = [p for p in (outcome.get("new_pids") or []) if isinstance(p, int) and not isinstance(p, bool)]
                # Audit LOW-1: only the process ARC itself started counts, and only while it is one of the
                # verified new PIDs (alive after the settle check). Another instance that started during the
                # launch window is also "new" but is never accepted. A launcher stub that handed off to
                # another process (Win11 Store Notepad, UWP apps) leaves no accepted PID: fail closed.
                if launched_pid is not None and launched_pid in new_pids:
                    return {"pids": [launched_pid], "hwnds": []}
                if launched_pid is not None and len(new_pids) == 1:
                    # Audit LOW-7 (Win11): the process ARC started was a launcher stub that handed off and
                    # exited (System32 notepad.exe -> Store Notepad). Accept the handed-off process only when
                    # it is the single verified new process of the expected image; two or more (a concurrent
                    # instance) stay ambiguous and are refused. Residual: if the stub handed off to an
                    # existing process while an unrelated instance started, that instance is the single new
                    # PID; the launch verification itself has the same blind spot (observer M6.4.3 limits).
                    return {"pids": list(new_pids), "hwnds": [], "handoff": True}
                return {"pids": [], "hwnds": []}
        except Exception:
            return None
        return None

    @staticmethod
    def _check_bound_target(intent: Any, expected_identity: Dict[str, Any]) -> Tuple[bool, str]:
        """
        M8.2: a contextual step bound to an earlier step may only act on the window that step acted on (HWND
        match) or a window owned by a process that step launched (PID match). A name or title match is not
        enough: another instance of the same app may already have been open. Window revalidation at dispatch
        (HWND, PID, still foreground) still applies; this check is resolution-time and not atomic with
        dispatch (Win32 TOCTOU, documented).
        """
        pids = set(expected_identity.get("pids") or [])
        hwnds = set(expected_identity.get("hwnds") or [])
        binding = getattr(intent, "_foreground_binding", None)
        pid = getattr(binding, "pid", None) if binding is not None else None
        hwnd = getattr(binding, "hwnd", None) if binding is not None else None
        title = getattr(binding, "title", None) if binding is not None else None
        if binding is None or not isinstance(pid, int) or isinstance(pid, bool) \
                or not isinstance(hwnd, int) or isinstance(hwnd, bool):
            return False, ("'it' must resolve to the window of the app launched earlier in this command, "
                           "but no window identity was bound. Name the target explicitly.")
        if hwnd not in hwnds and pid not in pids:
            return False, (f"'it' resolved to the foreground window '{title}' (PID {pid}), which is not the app "
                           f"launched earlier in this command. This step was not run.")
        return True, ""

    def _prevalidate_chain_step_authorization(self, plan: Any, intents: Any) -> Tuple[bool, ExecutionStatus, str]:
        """
        M8.1: can this chain step pass the engine's authorization policy? Fails closed on any error.
        Planned steps: the engine's own freeze + authorization check on every planned action.
        Deferred steps (plan None): the capability the goal maps to in the ActionRegistry; goals with no
        protected capability (opens, ARC state changes) pass here and are fully validated when planned.
        """
        try:
            engine = self.execution_engine
            if plan is not None:
                answer = engine.prevalidate_plan_authorization(plan)
                if not (isinstance(answer, tuple) and len(answer) == 4):
                    return False, ExecutionStatus.FAILED, "Authorization prevalidation returned a malformed answer."
                ok, status, _cat, msg = answer
                if ok is True:
                    return True, ExecutionStatus.SUCCESS, ""
                if not isinstance(status, ExecutionStatus) or status == ExecutionStatus.SUCCESS:
                    status = ExecutionStatus.FAILED
                return False, status, msg if isinstance(msg, str) and msg else "Not authorized by the engine policy."
            for intent in intents or []:
                goal = getattr(intent, "goal", None)
                info = self.action_registry.classify_intent_goal(goal)
                classification = info.get("classification")
                action_name = info.get("action")
                if classification == "system":
                    continue
                if classification != "supported":
                    # Audit LOW-1: a deferred goal that is not a supported capability is rejected now,
                    # never skipped (allowlist, not denylist).
                    return False, ExecutionStatus.FAILED, (
                        f"Deferred step goal '{goal}' is not a supported capability."
                    )
                if action_name in (None, "OpenTargetResolution"):
                    continue
                # Audit INFO: a deferred close ("close it") can run as an app close or a window close, so
                # every capability it can become must be authorized now, whether or not they share a permission.
                candidates = self._DEFERRED_CLOSE_CAPABILITIES if action_name in self._DEFERRED_CLOSE_CAPABILITIES \
                    else (action_name,)
                for candidate in candidates:
                    answer = engine.is_capability_authorized(candidate)
                    if not (isinstance(answer, tuple) and len(answer) == 2 and answer[0] is True):
                        msg = answer[1] if isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[1], str) \
                            else "Authorization prevalidation returned a malformed answer."
                        return False, ExecutionStatus.FAILED, msg
            return True, ExecutionStatus.SUCCESS, ""
        except Exception as exc:
            return False, ExecutionStatus.FAILED, f"Authorization prevalidation failed ({type(exc).__name__})."

    # ---- M8: honest chain outcomes -------------------------------------------------------------------

    _DISPATCH_IMPLYING_STATUSES = (ExecutionStatus.SUCCESS, ExecutionStatus.PARTIAL, ExecutionStatus.NOT_VERIFIED)

    def _log_chain_step(self, step_log: list, index: int, command: str, status: Any, category: Any,
                        before_ids: set, dispatched: Optional[bool] = None, held: bool = False) -> None:
        """
        Record one chain step. trace_ids are the engine traces the step created (none for ARC state changes
        such as 'start'). ``dispatched=False`` is passed for steps that never reach the engine (state changes,
        held steps). Otherwise it is derived (audit LOW-4): the engine records an action step on a trace only
        once the action was dispatched (execute() attempted, M7 J1), so a step whose new engine traces hold no
        action step was rejected before dispatch. If the step created no engine trace at all, an outcome that
        only exists after dispatch (SUCCESS / PARTIAL / NOT_VERIFIED) counts as dispatched; the error is then
        towards "the desktop may have changed", never towards hiding a change.

        ``held=True`` marks a step the chain deliberately did not run (its status is None). Any other step
        whose result carries a status that is not an ExecutionStatus (forged or malformed result) is logged
        as FAILED, never as "not run" (audit LOW-5).
        """
        if held:
            status, category, dispatched = None, None, False
        elif not isinstance(status, ExecutionStatus):
            status = ExecutionStatus.FAILED
        try:
            new_traces = [t for t in self.execution_engine.trace_logger.get_history()
                          if t.execution_id not in before_ids]
        except Exception:
            new_traces = []
        new_ids = [t.execution_id for t in new_traces]
        if dispatched is None:
            engine_traces = [t for t in new_traces
                             if getattr(t, "dispatched", None) is not False and not getattr(t, "chain_steps", None)]
            if engine_traces:
                dispatched = any(getattr(t, "action_traces", None) for t in engine_traces)
            else:
                dispatched = status in self._DISPATCH_IMPLYING_STATUSES
        step_log.append({
            "index": index,
            "command": command,
            "status": status if isinstance(status, ExecutionStatus) else None,
            "category": category if isinstance(category, FailureCategory) else None,
            "dispatched": bool(dispatched),
            "held": bool(held),
            "trace_ids": [] if held else new_ids,
        })

    @staticmethod
    def _chain_stop_status(step_log: list, step_status: Any) -> ExecutionStatus:
        """
        Status of a chain that stopped early. If an earlier step already ran a desktop action that was
        verified or partly verified, the chain changed the desktop, so it is PARTIAL, never FAILED: a FAILED
        result would tell the caller nothing happened while, e.g., Notepad is now open (audit MEDIUM-2 added
        partly verified steps). Otherwise the stopping step's status.
        """
        earlier = step_log[:-1]
        if any(s["dispatched"] and s["status"] in (ExecutionStatus.SUCCESS, ExecutionStatus.PARTIAL)
               for s in earlier):
            return ExecutionStatus.PARTIAL
        return step_status if isinstance(step_status, ExecutionStatus) else ExecutionStatus.FAILED

    @staticmethod
    def _format_chain_step_summary(step_log: list, actions: list) -> str:
        """Per-step lines appended to a stopped chain's message: what is done, what stopped it, what never ran."""
        earlier = step_log[:-1]
        done = [s["command"] for s in earlier if s["dispatched"] and s["status"] == ExecutionStatus.SUCCESS]
        partly = [s["command"] for s in earlier if s["dispatched"] and s["status"] == ExecutionStatus.PARTIAL]
        not_run = [s["command"] for s in step_log if s.get("held")] + list(actions[len(step_log):])
        out = ""
        if done:
            out += "\nAlready done (verified, not undone): " + "; ".join(done)
        if partly:
            out += "\nAlready done (partly verified, not undone): " + "; ".join(partly)
        if not_run:
            out += "\nNot run: " + "; ".join(not_run)
        return out

    def _record_chain_trace(self, actions: list, step_log: list, status: ExecutionStatus,
                            category: Optional[FailureCategory]) -> None:
        """Record the chain-level trace (one per chain that reached execution). Never changes the outcome."""
        try:
            self.execution_engine.trace_logger.record_chain(
                " then ".join(actions), list(actions), step_log, status, category
            )
        except Exception:
            pass

    def _looks_like_website(self, target: str) -> bool:
        t_lower = target.lower()
        return any(t_lower.startswith(p) for p in ['http://', 'https://', 'www.']) or any(tld in t_lower for tld in ['.com', '.org', '.net'])

    CATEGORY_MAP = {
        "text_editor": {
            "keywords": ["text editor", "code editor", "my editor", "an editor", "source editor"],
            "apps": {
                "notepad", "notepad.exe", "vscode", "code", "code.exe", "visual studio code",
                "sublime", "sublime_text", "atom", "notepad++", "wordpad", "wordpad.exe", "vim", "nano"
            }
        },
        "web_browser": {
            "keywords": ["web browser", "browser", "internet browser", "the browser", "a browser", "my browser"],
            "apps": {
                "chrome", "google chrome", "chrome.exe", "msedge", "edge", "microsoft edge",
                "msedge.exe", "firefox", "mozilla firefox", "firefox.exe", "brave", "brave.exe",
                "opera", "opera.exe", "safari"
            }
        },
        "terminal": {
            "keywords": ["terminal", "command line", "command prompt", "console", "cmd", "shell", "powershell"],
            "apps": {
                "cmd", "cmd.exe", "command prompt", "powershell", "powershell.exe",
                "pwsh", "pwsh.exe", "wt", "wt.exe", "windows terminal", "bash"
            }
        },
        "document_viewer": {
            "keywords": ["document viewer", "document reader", "pdf viewer", "pdf reader", "word processor", "document app"],
            "apps": {
                "word", "winword", "winword.exe", "wordpad", "wordpad.exe",
                "acrobat", "acrord32", "foxitreader", "reader"
            }
        },
        "calculator": {
            "keywords": ["calculator", "calc app", "math app"],
            "apps": {
                "calc", "calculator", "calc.exe", "calculatorapp.exe"
            }
        },
        "media_player": {
            "keywords": ["media player", "music player", "video player", "audio player"],
            "apps": {
                "spotify", "vlc", "wmplayer", "musicbee", "foobar2000"
            }
        },
    }

    def _targets_match(self, t1: str, t2: str) -> bool:
        """
        Check if two target strings refer to the same application, file, or website.
        Handles aliases, normalized file paths, and domain comparisons.
        """
        if not t1 or not t2:
            return False
        c1 = t1.strip()
        c2 = t2.strip()
        l1 = c1.lower()
        l2 = c2.lower()

        # 1. Exact string match (case-insensitive)
        if l1 == l2:
            return True

        # 2. Known alias mappings
        for alias_set in self._KNOWN_ALIASES:
            if l1 in alias_set and l2 in alias_set:
                return True

        # 3. Built-in executable resolution via AppResolver
        b1 = self.app_resolver._resolve_builtin(l1)
        b2 = self.app_resolver._resolve_builtin(l2)
        if b1 and b2 and b1.lower() == b2.lower():
            return True

        # 4. Resolved executable path match
        r1 = self.app_resolver.resolve(l1)
        r2 = self.app_resolver.resolve(l2)
        if r1 and r2 and os.path.normcase(os.path.normpath(r1)) == os.path.normcase(os.path.normpath(r2)):
            return True

        # 5. Website / URL match
        if self._looks_like_website(l1) or self._looks_like_website(l2):
            def _extract_domain_and_path(url_str: str) -> Tuple[Optional[str], str]:
                u = url_str.strip()
                if not (u.lower().startswith("http://") or u.lower().startswith("https://")):
                    u = "https://" + u
                try:
                    parsed = urllib.parse.urlparse(u)
                    host = parsed.netloc.lower()
                    if host.startswith("www."):
                        host = host[4:]
                    if ":" in host:
                        host = host.split(":")[0]
                    path = parsed.path.rstrip("/")
                    return host, path
                except Exception:
                    return None, ""

            h1, p1 = _extract_domain_and_path(c1)
            h2, p2 = _extract_domain_and_path(c2)
            if h1 and h2:
                # Different domains must NEVER match (e.g. google.com vs google.org, apple.com vs apple.co)
                if h1 != h2:
                    return False
                # Same domain: paths match, or one is empty/root (e.g. google.com vs https://www.google.com/search)
                if not p1 or not p2 or p1 == p2:
                    return True
                return False

        # 6. File path matching
        is_path1 = bool(os.path.splitdrive(c1)[0] or ("\\" in c1) or ("/" in c1))
        is_path2 = bool(os.path.splitdrive(c2)[0] or ("\\" in c2) or ("/" in c2))
        has_ext1 = bool(os.path.splitext(c1)[1])
        has_ext2 = bool(os.path.splitext(c2)[1])

        if (is_path1 or is_path2 or has_ext1 or has_ext2):
            if is_path1 and is_path2:
                # Both contain directory paths: compare normalized paths
                # Different drives or directories must not match even if basenames are identical!
                norm1 = os.path.normcase(os.path.normpath(c1))
                norm2 = os.path.normcase(os.path.normpath(c2))
                return norm1 == norm2
            elif (not is_path1 and is_path2) or (is_path1 and not is_path2):
                # Legitimate bare filename vs resolved path comparison
                bare = c1 if not is_path1 else c2
                path_str = c2 if not is_path1 else c1
                return os.path.normcase(os.path.basename(path_str)) == os.path.normcase(bare)
            elif not is_path1 and not is_path2 and has_ext1 and has_ext2:
                # Both are bare filenames with extensions
                return os.path.normcase(c1) == os.path.normcase(c2)

        return False

    # Known alias sets for target normalization
    _KNOWN_ALIASES = [
        {"calculator", "calc", "calc.exe", "calculatorapp.exe"},
        {"google chrome", "chrome", "chrome.exe"},
        {"microsoft edge", "ms edge", "edge", "msedge.exe", "msedge"},
        {"visual studio code", "vscode", "vs code", "code", "code.exe"},
        {"microsoft word", "ms word", "word", "winword", "winword.exe"},
        {"paint", "mspaint", "mspaint.exe"},
        {"command prompt", "cmd", "cmd.exe"},
        {"powershell", "powershell.exe", "pwsh", "pwsh.exe"},
        {"notepad", "notepad.exe"},
    ]

    _OPEN_ACTION_FAMILY = {
        "OPEN_TARGET", "OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER", "CREATE_NEW_FILE"
    }
    _CLOSE_ACTION_FAMILY = {
        "CLOSE", "CLOSE_APP", "CLOSE_TAB", "CLOSE_WINDOW", "WINDOW_CLOSE"
    }
    _WINDOW_ACTION_FAMILY = {
        "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW",
        "RESTORE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
    }
    _OPEN_VERBS = ("open", "launch", "start", "run", "execute", "show", "goto", "go to", "visit", "browse", "create")
    _CLOSE_VERBS = ("close", "stop", "terminate", "kill", "quit", "exit", "shut down", "shutdown")
    _WINDOW_VERBS = ("focus", "switch to", "minimize", "maximize", "restore", "move", "resize")

    def _check_action_goal_integrity(
        self, action_cmd: str, user_intent: Optional[Intent], proposal: ReasoningProposal
    ) -> Tuple[bool, Optional[str]]:
        """
        Verify that proposed intent action goals are semantically compatible
        with the user's requested action.
        """
        cmd_lower = action_cmd.strip().lower()

        is_user_close = False
        is_user_open = False
        is_explicit_open = False
        is_user_window = False

        if any(cmd_lower.startswith(v + " ") or cmd_lower == v for v in self._CLOSE_VERBS):
            is_user_close = True
        elif user_intent and user_intent.goal in self._CLOSE_ACTION_FAMILY:
            is_user_close = True
        elif user_intent and user_intent.goal in self._WINDOW_ACTION_FAMILY:
            is_user_window = True
        elif any(cmd_lower.startswith(v + " ") or cmd_lower == v for v in self._WINDOW_VERBS) and not any(
            cmd_lower.startswith(pfx) for pfx in ("restore workspace", "restore dev", "restore environment", "restore system", "restore session")
        ):
            is_user_window = True
        elif any(cmd_lower.startswith(v + " ") or cmd_lower == v for v in self._OPEN_VERBS):
            is_user_open = True
            is_explicit_open = True
        elif user_intent and user_intent.goal in self._OPEN_ACTION_FAMILY:
            words = cmd_lower.split()
            first_w = words[0] if words else ""
            is_abstract = any(cmd_lower.startswith(pfx) for pfx in ("prepare ", "setup ", "set up ", "configure ", "clean up ", "cleanup ", "organize ", "initialize ", "restart ", "restore ", "reset "))
            is_bare_target = (
                self.app_resolver.is_known_app_or_browser(cmd_lower)
                or self.file_resolver.resolve(cmd_lower) is not None
                or self._looks_like_website(cmd_lower)
            )
            if is_abstract or is_bare_target or len(words) == 1:
                is_user_open = True
            else:
                return False, f"Unsupported or ambiguous action verb '{first_w}'. ARC cannot map this action."

        if is_tab_close_command(action_cmd) or self.intent_parser._is_tab_close_phrase(action_cmd) or (user_intent and user_intent.goal == IntentParser.INTENT_CLOSE_TAB):
            return False, (
                "Unsupported action goal 'CLOSE_TAB'. ARC recognizes this intent syntax, "
                "but individual browser tab closing is not supported."
            )

        for p_intent in proposal.proposed_intents:
            if not p_intent or not hasattr(p_intent, "goal") or not p_intent.goal:
                return False, "Malformed or empty proposed intent."
            p_goal = str(p_intent.goal).strip()
            if p_goal.upper() in ["UNKNOWN", "NEGATED"]:
                return False, f"Invalid intent goal '{p_goal}' cannot be planned."
            info = self.action_registry.classify_intent_goal(p_goal)
            if info.get("classification") == "unsupported_recognized":
                return False, f"Unsupported action goal '{p_goal}'. ARC does not authorize this capability."
            if p_goal.upper() not in {g.upper() for g in self._ALL_AUTHORIZED_GOALS}:
                return False, f"Unsupported action goal '{p_goal}'. ARC does not authorize this capability."
            if re.search(r"\btabs?\b", cmd_lower) and p_goal.upper() in self._CLOSE_ACTION_FAMILY:
                return False, (
                    "Unsupported tab close request: ARC cannot convert browser tab commands into application or window closes."
                )

            if is_user_open:
                if p_goal in self._CLOSE_ACTION_FAMILY or p_goal.upper() in {g.upper() for g in self._AUTHORIZED_CLOSE_GOALS}:
                    return False, (
                        f"Proposed action '{p_goal}' conflicts with user open/launch command '{action_cmd}'."
                    )
                if is_explicit_open and p_goal.upper() in {g.upper() for g in self._WINDOW_ACTION_FAMILY}:
                    return False, (
                        f"Proposed action '{p_goal}' conflicts with user open/launch command '{action_cmd}'."
                    )
            elif is_user_close:
                if p_goal in self._OPEN_ACTION_FAMILY or p_goal.upper() in {g.upper() for g in self._AUTHORIZED_OPEN_GOALS}:
                    return False, (
                        f"Proposed action '{p_goal}' conflicts with user close command '{action_cmd}'."
                    )
                if p_goal not in self._CLOSE_ACTION_FAMILY and p_goal.upper() not in {g.upper() for g in self._AUTHORIZED_CLOSE_GOALS}:
                    return False, (
                        f"Proposed action '{p_goal}' is incompatible with user close command '{action_cmd}'."
                    )
            elif is_user_window:
                if p_goal.upper() not in {g.upper() for g in self._WINDOW_ACTION_FAMILY}:
                    return False, (
                        f"Proposed action '{p_goal}' is incompatible with user window command '{action_cmd}'."
                    )

        return True, None

    def _extract_concrete_targets_from_abstract_command(self, cmd_clean: str) -> List[str]:
        """
        Extract concrete application, website, or file targets embedded in an abstract command.
        E.g. 'prepare workspace with notepad' -> ['notepad']
             'setup chrome' -> ['chrome']
             'configure workspace using VS Code' -> ['vs code']
        """
        targets: List[str] = []

        # 1. Preposition phrases: "with <target>", "using <target>", "in <target>", "for <target>"
        prep_matches = re.findall(r'\b(?:with|using|in|for)\s+([a-zA-Z0-9_.\- ]+)', cmd_clean)
        for match in prep_matches:
            cand = match.strip()
            subcands = [s.strip() for s in re.split(r'\b(?:and|,)\b', cand) if s.strip()]
            for sc in subcands:
                if self._is_concrete_target_candidate(sc):
                    targets.append(sc)

        # 2. Direct target following prefix: e.g. "setup chrome", "configure vs code", "prepare notepad"
        abstract_prefixes = ("prepare ", "setup ", "set up ", "configure ", "clean up ", "cleanup ", "organize ", "initialize ", "restart ", "restore ", "reset ")
        for pfx in abstract_prefixes:
            if cmd_clean.startswith(pfx):
                remainder = cmd_clean[len(pfx):].strip()
                if remainder and remainder not in ("workspace", "environment", "dev environment", "project", "system", "everything"):
                    if self._is_concrete_target_candidate(remainder):
                        targets.append(remainder)
                break

        # 3. Check for known application or alias directly present in the command
        if not targets:
            known_terms = [
                "visual studio code", "vs code", "vscode", "google chrome", "chrome",
                "microsoft edge", "edge", "notepad", "calculator", "calc", "word",
                "paint", "cmd", "powershell", "firefox", "brave", "blender"
            ]
            for term in known_terms:
                pattern = r'\b' + re.escape(term) + r'\b'
                if re.search(pattern, cmd_clean):
                    targets.append(term)
                    break

        return targets

    def _is_concrete_target_candidate(self, cand: str) -> bool:
        """Check if candidate string represents an identifiable target entity."""
        c = cand.strip().lower()
        if not c:
            return False
        abstract_terms = {
            "workspace", "environment", "dev environment", "development environment",
            "development workspace", "project", "project for demonstration", "system",
            "everything", "all", "tools"
        }
        if c in abstract_terms:
            return False
        if any(c == term or c.startswith(term + " ") or c.endswith(" " + term) for term in abstract_terms):
            return False
        if self.app_resolver.is_known_app_or_browser(c):
            return True
        if self.app_resolver.resolve(c) is not None:
            return True
        if self._looks_like_website(c):
            return True
        if self.file_resolver.resolve(c) is not None:
            return True
        if any(c in alias_set for alias_set in self._KNOWN_ALIASES):
            return True
        for cat_data in self.CATEGORY_MAP.values():
            if c in cat_data["keywords"] or c in cat_data["apps"]:
                return True
        return False

    def _reconcile_target_integrity(
        self, action_cmd: str, proposal: ReasoningProposal
    ) -> Tuple[bool, Optional[str]]:
        """
        Verify target integrity, action-goal integrity, and scope boundaries
        between original user command, verified context, and proposed reasoning intents.

        The reasoning model must never silently redefine or substitute the user's intended target,
        action, or scope.
        Returns: (is_consistent, error_message)
        """
        if not proposal or not proposal.proposed_intents:
            return True, None

        is_consistent, err = self._reconcile_by_mode(action_cmd, proposal)
        if not is_consistent:
            return False, err
        is_consistent, err = self._check_numbers_were_typed(action_cmd, proposal)  # R10
        if not is_consistent:
            return False, err
        return self._check_app_wide_close_wording(action_cmd, proposal)  # R9, whichever mode accepted it

    @staticmethod
    def _check_numbers_were_typed(action_cmd: str, proposal: ReasoningProposal) -> Tuple[bool, Optional[str]]:
        """
        R10: a window's new place or size must be numbers that the user typed, each used once. A model may not make them
        up or take them from a name such as "site2.com". What each number means is still the model's choice; the user
        sees the result in the question.
        """
        sizes_split = re.sub(r"(?<=\d)\s*[x\u00d7*]\s*(?=\d)", " ", action_cmd, flags=re.IGNORECASE)  # 800x600
        typed = re.findall(r"(?<![\w.])-?\d+(?=(?:px)?(?!\w|\.\w))", sizes_split, flags=re.IGNORECASE)
        for p_intent in proposal.proposed_intents:
            for name in ("x", "y", "width", "height"):
                value = (getattr(p_intent, "entities", None) or {}).get(name)
                if value is None:
                    continue
                if str(value) not in typed:
                    return False, ("Type the place or size yourself, for example 'move chrome to 100 50' or "
                                   "'resize chrome to 800x600'. ARC does not take it from the language model.")
                typed.remove(str(value))
        return True, None

    def _reconcile_by_mode(self, action_cmd: str, proposal: ReasoningProposal) -> Tuple[bool, Optional[str]]:
        """Every check that depends on how the command names its target (Modes A, B, C1 and C2)."""
        if self._is_negated_command(action_cmd):
            return False, "Negated commands are not supported. ARC will not perform negated actions."

        # M11: changes to the user's files come only from words the user typed, never from the model.
        if any(str(getattr(p, "goal", "")).strip().upper() in FILE_GOALS for p in proposal.proposed_intents):
            return False, ("Type file changes directly, for example 'move report.docx from Downloads to Documents'. "
                           "ARC does not take them from the language model.")
        # M12: the same for text that is sent to a search engine. It could carry names of files or windows.
        if any(str(getattr(p, "goal", "")).strip().upper() in SEARCH_GOALS for p in proposal.proposed_intents):
            return False, ("Type web searches directly, for example 'search the web for rust ownership'. "
                           "ARC does not take them from the language model.")

        cmd_clean = action_cmd.strip().lower()

        # Parse user intent upfront for action and target checks
        user_intent = self.intent_parser.parse(action_cmd)

        # 1. Action-Goal Integrity Check (GAP A)
        is_action_compatible, action_err = self._check_action_goal_integrity(
            action_cmd, user_intent, proposal
        )
        if not is_action_compatible:
            return False, action_err

        # 2. Abstract Workflow Detection & Concrete Target Extraction (GAP B)
        abstract_prefixes = ("prepare ", "setup ", "set up ", "configure ", "clean up ", "cleanup ", "organize ", "initialize ", "restart ", "restore ", "reset ")
        is_window_user_cmd = bool(
            user_intent and user_intent.goal in (self._WINDOW_ACTION_FAMILY | {IntentParser.INTENT_CLOSE_WINDOW})
        )
        is_abstract = (not is_window_user_cmd) and cmd_clean.startswith(abstract_prefixes)
        if not is_abstract and not is_window_user_cmd and cmd_clean.startswith("restart "):
            if any(w in cmd_clean for w in ["environment", "workspace", "system"]):
                is_abstract = True

        embedded_targets: List[str] = []
        if is_abstract:
            embedded_targets = self._extract_concrete_targets_from_abstract_command(cmd_clean)
            if not embedded_targets:
                # Mode C2: Genuinely unconstrained abstract workflow without concrete targets.
                # M9.1 R6: no target binds the proposal here, so it may hold only non-destructive goals.
                return self._mode_c2_non_destructive_only(proposal, action_cmd)

        # 3. User Target Extraction
        user_raw_target = None
        if user_intent:
            user_raw_target = (
                user_intent.entities.get("target")
                or user_intent.entities.get("target_app")
                or user_intent.entities.get("path_ref")
                or user_intent.entities.get("website")
                or user_intent.entities.get("browser")
            )
            if user_raw_target:
                user_raw_target = user_raw_target.strip()

        # If user_raw_target was not parsed cleanly, inspect action_cmd for action verb + target
        if not user_raw_target:
            cmd_lower = action_cmd.strip().lower()
            shut_match = re.match(r"^shut\s+(.+?)\s+down$", cmd_lower)
            if shut_match:
                user_raw_target = shut_match.group(1).strip()
            else:
                for verb in list(self._OPEN_VERBS) + list(self._CLOSE_VERBS) + list(self._WINDOW_VERBS):
                    if cmd_lower.startswith(verb + " "):
                        cand = cmd_lower[len(verb):].strip()
                        if cand:
                            user_raw_target = cand
                        break

        # Assemble all authorized targets
        authorized_targets: List[str] = []
        if embedded_targets:
            authorized_targets = list(embedded_targets)
        elif user_raw_target:
            authorized_targets = [user_raw_target]

        context = self.context_store.get_context()

        # Check if the user command target is a contextual reference
        is_contextual = False
        if user_raw_target and self.context_resolver._is_contextual_reference(user_raw_target):
            is_contextual = True
        elif self.context_resolver._is_contextual_reference(action_cmd):
            is_contextual = True
        if user_intent and user_intent.goal == IntentParser.INTENT_CLOSE_TAB:
            return False, (
                "Unsupported action goal 'CLOSE_TAB'. ARC recognizes this intent syntax, "
                "but individual browser tab closing is not supported."
            )
        if user_intent and user_intent.goal in [IntentParser.INTENT_CLOSE, IntentParser.INTENT_CLOSE_APP] and not user_raw_target:
            return False, (
                "Missing close target: please specify which application or window to close."
            )

        # Mode A: User command refers to verified context (or live foreground window)
        if is_contextual:
            ref_str = user_raw_target or "it"
            goal = user_intent.goal if user_intent else proposal.proposed_intents[0].goal
            probe_intent = Intent(goal=goal, entities={"target": ref_str}, raw_command=action_cmd)
            try:
                enriched_probe, res_probe = self.context_resolver.resolve(
                    probe_intent,
                    context,
                    window_resolver=self.window_resolver,
                )
            except (WindowResolverError, OSError, RuntimeError) as exc:
                return False, f"Window resolution failed due to resolver error ({type(exc).__name__}: {exc})."
            if res_probe.status == ResolutionStatus.UNAVAILABLE:
                return False, res_probe.clarification_message or (
                    f"Could not resolve contextual reference '{ref_str}'. No matching item found in verified context."
                )
            if res_probe.status == ResolutionStatus.AMBIGUOUS:
                return False, res_probe.clarification_message or (
                    f"Ambiguous contextual reference '{ref_str}'."
                )

            expected_contextual_target = res_probe.resolved_entity or ref_str
            expected_fg_binding = getattr(enriched_probe, "_foreground_binding", None)
            for p_intent in proposal.proposed_intents:
                p_target = (
                    p_intent.entities.get("target_app")
                    or p_intent.entities.get("path_ref")
                    or p_intent.entities.get("website")
                    or p_intent.entities.get("target")
                )
                if not p_target:
                    continue
                if self.context_resolver._is_contextual_reference(p_target):
                    continue
                if not self._targets_match(p_target, expected_contextual_target) and not (
                    expected_fg_binding is not None
                    and p_target.strip().lower() in expected_fg_binding.title.lower()
                ):
                    return False, (
                        f"Proposed action target '{p_target}' conflicts with verified "
                        f"contextual target '{expected_contextual_target}'."
                    )
            return True, None

        # Mode C1: Category-Constrained Reasoning
        cmd_clean = action_cmd.lower()
        target_clean = user_raw_target.lower() if user_raw_target else ""
        matched_cat_name = None
        matched_cat_data = None
        for cat_name, cat_data in self.CATEGORY_MAP.items():
            for kw in cat_data["keywords"]:
                if kw in cmd_clean or kw in target_clean:
                    matched_cat_name = cat_name
                    matched_cat_data = cat_data
                    break
            if matched_cat_name:
                break

        if matched_cat_name:
            for p_intent in proposal.proposed_intents:
                p_target = (
                    p_intent.entities.get("target_app")
                    or p_intent.entities.get("path_ref")
                    or p_intent.entities.get("website")
                    or p_intent.entities.get("target")
                )
                if not p_target:
                    continue
                p_target_clean = p_target.strip().lower()
                is_compatible = (
                    p_target_clean in matched_cat_data["apps"]
                    or any(self._targets_match(p_target_clean, app) for app in matched_cat_data["apps"])
                )
                if not is_compatible:
                    return False, (
                        f"Proposed application '{p_target}' is incompatible with "
                        f"requested category '{matched_cat_name.replace('_', ' ')}'."
                    )
            # A category names no app, so the model would choose which one to close (R6).
            return self._mode_c2_non_destructive_only(proposal, action_cmd)

        # Check for unknown / unsupported category phrasing: e.g. "open a quantum simulator", "open my CAD tool"
        category_pattern = r'\b(a|an|my|the)\s+([a-z0-9_-]+\s+)?(app|application|tool|program|editor|viewer|player|browser|simulator|modeler)\b'
        if target_clean and re.search(category_pattern, target_clean):
            return False, f"Unsupported application category '{user_raw_target}'. Please specify the application name directly."

        # 4. Scope Integrity Check (GAP C)
        # Simple explicit single-action requests must not silently introduce unauthorized additional intents
        is_multi_authorized = (
            (is_abstract and not embedded_targets)
            or (" and " in cmd_clean)
            or (" then " in cmd_clean)
            or (len(authorized_targets) > 1)
        )
        if not is_multi_authorized and len(proposal.proposed_intents) > 1:
            return False, "Proposal introduces unexpected additional intent(s) for single-action command."

        # 5. Mode B: User command specifies explicit concrete entity / entities
        if authorized_targets:
            for p_intent in proposal.proposed_intents:
                p_target = (
                    p_intent.entities.get("target_app")
                    or p_intent.entities.get("path_ref")
                    or p_intent.entities.get("website")
                    or p_intent.entities.get("target")
                )
                if not p_target:
                    continue
                if self.context_resolver._is_contextual_reference(p_target):
                    continue
                if not any(self._targets_match(p_target, auth_t) for auth_t in authorized_targets):
                    auth_display = ", ".join(sorted(authorized_targets))
                    return False, (
                        f"Proposed action target '{p_target}' conflicts with "
                        f"user-requested target '{auth_display}'."
                    )
            return True, None

        # Mode C2 fallback: nothing above bound the proposal to a target (M9.1 R6).
        return self._mode_c2_non_destructive_only(proposal, action_cmd)

    # Words that may surround the app name when a model proposes closing the whole app.
    _APP_WIDE_CLOSE_WORDS = frozenset(
        "close stop terminate kill quit exit shut down shutdown please gracefully app application program".split()
    )

    def _check_app_wide_close_wording(
        self, action_cmd: str, proposal: ReasoningProposal
    ) -> Tuple[bool, Optional[str]]:
        """
        M9.2.2 rule R9. AppClose closes EVERY window of an app, and a model proposes it even when the
        user means one window ("shut the notepad you opened"). A model may propose it only when the command
        is a close word and the app's name with nothing else; any other word could narrow the request.
        This limits model proposals only. Commands ARC parses itself never come here.
        """
        words = [w.strip(",.!?\"'") for w in action_cmd.lower().split()]
        named = " ".join(w for w in words if w and w not in self._APP_WIDE_CLOSE_WORDS)
        for p_intent in proposal.proposed_intents:
            goal = str(getattr(p_intent, "goal", "") or "")
            if self.action_registry.classify_intent_goal(goal).get("action") != "AppClose":
                continue
            entities = getattr(p_intent, "entities", None) or {}
            target = entities.get("target_app") or entities.get("target") or ""
            if not (isinstance(target, str) and self._targets_match(target.strip(), named)):
                return False, (
                    f"Proposed action '{goal}' is not allowed here: it would close every window of the app, and "
                    "the command does not plainly ask for that. "
                    "Say 'close <app>' for all of its windows, or 'close this window' for one."
                )
        return True, None

    # What may follow the app's name when a model proposes closing it. Any other word ("settings page", "word document")
    # could mean that the name is only an ordinary word there.
    _AFTER_CLOSED_NAME = _APP_WIDE_CLOSE_WORDS | frozenset("window now you i that which".split())
    _BEFORE_CLOSED_NAME = _APP_WIDE_CLOSE_WORDS | frozenset("the my this that".split())

    def _asks_to_close(self, action_cmd: str, name: str) -> bool:
        """True if ``name`` is an app ARC knows by exactly that name, and is what the command asks to close."""
        if name not in AppCloser.DEFAULT_PROCESS_NAME_MAP:
            return False
        words = [w for w in (raw.strip(",.!?\"'") for raw in action_cmd.lower().split()) if w]
        size = len(name.split())
        start = next((i for i, w in enumerate(words) if w not in self._BEFORE_CLOSED_NAME), len(words))
        return (" ".join(words[start:start + size]) == name
                and (len(words) == start + size or words[start + size] in self._AFTER_CLOSED_NAME))

    def _mode_c2_non_destructive_only(
        self, proposal: ReasoningProposal, action_cmd: str = ""
    ) -> Tuple[bool, Optional[str]]:
        """
        M9.1 rule R6. A proposal that reaches a Mode C2 return was not checked against any
        user-named target. A destructive goal there is allowed only when its target is an app
        that ARC knows by exactly that name (AppCloser.DEFAULT_PROCESS_NAME_MAP) and is what the
        user's own command asks to close, for example CLOSE_WINDOW 'Notepad' for "shut Notepad
        gracefully" (_asks_to_close). Otherwise ("shut everything gracefully", "shut the settings
        page in Notepad") the model would choose what to close, so the proposal is rejected. Any
        other app or window title can still be closed with "close <name>".

        The proposal must have exactly the entities that PLANNER_GOAL_SPECS lists for the goal.
        A second target-like entity could otherwise name something other than the checked one.

        A goal counts as destructive when its registered action is a close action, is marked
        destructive, or requires the 'close' permission. A goal that does not map to a
        registered action fails closed. Contextual references ("it", "that") never ground a
        destructive target here. This is a planning-time check; authorization, the freeze
        policy and Phase 1/Phase 2 revalidation still apply to every action afterwards.
        """
        for p_intent in proposal.proposed_intents:
            goal = str(getattr(p_intent, "goal", "") or "")
            entry = self.action_registry.classify_intent_goal(goal)
            action_name = entry.get("action")
            spec = self.action_registry.get_spec(action_name) if action_name else None
            if entry.get("classification") != "supported" or spec is None:
                return False, (
                    f"Proposed action '{goal}' is not allowed for a goal that names no target."
                )
            destructive = (
                spec.is_destructive
                or spec.required_permission == "close"
                or self.action_registry.is_close_action(action_name)
            )
            if not destructive:
                continue
            entities = getattr(p_intent, "entities", None) or {}
            names = self.action_registry.get_planner_entity_rules().get(goal, {}).get("required")
            p_target = next(iter(entities.values())) if len(entities) == 1 and set(entities) == names else ""
            p_target = p_target.strip().lower() if isinstance(p_target, str) else ""
            grounded = self._asks_to_close(action_cmd or "", p_target)
            if not grounded:
                return False, (
                    f"Proposed action '{goal}' is not allowed for a goal that names no target. "
                    "Destructive actions need an explicitly named target. "
                    "Say 'close <app>' for every window of an app, or 'close this window' for one."
                )
        return True, None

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

    def _handle_selection(self, selection: int) -> StepExecutionResult:
        """
        Open the user's pick from a previous search list.

        M7.1: the pick goes through the normal pipeline (planner -> plan_validator -> ExecutionEngine) as an
        OPEN_FILE intent for the listed absolute path, so it gets whole-plan validation, per-action
        revalidation, observation/verification and a trace. Previously it called executor.execute_file
        directly and reported SUCCESS for an unvalidated, unverified, untraced side effect.
        """
        if not hasattr(self, 'pending_selection') or not self.pending_selection:
            return StepExecutionResult(
                message="No active selection. Please search for a file or folder first.",
                success=False, execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
            )
        if selection < 1 or selection > len(self.pending_selection):
            return StepExecutionResult(
                message=f"Invalid selection. Please choose a number between 1 and {len(self.pending_selection)}.",
                success=False, execution_status=ExecutionStatus.FAILED,
                failure_category=FailureCategory.ACTION_VALIDATION_FAILED,
            )

        path, _is_exact, _is_folder = self.pending_selection[selection - 1]
        self.pending_selection = None  # one-shot: a stale list can never be re-used

        intent = Intent(
            goal=IntentParser.INTENT_OPEN_FILE,
            entities={"target": path, "path_ref": path},
            constraints={"browser_target": False},
            required_actions=["file_open"],
            raw_command=f"open selection {selection}: {path}",
        )
        plan = self.planner.create_plan([intent])
        is_valid, val_msg, val_status, val_cat = self.plan_validator.validate_plan(plan)
        if not is_valid:
            return StepExecutionResult(
                message=val_msg, success=False,
                execution_status=val_status or ExecutionStatus.FAILED,
                failure_category=val_cat or FailureCategory.ACTION_VALIDATION_FAILED,
            )
        last_used = self._forget_last_used_window()
        result = self._execute_plan_safely(plan)
        self.context_store.update_from_execution(result, intent)
        self._remember_last_used_window(result, [intent], None, last_used)
        return StepExecutionResult(
            message=result.message,
            success=result.success,
            execution_status=result.status,
            failure_category=result.failure_category,
            resolution_status=ResolutionStatus.RESOLVED,
            execution_result=result,
        )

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
