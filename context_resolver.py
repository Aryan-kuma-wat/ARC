"""
ARC Context Resolver Component - Milestone 1C
Action-aware deterministic pronoun and reference resolver.
"""

from typing import Tuple, List, Optional
from models import Intent, Context, ContextResolutionResult, ResolutionStatus


class ContextResolver:
    """Action-aware reference and pronoun resolver operating on session Context"""

    PRONOUNS = ["it", "this", "that", "the app", "the application", "the file", "that file", "the website", "the browser"]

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
        target_entity = intent.entities.get("target") or intent.entities.get("target_app") or intent.entities.get("path_ref") or intent.entities.get("website")

        is_contextual_ref = False
        if target_entity:
            is_contextual_ref = self._is_contextual_reference(target_entity)

        # If entity is present and NOT a contextual reference, return resolved
        if target_entity and not is_contextual_ref:
            return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

        # If entity is missing and goal is not a close action, return resolved
        if not target_entity and goal not in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"]:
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
        enriched_intent = self._enrich_intent(intent, resolved_val)
        
        return enriched_intent, ContextResolutionResult(
            status=ResolutionStatus.RESOLVED,
            resolved_entity=resolved_val,
            candidates=[resolved_val]
        )

    def _is_contextual_reference(self, text: str) -> bool:
        """Check if string is a contextual pronoun or reference"""
        clean = text.strip().lower()
        return clean in self.PRONOUNS or clean in ["this", "that", "it"]

    def _get_action_aware_candidates(self, goal: str, ref: str, context: Context) -> List[str]:
        """Select candidates based on action intent and reference type"""
        candidates: List[str] = []

        if goal in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"]:
            # Close action targets active or recently opened app
            if context.active_app:
                candidates.append(context.active_app)
            elif context.last_opened_app:
                candidates.append(context.last_opened_app)

        elif goal == "OPEN_FILE" or ref in ["the file", "that file"]:
            if context.last_referenced_file:
                candidates.append(context.last_referenced_file)

        elif goal == "OPEN_WEBSITE" or ref in ["the website", "the browser"]:
            if ref == "the browser" and context.last_opened_browser:
                candidates.append(context.last_opened_browser)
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

    def _enrich_intent(self, intent: Intent, resolved_val: str) -> Intent:
        """Enrich Intent dataclass with resolved entity"""
        new_entities = dict(intent.entities)
        new_goal = intent.goal

        if intent.goal in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"]:
            new_entities["target_app"] = resolved_val
            new_entities["target"] = resolved_val
            new_goal = "CLOSE_APP"
        elif intent.goal == "OPEN_FILE":
            new_entities["path_ref"] = resolved_val
            new_entities["target"] = resolved_val
        elif intent.goal == "OPEN_WEBSITE":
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
