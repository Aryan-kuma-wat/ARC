"""
ARC Context Store Component - Milestone 1C
In-memory store managing session-scoped Context lifecycle and verified post-execution updates.
"""

from typing import Optional, List
from models import Context, ExecutionResult, ExecutionStatus, Intent


class ContextStore:
    """In-memory store managing session context state with verified execution update filtering"""

    RECOGNIZED_BROWSERS = {
        "chrome": "Chrome",
        "google chrome": "Chrome",
        "chrome.exe": "Chrome",
        "edge": "Edge",
        "microsoft edge": "Edge",
        "msedge": "Edge",
        "msedge.exe": "Edge",
        "firefox": "Firefox",
        "mozilla firefox": "Firefox",
        "firefox.exe": "Firefox",
        "brave": "Brave",
        "brave browser": "Brave",
        "brave.exe": "Brave",
        "opera": "Opera",
        "opera browser": "Opera",
        "opera.exe": "Opera",
        "safari": "Safari",
        "safari.exe": "Safari",
    }

    def __init__(self, max_history: int = 50):
        self._context = Context()
        self.max_history = max_history

    def _identify_browser(self, app_name: Optional[str], result: Optional[ExecutionResult] = None) -> Optional[str]:
        """
        Safely and strictly identify if an opened application is a recognized browser.
        Checks resolved execution data if available, followed by the target app name.
        Avoids broad substring matching and arbitrary classifications.
        """
        # 1. Check resolved execution data if available
        if result and getattr(result, "action_results", None):
            for ar in result.action_results:
                data = ar.get("data") if isinstance(ar, dict) else getattr(ar, "data", None)
                if isinstance(data, dict):
                    app_path = data.get("app_path") or data.get("resolved_path")
                    if app_path and isinstance(app_path, str):
                        import os
                        base = os.path.basename(app_path).lower().strip()
                        if base in self.RECOGNIZED_BROWSERS:
                            return self.RECOGNIZED_BROWSERS[base]
                        if base.endswith(".exe") and base[:-4] in self.RECOGNIZED_BROWSERS:
                            return self.RECOGNIZED_BROWSERS[base[:-4]]

        # 2. Check app_name
        if app_name and isinstance(app_name, str):
            clean = app_name.lower().strip()
            if clean in self.RECOGNIZED_BROWSERS:
                return self.RECOGNIZED_BROWSERS[clean]
            if clean.endswith(".exe") and clean[:-4] in self.RECOGNIZED_BROWSERS:
                return self.RECOGNIZED_BROWSERS[clean[:-4]]

        return None

    def get_context(self) -> Context:
        """Retrieve current session Context"""
        return self._context

    def update_from_execution(self, result: ExecutionResult, intent: Intent):
        """
        Update context based on verified execution outcomes.
        
        CRITICAL RULES:
        - FAILED, BLOCKED, NOT_VERIFIED: Do NOT create or update verified context facts.
        - SUCCESS: Update verified facts (active_app, last_referenced_file, last_referenced_website).
        - PARTIAL: Update verified intermediate facts ONLY (e.g. active_app process running),
                   but MUST NOT record full goal completion.
        """
        if not intent or not result:
            return

        raw_cmd = intent.raw_command
        if raw_cmd:
            self._context.recent_commands.append(raw_cmd)
            if len(self._context.recent_commands) > self.max_history:
                self._context.recent_commands.pop(0)

        # Record metadata (Category B)
        self._context.last_intent_goal = intent.goal
        self._context.last_execution_status = result.status
        self._context.last_trace_id = result.trace_id

        # RULE: Unverified, failed, or safety-blocked results DO NOT update verified context facts
        if result.status in [ExecutionStatus.FAILED, ExecutionStatus.BLOCKED, ExecutionStatus.NOT_VERIFIED]:
            return

        # Update verified context facts (Category A)
        goal = intent.goal
        entities = intent.entities
        context_dict = intent.context

        if goal in ["OPEN_APP", "OPEN_TARGET"]:
            app_name = entities.get("target_app") or entities.get("target")
            if app_name:
                browser_name = self._identify_browser(app_name, result)
                if browser_name:
                    self._context.active_app = browser_name
                    self._context.last_opened_app = browser_name
                    self._context.last_opened_browser = browser_name
                else:
                    self._context.active_app = app_name
                    self._context.last_opened_app = app_name

        elif goal in ["OPEN_WEBSITE", "OPEN_IN_BROWSER"]:
            website = entities.get("website") or entities.get("target")
            browser = entities.get("browser")
            if website:
                self._context.last_referenced_website = website
            if browser:
                normalized_b = self._identify_browser(browser, result) or browser
                self._context.last_opened_browser = normalized_b
                self._context.active_app = normalized_b

        elif goal == "OPEN_FILE":
            path_ref = entities.get("path_ref") or entities.get("target")
            if path_ref:
                self._context.last_referenced_file = path_ref

        elif goal == "CREATE_NEW_FILE":
            # PARTIAL OR SUCCESS: Update verified intermediate active_app fact ONLY
            target_app = entities.get("target_app") or context_dict.get("app")
            if target_app:
                self._context.active_app = target_app
                self._context.last_opened_app = target_app
            # NOTE: Must NOT set any 'new_document_created' fact

        elif goal == "CLOSE_APP":
            app_name = entities.get("target_app") or entities.get("target")
            if app_name and self._context.active_app and self._context.active_app.lower() in app_name.lower():
                self._context.active_app = None

    def clear_context(self):
        """Reset session context"""
        self._context = Context()
