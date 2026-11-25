"""
ARC Context Resolver Component - Milestone 1C
Action-aware deterministic pronoun and reference resolver.
"""

from typing import Tuple, List, Optional
from models import Intent, Context, ContextResolutionResult, ResolutionStatus


class ContextResolver:
    """Action-aware reference and pronoun resolver operating on session Context"""

    RECOGNIZED_BROWSERS = {
        "chrome", "google chrome", "chrome.exe",
        "edge", "microsoft edge", "msedge", "msedge.exe",
        "firefox", "mozilla firefox", "firefox.exe",
        "brave", "brave browser", "brave.exe",
        "opera", "opera browser", "opera.exe",
        "safari", "safari.exe",
    }

    @classmethod
    def _is_browser(cls, name: Optional[str]) -> bool:
        if not name or not isinstance(name, str):
            return False
        clean = name.lower().strip()
        if clean.endswith(".exe"):
            clean_base = clean[:-4].strip()
        else:
            clean_base = clean
        return clean in cls.RECOGNIZED_BROWSERS or clean_base in cls.RECOGNIZED_BROWSERS

    PRONOUNS = [
        "it", "this", "that", "them",
        # Generic bare references
        "app", "application", "file", "document", "website", "site", "browser",
        # Apps
        "the app", "that app", "this app",
        "the application", "that application", "this application",
        # Files / Documents
        "the file", "that file", "this file",
        "the document", "that document", "this document",
        # Websites / Browsers
        "the website", "that website", "this website", "the site", "that site",
        "the browser", "that browser", "this browser",
    ]

    CONTEXTUAL_PHRASES = [
        "just opened",
        "last opened",
        "previously opened",
        "previous app",
        "previous application",
        "last app",
        "last application",
        "current app",
        "current application",
        "active app",
        "active application",
        "active window",
        "the application i just opened",
        "the app i just opened",
        "the application that was opened",
        "the app that was opened",
        "the file i just opened",
        "the document i just opened",
        "what i just opened",
        "whatever i just opened",
        "what i opened",
        "whatever i opened",
    ]

    def resolve(self, intent: Intent, context: Context) -> Tuple[Intent, ContextResolutionResult]:
        """
        Inspect intent entities for contextual pronouns or references.
        
        Args:
            intent: Initial Intent object from IntentParser
            context: Current session Context from ContextStore
            
        Returns:
            Tuple of (Enriched Intent, ContextResolutionResult)
        """
        if not intent or not context:
            return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

        goal = intent.goal

        # Identify if any primary entity is a contextual reference
        ref_key = None
        target_entity = None
        for key in ["target", "target_app", "path_ref", "website", "browser"]:
            val = intent.entities.get(key)
            if val and isinstance(val, str) and val.strip():
                clean_val = val.strip()
                if self._is_contextual_reference(clean_val):
                    ref_key = key
                    target_entity = clean_val
                    break

        if not target_entity:
            # Fall back to first non-empty primary entity
            for key in ["target", "target_app", "path_ref", "website", "browser"]:
                val = intent.entities.get(key)
                if val and isinstance(val, str) and val.strip():
                    ref_key = key
                    target_entity = val.strip()
                    break

        is_contextual_ref = False
        if target_entity:
            is_contextual_ref = self._is_contextual_reference(target_entity)

        # If entity is present and NOT a contextual reference, return resolved
        if target_entity and not is_contextual_ref:
            return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

        # Missing required entity check for target-required actions
        if not target_entity:
            if goal in ["OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER", "CREATE_NEW_FILE"]:
                return intent, ContextResolutionResult(
                    status=ResolutionStatus.UNAVAILABLE,
                    clarification_message=f"Missing required target for action '{goal}'.",
                    candidates=[]
                )
            if goal not in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"]:
                return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

        raw_ref = target_entity.strip().lower() if target_entity else "it"

        # Action-aware candidate selection
        candidates = self._get_action_aware_candidates(goal, raw_ref, context)

        # Deduplicate candidates while preserving order
        unique_candidates = []
        for c in candidates:
            if c and c not in unique_candidates:
                unique_candidates.append(c)

        # Evaluate candidate count deterministically
        if len(unique_candidates) == 0:
            if not target_entity:
                # Unspecified entity (e.g. "close") without active context candidates:
                # Allow original intent to proceed to Planner as-is
                return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

            # Special case for generic bare "browser" in open actions:
            # If the user says "open browser" in a fresh session (no recent browser in context),
            # allow it to proceed to AppResolver where default browser mapping handles it.
            if target_entity.lower().strip() == "browser" and goal in [
                "OPEN_TARGET", "OPEN_APP", "OPEN_BROWSER", "OPEN_WEBSITE"
            ]:
                return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

            # Explicit pronoun reference (e.g. "close it") with no candidates
            msg = f"Could not resolve reference '{target_entity}'. No matching item found in recent context."
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=msg,
                candidates=[]
            )

        if len(unique_candidates) > 1:
            cand_str = ", ".join(unique_candidates)
            msg = f"Which item do you mean by '{target_entity or 'it'}'? Candidates: {cand_str}."
            return intent, ContextResolutionResult(
                status=ResolutionStatus.AMBIGUOUS,
                clarification_message=msg,
                candidates=unique_candidates
            )

        # Exactly ONE candidate found -> RESOLVED
        resolved_val = unique_candidates[0]
        
        # Enrich Intent with resolved entity
        enriched_intent = self._enrich_intent(intent, resolved_val, ref_key=ref_key)
        
        return enriched_intent, ContextResolutionResult(
            status=ResolutionStatus.RESOLVED,
            resolved_entity=resolved_val,
            candidates=[resolved_val]
        )

    def _is_contextual_reference(self, text: str) -> bool:
        """Check if string is a contextual pronoun or reference"""
        if not text or not isinstance(text, str):
            return False
        clean = text.strip().lower()
        if clean in self.PRONOUNS or clean in ["this", "that", "it", "them"]:
            return True
        for phrase in self.CONTEXTUAL_PHRASES:
            if phrase in clean:
                return True
        # Demonstrative phrases: "that website", "that app", "this file", "that browser"
        demonstrative_prefixes = ["that ", "this "]
        generic_nouns = [
            "app", "application", "website", "site", "file", "document", "browser",
            "tool", "window", "tab", "page", "report", "notes", "doc", "folder"
        ]
        if any(clean.startswith(dp) for dp in demonstrative_prefixes) and any(n in clean for n in generic_nouns):
            return True
        # Relative / temporal phrases: "last website", "previous app", "last visited", "recently opened", "report from yesterday"
        temporal_markers = ["last ", "previous ", "active ", "current ", "recently ", "earlier ", "yesterday", "today"]
        if any(tm in clean for tm in temporal_markers) and any(n in clean for n in generic_nouns):
            return True
        # Self-referential context activity clauses: e.g. "the browser I use for work", "the document I worked on"
        self_activity_markers = ["i use", "i used", "i was using", "i just", "i visited", "i opened", "i worked on"]
        if any(sm in clean for sm in self_activity_markers) and any(n in clean for n in generic_nouns):
            return True
        # Stripped action verbs: "open it", "reopen the previous application", "open that website"
        for verb in ["open ", "launch ", "start ", "run ", "close ", "reopen "]:
            if clean.startswith(verb):
                stripped = clean[len(verb):].strip()
                if self._is_contextual_reference(stripped):
                    return True
        return False

    def _get_action_aware_candidates(self, goal: str, ref: str, context: Context) -> List[str]:
        """Select candidates based on action intent and reference type"""
        candidates: List[str] = []

        is_browser_ref = (
            "browser" in ref
        )
        is_site_ref = (
            any(w in ref for w in ["website", "site", "webpage", "url", "page"])
        )
        is_file_ref = (
            any(w in ref for w in ["file", "document", "spreadsheet", "notes", "report", "doc"])
        )
        is_app_ref = (
            any(w in ref for w in ["app", "application", "tool", "program", "software", "window"])
        )

        if goal in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"]:
            # Close action targets active or recently opened app
            if is_browser_ref:
                if context.last_opened_browser:
                    candidates.append(context.last_opened_browser)
                elif context.active_app and self._is_browser(context.active_app):
                    candidates.append(context.active_app)
            elif is_file_ref:
                if context.last_referenced_file:
                    candidates.append(context.last_referenced_file)
            else:
                if context.active_app:
                    candidates.append(context.active_app)
                elif context.last_opened_app:
                    candidates.append(context.last_opened_app)

        elif goal in ["OPEN_APP", "CREATE_NEW_FILE"] or is_app_ref:
            if context.active_app:
                candidates.append(context.active_app)
            elif context.last_opened_app:
                candidates.append(context.last_opened_app)

        elif goal == "OPEN_FILE" or is_file_ref:
            if context.last_referenced_file:
                candidates.append(context.last_referenced_file)

        elif goal in ["OPEN_WEBSITE", "OPEN_IN_BROWSER"] or is_site_ref or is_browser_ref:
            if is_browser_ref:
                if context.last_opened_browser:
                    candidates.append(context.last_opened_browser)
                elif context.active_app and self._is_browser(context.active_app):
                    candidates.append(context.active_app)
            elif context.last_referenced_website:
                candidates.append(context.last_referenced_website)

        else:
            # Ambiguous / general open reference: check active_app, last_file, last_site
            if context.active_app:
                candidates.append(context.active_app)
            if context.last_referenced_file:
                candidates.append(context.last_referenced_file)
            if context.last_referenced_website:
                candidates.append(context.last_referenced_website)

        return candidates

    def _enrich_intent(self, intent: Intent, resolved_val: str, ref_key: Optional[str] = None) -> Intent:
        """Enrich Intent dataclass with resolved entity"""
        new_entities = dict(intent.entities)
        new_goal = intent.goal

        if ref_key == "browser":
            new_entities["browser"] = resolved_val
        elif intent.goal in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"]:
            new_entities["target_app"] = resolved_val
            new_entities["target"] = resolved_val
            new_goal = "CLOSE_APP"
        elif intent.goal in ["OPEN_APP", "CREATE_NEW_FILE"]:
            new_entities["target_app"] = resolved_val
            new_entities["target"] = resolved_val
        elif intent.goal == "OPEN_FILE":
            new_entities["path_ref"] = resolved_val
            new_entities["target"] = resolved_val
        elif intent.goal in ["OPEN_WEBSITE", "OPEN_IN_BROWSER"]:
            new_entities["website"] = resolved_val
            new_entities["target"] = resolved_val
        else:
            new_entities["target"] = resolved_val

        return Intent(
            goal=new_goal,
            entities=new_entities,
            constraints=dict(intent.constraints),
            context=dict(intent.context),
            confidence=intent.confidence,
            required_actions=list(intent.required_actions),
            raw_command=intent.raw_command
        )
