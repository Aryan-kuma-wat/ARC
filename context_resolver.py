"""
ARC Context Resolver Component - Milestone 1C
Action-aware deterministic pronoun and reference resolver.
"""

import os
import re
import time
from typing import Any, Tuple, List, Optional
from models import (
    Intent, Context, ContextResolutionResult, ResolutionStatus,
    EphemeralForegroundIdentity, LastUsedWindow, WindowDisplayState, WindowInfo,
)
from window_resolver import IWindowResolver, WindowResolverError
from actions import (
    _resolve_process_name,
    is_positional_or_relational_window_target,
    is_raw_numeric_window_target,
    is_tab_reference_text,
    tokenize_window_text,
)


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
        "app", "application", "file", "document", "website", "site", "browser", "window",
        # Apps
        "the app", "that app", "this app",
        "the application", "that application", "this application",
        # Windows
        "the window", "that window", "this window",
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

    _WINDOW_MANAGEMENT_GOALS = frozenset({
        "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW",
        "RESTORE_WINDOW", "CLOSE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
    })

    _APP_ALIASES = {
        "chrome": ("chrome", "google chrome"),
        "edge": ("edge", "microsoft edge", "msedge"),
        "firefox": ("firefox", "mozilla firefox"),
        "brave": ("brave",),
        "opera": ("opera",),
        "vscode": ("vscode", "vs code", "visual studio code"),
        "code": ("visual studio code", "vscode", "code"),
        "word": ("word", "microsoft word", "winword"),
        "calc": ("calc", "calculator"),
        "calculator": ("calc", "calculator"),
        "notepad": ("notepad",),
    }

    @classmethod
    def _matches_window_identity(cls, stored_app: Optional[str], fg_win: WindowInfo) -> bool:
        """Check whether stored active_app consistently matches the live foreground window."""
        if not stored_app or not isinstance(stored_app, str):
            return False
        s_norm = stored_app.strip().lower().removesuffix(".exe")
        if not s_norm:
            return False

        # Prefer trustworthy process identity when available
        expected_proc = _resolve_process_name(stored_app.strip())
        raw_proc = getattr(fg_win, "process_name", None)
        win_proc = os.path.basename(raw_proc.strip()).lower() if isinstance(raw_proc, str) and raw_proc.strip() else None
        if expected_proc and win_proc:
            return win_proc == expected_proc.lower()

        title_tokens = tokenize_window_text(fg_win.title or "")
        cls_tokens = tokenize_window_text(fg_win.class_name or "")
        terms = cls._APP_ALIASES.get(s_norm, (s_norm,))
        for term in terms:
            term_tokens = tokenize_window_text(term)
            if not term_tokens:
                continue
            span = len(term_tokens)
            if (len(title_tokens) >= span and any(title_tokens[i : i + span] == term_tokens for i in range(len(title_tokens) - span + 1))) or (
                len(cls_tokens) >= span and any(cls_tokens[i : i + span] == term_tokens for i in range(len(cls_tokens) - span + 1))
            ):
                return True
        return False

    @classmethod
    def _is_browser_window(cls, fg_win: WindowInfo) -> bool:
        title_low = (fg_win.title or "").lower()
        cls_low = (fg_win.class_name or "").lower()
        browser_markers = ("chrome", "edge", "firefox", "brave", "opera", "safari")
        return any(m in title_low or m in cls_low for m in browser_markers)

    @staticmethod
    def _is_active_explicit_ref(ref: str) -> bool:
        return (
            any(m in ref for m in ["active ", "current ", "foreground"])
            or ref in [
                "active window", "current window",
                "active app", "current app",
                "active application", "current application",
            ]
        )

    @staticmethod
    def _is_last_explicit_ref(ref: str) -> bool:
        return any(
            m in ref for m in [
                "last opened", "just opened", "previously opened",
                "previous app", "previous application", "previous window",
                "last app", "last application", "last window",
                "i just opened", "was opened", "i opened",
            ]
        )

    def _resolve_window_foreground(
        self,
        intent: Intent,
        goal: str,
        raw_ref: str,
        ref_key: Optional[str],
        target_entity: Optional[str],
        context: Context,
        window_resolver: Optional[IWindowResolver],
    ) -> Tuple[Intent, ContextResolutionResult]:
        """Resolve contextual window references via fresh read-only foreground observation."""
        is_active_explicit = self._is_active_explicit_ref(raw_ref)
        is_browser_ref = ("browser" in raw_ref)

        if window_resolver is None:
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=(
                    "Window resolution is unavailable; cannot safely identify the active foreground window."
                ),
                candidates=[],
            )

        try:
            fg_win = window_resolver.get_foreground_window()
        except (WindowResolverError, OSError, RuntimeError) as exc:
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=(
                    f"Could not resolve '{target_entity or raw_ref}': foreground window observation "
                    f"failed ({type(exc).__name__}: {exc})."
                ),
                candidates=[],
            )
        if fg_win is None:
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=(
                    f"Could not resolve '{target_entity or raw_ref}': no active foreground window is available."
                ),
                candidates=[],
            )

        if (
            isinstance(fg_win.hwnd, bool)
            or not isinstance(fg_win.hwnd, int)
            or fg_win.hwnd <= 0
            or isinstance(fg_win.pid, bool)
            or not isinstance(fg_win.pid, int)
            or fg_win.pid <= 0
        ):
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message="Current foreground window lacks valid HWND or PID identity.",
                candidates=[],
            )

        if (
            not fg_win.is_visible
            or fg_win.display_state in (WindowDisplayState.HIDDEN, WindowDisplayState.MINIMIZED)
            or not fg_win.is_foreground
        ):
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message="Current foreground window is not visible in the foreground.",
                candidates=[],
            )

        fg_title = (fg_win.title or "").strip()
        if not fg_title:
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message="Current foreground window has no identifiable title.",
                candidates=[],
            )

        if is_browser_ref and not self._is_browser_window(fg_win):
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=(
                    f"Current foreground window '{fg_title}' is not a recognized browser."
                ),
                candidates=[],
            )

        try:
            proc_name = window_resolver.get_process_name(fg_win)
        except (WindowResolverError, OSError, RuntimeError) as exc:
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=(
                    f"Could not resolve '{target_entity or raw_ref}': process identity observation "
                    f"failed ({type(exc).__name__}: {exc})."
                ),
                candidates=[],
            )

        require_proc_id = bool(
            getattr(window_resolver, "require_process_identity", False)
            or intent.constraints.get("require_process_identity", False)
        )
        if require_proc_id and not proc_name:
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=(
                    f"Could not resolve '{target_entity or raw_ref}': trustworthy process identity "
                    f"is required but unavailable for foreground window '{fg_title}'."
                ),
                candidates=[],
            )

        fg_binding = EphemeralForegroundIdentity(
            hwnd=fg_win.hwnd,
            pid=fg_win.pid,
            title=fg_title,
            observed_at_monotonic=time.monotonic(),
            process_name=proc_name,
            require_still_foreground=True,
            require_process_identity=require_proc_id,
        )

        # Explicit "active window" / "current window" binds the fresh foreground observation
        if not is_active_explicit:
            # The user has to be in ARC's window to type "maximize it", so that window says nothing about "it".
            if raw_ref in ("it", "that") and window_resolver.is_own_window(fg_win) is True:
                return self._resolve_last_used_window(intent, goal, raw_ref, ref_key, context.last_used_window,
                                                      window_resolver)
            # Generic pronoun/demonstrative ("it", "this window", "that window"):
            # Reject unexplained stored active/last_opened disagreement OR stored vs live foreground conflict.
            if (
                context.active_app
                and context.last_opened_app
                and not getattr(context, "active_app_from_focus", False)
            ):
                act_norm = context.active_app.strip().lower().removesuffix(".exe")
                last_norm = context.last_opened_app.strip().lower().removesuffix(".exe")
                if act_norm != last_norm:
                    cands = [context.active_app, context.last_opened_app]
                    return intent, ContextResolutionResult(
                        status=ResolutionStatus.AMBIGUOUS,
                        clarification_message=(
                            f"Which item do you mean by '{target_entity or 'it'}'? "
                            f"Candidates: {', '.join(cands)}."
                        ),
                        candidates=cands,
                    )

            if context.active_app and not self._matches_window_identity(context.active_app, fg_win):
                cands = [context.active_app, fg_title]
                return intent, ContextResolutionResult(
                    status=ResolutionStatus.AMBIGUOUS,
                    clarification_message=(
                        f"Stored active application '{context.active_app}' conflicts with current "
                        f"foreground window '{fg_title}'. Please specify the target explicitly."
                    ),
                    candidates=cands,
                )

        enriched_intent = self._enrich_intent(
            intent,
            fg_title,
            ref_key=ref_key,
            foreground_binding=fg_binding,
            raw_ref=raw_ref,
        )
        return enriched_intent, ContextResolutionResult(
            status=ResolutionStatus.RESOLVED,
            resolved_entity=fg_title,
            candidates=[fg_title],
        )

    def _resolve_last_used_window(self, intent: Intent, goal: str, raw_ref: str, ref_key: Optional[str],
                                  last: Optional[LastUsedWindow], window_resolver: IWindowResolver
                                  ) -> Tuple[Intent, ContextResolutionResult]:
        """
        "it" typed in ARC's own window: the one window that ARC's last step opened or acted on. It is looked up again
        and bound by HWND, PID, process and title, which every action checks again just before it acts.

        If ARC opened an app but can't tell its window (an app that shows a window it already had), "it" becomes the
        app's name, as if the user had typed it, and several windows are refused. Not for closing: "it" is one window,
        but "close <app>" closes every window of the app.
        """
        def refused(status: ResolutionStatus, message: str) -> Tuple[Intent, ContextResolutionResult]:
            return intent, ContextResolutionResult(status=status, clarification_message=message, candidates=[])

        if last is None:
            return refused(ResolutionStatus.UNAVAILABLE, (
                f"ARC can't tell which window '{raw_ref}' is: its own window is in front, and its last step did not "
                f"open or change one. Please name the app."))
        try:
            found = [w for w in window_resolver.enumerate_windows()
                     if self._is_last_used(w, last, window_resolver) and not window_resolver.is_own_window(w)]
            process = window_resolver.get_process_name(found[0]) if len(found) == 1 else None
        except (WindowResolverError, OSError, RuntimeError) as exc:
            return refused(ResolutionStatus.UNAVAILABLE,
                           f"Could not resolve '{raw_ref}': the open windows could not be read ({type(exc).__name__}: {exc}).")
        if len(found) > 1:
            titles = ", ".join(f"'{w.title}'" for w in found[:3])
            return refused(ResolutionStatus.AMBIGUOUS,
                           f"'{raw_ref}' could be one of several windows ({titles}). Please name one by its title.")
        if found:
            needs_process = bool(getattr(window_resolver, "require_process_identity", False)
                                 or intent.constraints.get("require_process_identity", False))
            if needs_process and not process:
                return refused(ResolutionStatus.UNAVAILABLE,
                               f"Windows did not say which program '{found[0].title}' belongs to.")
            title = found[0].title.strip()
            binding = EphemeralForegroundIdentity(
                hwnd=found[0].hwnd, pid=found[0].pid, title=title, observed_at_monotonic=time.monotonic(),
                process_name=process, require_still_foreground=False, require_process_identity=needs_process,
                ttl_seconds=self._LAST_USED_TTL)
            return self._enrich_intent(intent, title, ref_key=ref_key, foreground_binding=binding, raw_ref=raw_ref), \
                ContextResolutionResult(status=ResolutionStatus.RESOLVED, resolved_entity=title, candidates=[title])
        if last.hwnd is not None or not last.app:
            return refused(ResolutionStatus.UNAVAILABLE,
                           f"The window that '{raw_ref}' refers to is no longer open. Please name the app.")
        if goal not in self._WINDOW_MANAGEMENT_GOALS or goal == "CLOSE_WINDOW":
            return refused(ResolutionStatus.AMBIGUOUS, (
                f"ARC can't tell which window of {last.app} it opened. "
                f"'close {last.app}' closes every window of {last.app}."))
        return self._enrich_intent(intent, last.app, ref_key=ref_key, raw_ref=raw_ref), ContextResolutionResult(
            status=ResolutionStatus.RESOLVED, resolved_entity=last.app, candidates=[last.app])

    # The user reads the question in this time. HWND, PID, process and title are checked again after the answer.
    _LAST_USED_TTL = 30.0

    @classmethod
    def _is_last_used(cls, window: WindowInfo, last: LastUsedWindow, window_resolver: IWindowResolver) -> bool:
        if not window.is_visible or not window.title.strip():
            return False
        if last.hwnd is not None:
            return (window.hwnd, window.pid, window.process_name) == (last.hwnd, last.pid, last.process_name)
        if last.launched_pids:  # Windows can give an ended process's ID to another program, so the app must fit too
            return window.pid in last.launched_pids and cls._matches_window_identity(last.app, window)
        if last.store_app_id and last.windows_before is not None:
            return (window.hwnd not in last.windows_before
                    and (window_resolver.get_store_app_id(window) or "").lower() == last.store_app_id.lower())
        return False

    def resolve(
        self,
        intent: Intent,
        context: Context,
        window_resolver: Optional[IWindowResolver] = None,
    ) -> Tuple[Intent, ContextResolutionResult]:
        """
        Inspect intent entities for contextual pronouns or references.
        
        Args:
            intent: Initial Intent object from IntentParser
            context: Current session Context from ContextStore
            window_resolver: Optional read-only IWindowResolver for fresh foreground queries
            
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

        # Unsupported tab-close & raw numeric defense-in-depth BEFORE contextual or app resolution
        if goal == "CLOSE_TAB":
            return intent, ContextResolutionResult(
                status=ResolutionStatus.UNAVAILABLE,
                clarification_message=(
                    "Unsupported action goal 'CLOSE_TAB'. ARC cannot address or close individual browser tabs."
                ),
                candidates=[],
            )
        if target_entity and goal in {
            "CLOSE", "CLOSE_APP", "CLOSE_WINDOW", "WINDOW_CLOSE",
            "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW",
            "RESTORE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
        }:
            if (
                is_tab_reference_text(target_entity)
                or self._is_independent_tab_reference(target_entity)
                or (" - " not in target_entity and re.search(r"\btabs?\b", target_entity.lower()))
            ):
                return intent, ContextResolutionResult(
                    status=ResolutionStatus.UNAVAILABLE,
                    clarification_message=(
                        f"Unsupported tab close target '{target_entity}'. ARC cannot address or close individual browser tabs."
                    ),
                    candidates=[],
                )
            if (
                goal in {"CLOSE_WINDOW", "WINDOW_CLOSE"} | self._WINDOW_MANAGEMENT_GOALS
                and is_positional_or_relational_window_target(target_entity, allow_contextual_demonstrative_window=True)
                and getattr(intent, "_foreground_binding", None) is None
            ):
                return intent, ContextResolutionResult(
                    status=ResolutionStatus.UNAVAILABLE,
                    clarification_message=(
                        f"Invalid window target '{target_entity}': positional or relational words are never valid window targets."
                    ),
                    candidates=[],
                )
            if (
                goal in {"CLOSE", "CLOSE_APP", "CLOSE_WINDOW", "WINDOW_CLOSE"}
                and is_raw_numeric_window_target(target_entity)
                and getattr(intent, "_foreground_binding", None) is None
            ):
                return intent, ContextResolutionResult(
                    status=ResolutionStatus.UNAVAILABLE,
                    clarification_message=(
                        f"Invalid numeric target '{target_entity}' for '{goal}'."
                    ),
                    candidates=[],
                )

        # If entity is present and NOT a contextual reference, return resolved
        if target_entity and not is_contextual_ref:
            return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

        if not target_entity:
            if goal in [
                "OPEN_APP", "OPEN_FILE", "OPEN_WEBSITE", "OPEN_IN_BROWSER", "CREATE_NEW_FILE",
                "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW", "RESTORE_WINDOW",
                "CLOSE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
            ]:
                return intent, ContextResolutionResult(
                    status=ResolutionStatus.UNAVAILABLE,
                    clarification_message=f"Missing required target for action '{goal}'.",
                    candidates=[]
                )
            if goal in ["CLOSE", "CLOSE_APP"]:
                return intent, ContextResolutionResult(
                    status=ResolutionStatus.UNAVAILABLE,
                    clarification_message=(
                        "Missing close target: please specify which application or window to close "
                        "(e.g., 'close Notepad' or 'close this window')."
                    ),
                    candidates=[],
                )
            return intent, ContextResolutionResult(status=ResolutionStatus.RESOLVED)

        raw_ref = target_entity.strip().lower() if target_entity else "it"
        is_last_explicit = self._is_last_explicit_ref(raw_ref)
        is_active_explicit = self._is_active_explicit_ref(raw_ref)
        needs_live_foreground = self._needs_live_foreground(goal, raw_ref, bool(target_entity))
        if needs_live_foreground:
            return self._resolve_window_foreground(
                intent=intent,
                goal=goal,
                raw_ref=raw_ref,
                ref_key=ref_key,
                target_entity=target_entity,
                context=context,
                window_resolver=window_resolver,
            )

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
        enriched_intent = self._enrich_intent(intent, resolved_val, ref_key=ref_key, raw_ref=raw_ref)
        
        return enriched_intent, ContextResolutionResult(
            status=ResolutionStatus.RESOLVED,
            resolved_entity=resolved_val,
            candidates=[resolved_val]
        )

    def _needs_live_foreground(self, goal: Any, raw_ref: str, has_target: bool) -> bool:
        """Whether a contextual reference is resolved by binding the live foreground window (HWND/PID)."""
        is_last_explicit = self._is_last_explicit_ref(raw_ref)
        is_active_explicit = self._is_active_explicit_ref(raw_ref)
        is_generic_close_pronoun = goal in ["CLOSE", "CLOSE_TAB"] and has_target and raw_ref in ("it", "that", "this")
        return bool(
            (goal in self._WINDOW_MANAGEMENT_GOALS and not (is_last_explicit and not is_active_explicit))
            or (
                goal in ["CLOSE", "CLOSE_TAB"]
                and "window" in raw_ref
                and not (is_last_explicit and not is_active_explicit)
            )
            or is_generic_close_pronoun
        )

    def binds_live_foreground_window(self, intent: Any) -> bool:
        """
        M8.2: True when this intent's contextual target would be resolved to the live foreground window
        (an HWND/PID binding), False when it would be resolved from stored context by name (e.g. "close the
        last app"). Read-only; used to reject, before a chain starts, contextual steps that cannot be tied
        to a specific window.
        """
        try:
            goal = getattr(intent, "goal", None)
            entities = getattr(intent, "entities", None) or {}
            for key in ["target", "target_app", "path_ref", "website", "browser"]:
                val = entities.get(key)
                if isinstance(val, str) and val.strip() and self._is_contextual_reference(val.strip()):
                    return self._needs_live_foreground(goal, val.strip().lower(), True)
        except Exception:
            return False
        return False

    @staticmethod
    def _is_independent_tab_reference(text: str) -> bool:
        """ContextResolver-local semantic check against browser tab targets (defense-in-depth)."""
        if not isinstance(text, str):
            return False
        s = re.sub(r"\s+", " ", text.strip()).rstrip(".,;!? \t").lower().replace("\u2019", "'")
        if not s or " - " in s or not re.search(r"\btabs?\b", s):
            return False
        owners = (
            r"(?:google\s+chrome|chrome|microsoft\s+edge|ms\s+edge|edge|mozilla\s+firefox|firefox|"
            r"brave\s+browser|brave|opera|safari|vivaldi|arc\s+browser|arc|comet\s+browser|browser|"
            r"(?:(?:this|that|the|my|active|current|focused|foreground|same)\s+)?windows?)"
        )
        prev = None
        while s != prev:
            prev = s
            s = re.sub(r"(?:,\s*|\s+)(?:right\s+now|now|please|immediately|quickly|already|pls|plz)$", "", s).strip(" ,.;!?\t")
            s = re.sub(r"\s+(?:that|which)\s+(?:is|are|was|were)(?:\s+\w+){0,2}\s+(?:open|active|focused|selected|current|pinned|duplicated)\b", "", s).strip(" ,.;!?\t")
            s = re.sub(rf"^(?:in|on|of|from|inside|for|within)\s+(?:the\s+|my\s+)?{owners},?\s+(.+)$", r"\1", s).strip()
        owner_words = frozenset({
            "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
            "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
            "window", "windows", "tab", "tabs", "one",
        })
        vocab = frozenset({
            "tab", "tabs", "the", "a", "an", "this", "that", "my", "our", "your",
            "all", "every", "each", "any", "another", "other", "both", "these",
            "those", "one", "ones", "it", "me", "here", "there", "currently",
            "presently", "still",
            "chrome", "google", "edge", "microsoft", "ms", "firefox", "mozilla",
            "brave", "opera", "safari", "vivaldi", "arc", "comet", "browser",
            "window", "windows",
            "current", "active", "present", "focused", "foreground", "previous", "prev",
            "last", "open", "opened", "new", "next", "pinned", "unpinned", "duplicate",
            "duplicated", "selected", "highlighted", "remaining", "corresponding",
            "matching", "cloned", "main", "primary", "inactive", "background",
            "incognito", "private", "blank", "empty", "recent", "muted", "audible",
            "left", "right", "leftmost", "rightmost", "middle", "center", "centre",
            "front", "back", "end", "far", "immediate", "immediately", "direct",
            "directly", "just", "very", "hand", "side", "adjacent", "neighboring",
            "neighbouring", "beside", "near", "by", "around", "to", "on", "at", "from",
            "of", "in", "for", "within", "inside", "before", "after", "relative",
            "first", "second", "third", "fourth", "fifth", "sixth", "seventh",
            "eighth", "ninth", "tenth", "penultimate",
        })
        s = re.sub(r"\b([a-z0-9]+)(?:'s|s')\b", lambda m: m.group(1) if m.group(1) in owner_words else m.group(0), s)
        s = re.sub(r"[,.;!?-]", " ", s)
        tokens = [t for t in s.split() if t]
        if not tokens or ("tab" not in tokens and "tabs" not in tokens):
            return False
        return all(t in vocab or bool(re.match(r"^(?:#?\d+|\d+(?:st|nd|rd|th))$", t)) for t in tokens)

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
            "tool", "window", "page", "report", "notes", "doc", "folder"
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
        for verb in ["open ", "launch ", "start ", "run ", "close ", "reopen ", "focus ", "minimize ", "maximize ", "restore ", "move ", "resize ", "switch to "]:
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

        if goal in [
            "FOCUS_WINDOW", "MINIMIZE_WINDOW", "MAXIMIZE_WINDOW",
            "RESTORE_WINDOW", "CLOSE_WINDOW", "MOVE_WINDOW", "RESIZE_WINDOW",
            "CLOSE", "CLOSE_APP", "CLOSE_TAB",
        ]:
            is_active_explicit = (
                any(m in ref for m in ["active ", "current ", "foreground"])
                or ref in ["active window", "current window", "active app", "current app", "active application", "current application"]
            )
            is_last_explicit = any(
                m in ref for m in [
                    "last opened", "just opened", "previously opened",
                    "previous app", "previous application", "previous window",
                    "last app", "last application", "last window",
                    "i just opened", "was opened", "i opened",
                ]
            )

            if goal in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"] and is_file_ref:
                if context.last_referenced_file:
                    candidates.append(context.last_referenced_file)
                return candidates

            if is_browser_ref:
                if is_active_explicit:
                    if context.active_app and self._is_browser(context.active_app):
                        candidates.append(context.active_app)
                elif is_last_explicit:
                    if context.last_opened_browser:
                        candidates.append(context.last_opened_browser)
                else:
                    if context.last_opened_browser:
                        candidates.append(context.last_opened_browser)
                    elif context.active_app and self._is_browser(context.active_app):
                        candidates.append(context.active_app)
                return candidates

            if is_active_explicit and not is_last_explicit:
                if context.active_app:
                    candidates.append(context.active_app)
                return candidates

            if is_last_explicit and not is_active_explicit:
                if context.last_opened_app:
                    candidates.append(context.last_opened_app)
                elif (
                    goal in ["CLOSE", "CLOSE_APP", "CLOSE_TAB"]
                    and "window" not in ref
                    and context.active_app
                ):
                    # Preserve legacy app-close anaphora ("close the application I just opened") when
                    # only active_app is populated in verified context.
                    candidates.append(context.active_app)
                return candidates

            # Generic contextual reference (e.g., "it", "this window", "that window"):
            # Never substitute last_opened_app when active_app is unavailable, and never
            # silently resolve unexplained disagreement between active_app and last_opened_app.
            if not context.active_app:
                return candidates

            candidates.append(context.active_app)
            if (
                context.last_opened_app
                and not getattr(context, "active_app_from_focus", False)
            ):
                act_norm = context.active_app.strip().lower().removesuffix(".exe")
                last_norm = context.last_opened_app.strip().lower().removesuffix(".exe")
                if act_norm != last_norm:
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

    def _enrich_intent(
        self,
        intent: Intent,
        resolved_val: str,
        ref_key: Optional[str] = None,
        foreground_binding: Optional[EphemeralForegroundIdentity] = None,
        raw_ref: str = "",
    ) -> Intent:
        """Enrich Intent dataclass with resolved entity and optional ephemeral foreground binding."""
        new_entities = dict(intent.entities)
        new_goal = intent.goal

        if ref_key == "browser":
            new_entities["browser"] = resolved_val
        elif intent.goal in ["CLOSE", "CLOSE_TAB"] and ("window" in raw_ref or foreground_binding is not None):
            new_entities.pop("target_app", None)
            new_entities["target"] = resolved_val
            new_goal = "CLOSE_WINDOW"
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

        mode = getattr(intent, "match_mode", "process")
        if mode not in ("process", "title"):
            mode = "process"
        return Intent(
            goal=new_goal,
            entities=new_entities,
            constraints=dict(intent.constraints),
            context=dict(intent.context),
            confidence=intent.confidence,
            required_actions=list(intent.required_actions),
            raw_command=intent.raw_command,
            match_mode=mode,
            _foreground_binding=foreground_binding,
        )
