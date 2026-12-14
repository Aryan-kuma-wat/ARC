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

    def _extract_window_telemetry(self, result: ExecutionResult):
        """Extract (title, is_foreground, exists, display_state) from window execution/observation records."""
        obs_title = None
        obs_is_fg = None
        obs_exists = None
        obs_display_state = None
        has_obs_telemetry = False

        for obs in getattr(result, "observations", []) or []:
            tel = obs.get("telemetry") if isinstance(obs, dict) else None
            if isinstance(tel, dict):
                win_tel = tel.get("window") if isinstance(tel.get("window"), dict) else tel
                if win_tel.get("telemetry_available"):
                    has_obs_telemetry = True
                    if win_tel.get("title"):
                        obs_title = win_tel.get("title")
                    if "is_foreground" in win_tel:
                        obs_is_fg = win_tel.get("is_foreground")
                    if "exists" in win_tel:
                        obs_exists = win_tel.get("exists")
                    if win_tel.get("display_state") is not None:
                        obs_display_state = str(win_tel.get("display_state"))

        if not obs_title:
            for ar in getattr(result, "action_results", []) or []:
                data = ar.get("data") if isinstance(ar, dict) else getattr(ar, "data", None)
                if isinstance(data, dict) and data.get("title"):
                    obs_title = data.get("title")
                    break

        return obs_title, obs_is_fg, obs_exists, obs_display_state, has_obs_telemetry

    def _window_target_matches_active(
        self,
        target: Optional[str],
        obs_title: Optional[str],
        active_app: Optional[str],
        result: Optional[ExecutionResult] = None,
    ) -> bool:
        """Check conservatively whether a window target/title corresponds to active_app."""
        if not active_app:
            return False
        act_low = active_app.lower().strip()
        if not act_low:
            return False
        act_base = act_low[:-4] if act_low.endswith(".exe") else act_low
        act_browser = self._identify_browser(active_app)

        candidates = [c for c in (target, obs_title) if isinstance(c, str) and c.strip()]
        for cand in candidates:
            c_low = cand.lower().strip()
            c_base = c_low[:-4] if c_low.endswith(".exe") else c_low
            if c_low == act_low or c_base == act_base:
                return True
            if not c_low.isdigit():
                if act_low in c_low or (len(c_low) >= 2 and c_low in act_low):
                    return True
                if act_base in c_base or (len(c_base) >= 2 and c_base in act_base):
                    return True
            if act_browser and self._identify_browser(cand, result) == act_browser:
                return True
        return False

    def _all_verifications_passed(self, result: ExecutionResult) -> bool:
        """Return False if any VerificationResult indicates unverified/failed state."""
        v_results = getattr(result, "verification_results", None) or []
        for vr in v_results:
            if not getattr(vr, "verified", False) or getattr(vr, "status", None) != ExecutionStatus.SUCCESS:
                return False
        return True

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
                self._context.active_app_from_focus = False

        elif goal in ["OPEN_WEBSITE", "OPEN_IN_BROWSER"]:
            website = entities.get("website") or entities.get("target")
            browser = entities.get("browser")
            if website:
                self._context.last_referenced_website = website
            if browser:
                normalized_b = self._identify_browser(browser, result) or browser
                self._context.last_opened_browser = normalized_b
                self._context.active_app = normalized_b
                self._context.active_app_from_focus = False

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
                self._context.active_app_from_focus = False
            # NOTE: Must NOT set any 'new_document_created' fact

        elif goal in ["CLOSE_APP", "CLOSE", "CLOSE_TAB"]:
            app_name = entities.get("target_app") or entities.get("target")
            if self._window_target_matches_active(app_name, None, self._context.active_app, result):
                self._context.active_app = None
                self._context.active_app_from_focus = False

        elif goal == "FOCUS_WINDOW":
            # Only verified full SUCCESS may update active foreground context
            if result.status != ExecutionStatus.SUCCESS or not self._all_verifications_passed(result):
                return
            obs_title, obs_is_fg, obs_exists, obs_ds, has_obs = self._extract_window_telemetry(result)
            if has_obs and (obs_is_fg is not True or obs_exists is False or obs_ds == "MINIMIZED"):
                return
            raw_target = entities.get("target") or entities.get("target_app")
            chosen = None
            if isinstance(raw_target, str) and raw_target.strip() and not raw_target.strip().isdigit():
                chosen = raw_target.strip()
            elif isinstance(obs_title, str) and obs_title.strip():
                chosen = obs_title.strip()
            if chosen:
                browser_name = self._identify_browser(chosen, result)
                self._context.active_app = browser_name or chosen
                self._context.active_app_from_focus = True

        elif goal in ["CLOSE_WINDOW", "MINIMIZE_WINDOW"]:
            if result.status != ExecutionStatus.SUCCESS or not self._all_verifications_passed(result):
                return
            obs_title, _, _, _, _ = self._extract_window_telemetry(result)
            target = entities.get("target") or entities.get("target_app")
            if self._window_target_matches_active(target, obs_title, self._context.active_app, result):
                self._context.active_app = None
                self._context.active_app_from_focus = False

        elif goal in ["MAXIMIZE_WINDOW", "RESTORE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW"]:
            if result.status != ExecutionStatus.SUCCESS or not self._all_verifications_passed(result):
                return
            obs_title, obs_is_fg, obs_exists, obs_ds, has_obs = self._extract_window_telemetry(result)
            target = entities.get("target") or entities.get("target_app")
            if has_obs and self._window_target_matches_active(target, obs_title, self._context.active_app, result):
                if obs_exists is False or obs_ds == "MINIMIZED" or obs_is_fg is False:
                    self._context.active_app = None
                    self._context.active_app_from_focus = False

    def clear_context(self):
        """Reset session context"""
        self._context = Context()
