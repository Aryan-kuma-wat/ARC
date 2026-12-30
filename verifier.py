"""
ARC Verifier Component - Milestone 1B
Evaluates raw ObservationData telemetry against ExpectedState to produce VerificationResult.
"""

from typing import Dict, Any, Optional
from models import ExpectedState, VerificationResult, ExecutionStatus, FailureCategory


# The unmatched condition of every web step that went well as far as ARC can see. activity_report says it in fewer words.
PAGE_NOT_SEEN = "exact_url_unconfirmed"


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

        # 3. Window state invariant verification (Milestone M5D.4)
        if expected_state.window_state:
            exp_win = expected_state.window_state
            win_obs = observation_data.get("window")

            if not win_obs or not win_obs.get("telemetry_available", True):
                return VerificationResult(
                    verified=False,
                    status=ExecutionStatus.NOT_VERIFIED,
                    category=FailureCategory.OBSERVATION_FAILED,
                    details=f"Window telemetry unavailable for {action_name}.",
                    telemetry_available=False,
                    unmatched_conditions=["window_telemetry_unavailable"],
                )

            obs_error = win_obs.get("error")
            if obs_error == "RESOLVER_UNAVAILABLE":
                return VerificationResult(
                    verified=False,
                    status=ExecutionStatus.NOT_VERIFIED,
                    category=FailureCategory.OBSERVATION_FAILED,
                    details=f"Window resolver unavailable during verification for {action_name}.",
                    telemetry_available=False,
                    unmatched_conditions=["resolver_unavailable"],
                )

            if obs_error == "AMBIGUOUS_TARGET":
                return VerificationResult(
                    verified=False,
                    status=ExecutionStatus.FAILED,
                    category=FailureCategory.VERIFICATION_FAILED,
                    details=f"Verification failed for {action_name}: {win_obs.get('details', 'Ambiguous window target.')}",
                    telemetry_available=True,
                    matched_conditions=matched_conditions,
                    unmatched_conditions=["ambiguous_target"],
                )

            if obs_error == "INVALID_TARGET":
                return VerificationResult(
                    verified=False,
                    status=ExecutionStatus.FAILED,
                    category=FailureCategory.VERIFICATION_FAILED,
                    details=f"Verification failed for {action_name}: {win_obs.get('details', 'Invalid window target.')}",
                    telemetry_available=True,
                    matched_conditions=matched_conditions,
                    unmatched_conditions=["invalid_target"],
                )

            if getattr(exp_win, "expect_closed", False):
                # Close verification (Milestone M5D.10)
                if win_obs.get("is_closed") is True or (win_obs.get("exists") is False and not obs_error):
                    obs_h = win_obs.get("hwnd")
                    matched_conditions.append(f"Window HWND {obs_h} is confirmed closed")
                else:
                    obs_h = win_obs.get("hwnd")
                    unmatched_conditions.append(f"Window HWND {obs_h} remained open / present after close request")
                    if win_obs.get("is_responsive") is False:
                        unmatched_conditions.append(f"Window HWND {obs_h} is hung / unresponsive (possible modal prompt)")
            elif not win_obs.get("exists") or obs_error == "WINDOW_NOT_FOUND":
                unmatched_conditions.append(f"Target window does not exist or closed for {action_name}")

            else:
                obs_hwnd = win_obs.get("hwnd")
                fg_hwnd = win_obs.get("foreground_hwnd")
                obs_is_fg = win_obs.get("is_foreground")
                obs_display = win_obs.get("display_state")
                obs_visible = win_obs.get("is_visible")
                obs_responsive = win_obs.get("is_responsive")

                # A. Foreground Invariant
                if exp_win.require_foreground:
                    if obs_is_fg is True and fg_hwnd is not None and fg_hwnd == obs_hwnd:
                        matched_conditions.append(f"Window HWND {obs_hwnd} is foreground")
                    else:
                        unmatched_conditions.append(
                            f"Window HWND {obs_hwnd} is NOT foreground (foreground is HWND {fg_hwnd})"
                        )

                # B. Display State Invariant
                if exp_win.expected_display_state is not None:
                    expected_ds_val = (
                        exp_win.expected_display_state.value
                        if hasattr(exp_win.expected_display_state, "value")
                        else str(exp_win.expected_display_state)
                    )
                    if obs_display == "UNKNOWN" or obs_display is None:
                        unmatched_conditions.append(
                            f"Window display state is unknown or indeterminate: {obs_display}"
                        )
                    elif obs_display == expected_ds_val:
                        matched_conditions.append(f"Window display state is {expected_ds_val}")
                    else:
                        unmatched_conditions.append(
                            f"Window display state is '{obs_display}', expected '{expected_ds_val}'"
                        )

                # C. Visibility Invariant
                if exp_win.require_visible:
                    if obs_visible is True:
                        matched_conditions.append(f"Window HWND {obs_hwnd} is visible")
                    else:
                        unmatched_conditions.append(f"Window HWND {obs_hwnd} is NOT visible")

                # D. Responsiveness Invariant
                if exp_win.require_responsive:
                    if obs_responsive is True:
                        matched_conditions.append(f"Window HWND {obs_hwnd} is responsive")
                    else:
                        unmatched_conditions.append(f"Window HWND {obs_hwnd} is hung / unresponsive")

                # E. Position Invariant (Milestone M5D.12)
                exp_x = getattr(exp_win, "expected_x", None)
                exp_y = getattr(exp_win, "expected_y", None)
                if exp_x is not None or exp_y is not None:
                    obs_x = win_obs.get("x")
                    obs_y = win_obs.get("y")
                    if obs_x is None or obs_y is None:
                        unmatched_conditions.append(
                            f"Window HWND {obs_hwnd} coordinates unavailable in telemetry (observed x={obs_x}, y={obs_y})"
                        )
                    else:
                        if exp_x is not None:
                            if obs_x == exp_x:
                                matched_conditions.append(f"Window HWND {obs_hwnd} X position is {obs_x}")
                            else:
                                unmatched_conditions.append(
                                    f"Window HWND {obs_hwnd} X position is {obs_x}, expected {exp_x}"
                                )
                        if exp_y is not None:
                            if obs_y == exp_y:
                                matched_conditions.append(f"Window HWND {obs_hwnd} Y position is {obs_y}")
                            else:
                                unmatched_conditions.append(
                                    f"Window HWND {obs_hwnd} Y position is {obs_y}, expected {exp_y}"
                                )

                # F. Dimension Invariant (Milestone M5D.13)
                exp_w = getattr(exp_win, "expected_width", None)
                exp_h = getattr(exp_win, "expected_height", None)
                if exp_w is not None or exp_h is not None:
                    obs_w = win_obs.get("width")
                    obs_h = win_obs.get("height")
                    if obs_w is None or obs_h is None:
                        unmatched_conditions.append(
                            f"Window HWND {obs_hwnd} dimensions unavailable in telemetry (observed width={obs_w}, height={obs_h})"
                        )
                    else:
                        if exp_w is not None:
                            if obs_w == exp_w:
                                matched_conditions.append(f"Window HWND {obs_hwnd} width is {obs_w}")
                            else:
                                unmatched_conditions.append(
                                    f"Window HWND {obs_hwnd} width is {obs_w}, expected {exp_w}"
                                )
                        if exp_h is not None:
                            if obs_h == exp_h:
                                matched_conditions.append(f"Window HWND {obs_hwnd} height is {obs_h}")
                            else:
                                unmatched_conditions.append(
                                    f"Window HWND {obs_hwnd} height is {obs_h}, expected {exp_h}"
                                )

        # M6.2 Outcome-specific verification for dynamic UWP, FileOpen, and WebOpen
        action_kind = getattr(expected_state, "action_kind", None) or observation_data.get("action_kind")
        if action_kind == "uwp_launch":
            return self._verify_uwp_launch(expected_state, observation_data, action_name, matched_conditions, unmatched_conditions)
        if action_kind == "file_open":
            return self._verify_file_open(expected_state, observation_data, action_name, matched_conditions, unmatched_conditions)
        if action_kind == "web_open":
            return self._verify_web_open(expected_state, observation_data, action_name, matched_conditions, unmatched_conditions)

        if action_kind == "app_close":
            return self._verify_app_close(expected_state, observation_data.get("app_close") or {})
        if action_kind == "file_change":
            return self._verify_file_change(expected_state.file_change or {}, observation_data.get("file_change") or {},
                                            action_name)

        # Check if process/file/window verification was unsupported/uncertain
        if not expected_state.process_name and not expected_state.file_path and not expected_state.window_state:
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
            elif expected_state.window_state and (win_obs and not win_obs.get("exists")):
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

        # M6.4.1 launch-delta gate: a running process of the expected name is not proof that
        # THIS launch worked. Require a new PID absent from the pre-execution baseline.
        if (
            action_kind == "app_launch"
            or getattr(expected_state, "requires_launch_delta_for_success", False) is True
        ):
            delta = observation_data.get("app_launch_outcome")
            if not isinstance(delta, dict) or delta.get("process_telemetry_available") is not True:
                return VerificationResult(
                    verified=False,
                    status=ExecutionStatus.NOT_VERIFIED,
                    category=FailureCategory.OBSERVATION_FAILED,
                    details=(
                        f"Process '{expected_state.process_name}' is running, but pre/post process telemetry "
                        f"was unavailable to confirm a fresh launch for {action_name}."
                    ),
                    telemetry_available=False,
                    matched_conditions=matched_conditions,
                    unmatched_conditions=["launch_delta_unavailable"],
                )
            if delta.get("new_pid") is not True and delta.get("was_open_window") is True:
                return VerificationResult(
                    verified=True,
                    status=ExecutionStatus.PARTIAL,
                    category=None,
                    details=(f"'{expected_state.process_name}' was already running and has a window. "
                             "ARC can't tell whether this step did anything more."),
                    telemetry_available=True,
                    matched_conditions=matched_conditions,
                    unmatched_conditions=["no_new_process"],
                )
            if delta.get("new_pid") is not True:
                return VerificationResult(
                    verified=False,
                    status=ExecutionStatus.NOT_VERIFIED,
                    category=FailureCategory.VERIFICATION_FAILED,
                    details=(
                        f"No new '{expected_state.process_name}' process that stayed alive appeared after {action_name}; "
                        "the launch may have reused an existing instance, exited early, or done nothing."
                    ),
                    telemetry_available=True,
                    matched_conditions=matched_conditions,
                    unmatched_conditions=["no_new_process"],
                )
            matched_conditions.append(
                f"New process '{expected_state.process_name}' PID(s) {delta.get('new_pids')} absent from baseline"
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

    @staticmethod
    def _verify_app_close(expected_state: ExpectedState, seen: Dict[str, Any]) -> VerificationResult:
        """SUCCESS only when no window of the app is left and, for an ordinary app, its program has ended."""
        if seen.get("telemetry_available") is not True:
            status, details = ExecutionStatus.NOT_VERIFIED, "The windows on the desktop could not be read."
        elif seen["open"]:
            status, details = ExecutionStatus.FAILED, (
                "A window of the app is still open. It may be waiting for an answer, such as saving your work.")
        elif seen["hidden"]:
            status, details = ExecutionStatus.NOT_VERIFIED, (
                "The app may still have a window that is not on this screen, for example in the tray or on another desktop.")
        elif seen.get("running") is not False:
            running = "is still running" if seen["running"] else "may still be running, which could not be checked"
            return VerificationResult(verified=True, status=ExecutionStatus.PARTIAL, category=None,
                                      details=f"Every window of the app is closed, but its program {running}.",
                                      matched_conditions=["No window of the app is open"])
        else:
            return VerificationResult(verified=True, status=ExecutionStatus.SUCCESS, details=expected_state.description,
                                      matched_conditions=["No window of the app is open"])
        return VerificationResult(verified=False, status=status, category=FailureCategory.VERIFICATION_FAILED,
                                  details=details, unmatched_conditions=[details])

    @staticmethod
    def _verify_file_change(change: Dict[str, Any], seen: Dict[str, Any], action_name: str) -> VerificationResult:
        """M11: SUCCESS only when the disk shows the exact change that was approved."""
        kind, original = change.get("kind"), change.get("source_identity")
        source, destination = seen.get("source"), seen.get("destination")
        if kind == "create":
            checks = [("the new folder exists", destination is not None and destination[0] == "folder")]
        elif kind == "move":
            checks = [("the original name is gone", source is None),
                      ("the item at the destination is the original one",
                       bool(original) and destination is not None and destination[:3] == original[:3])]
        elif kind == "copy":
            checks = [("the original is unchanged", bool(original) and source == original),
                      ("the copy is a separate file",
                       bool(original) and destination is not None and destination[:3] != original[:3]),
                      ("the contents are identical", seen.get("same_content") is True)]
        else:
            checks = [("the kind of change is known", False)]
        matched = [text for text, ok in checks if ok]
        unmatched = [text for text, ok in checks if not ok]
        if not unmatched:
            return VerificationResult(verified=True, status=ExecutionStatus.SUCCESS, matched_conditions=matched,
                                      details=f"Checked on disk for {action_name}: {', '.join(matched)}.")
        # A move whose original is gone did happen; only which file arrived is unclear (some drives reuse ids).
        unclear = kind == "move" and source is None and destination is not None
        return VerificationResult(
            verified=False,
            status=ExecutionStatus.NOT_VERIFIED if unclear else ExecutionStatus.FAILED,
            category=FailureCategory.VERIFICATION_FAILED,
            details=f"Could not confirm on disk for {action_name} that: {', '.join(unmatched)}.",
            matched_conditions=matched, unmatched_conditions=unmatched,
        )

    def _verify_uwp_launch(
        self,
        expected_state: ExpectedState,
        observation_data: Dict[str, Any],
        action_name: str,
        matched_conditions: list,
        unmatched_conditions: list,
    ) -> VerificationResult:
        """Truthfully verify UWP launch using package/process/window identity without fabricating names."""
        if unmatched_conditions:
            category = FailureCategory.TIMEOUT if observation_data.get("timed_out") else FailureCategory.APP_NOT_FOUND
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.FAILED,
                category=category,
                details=(
                    f"Verification failed for {action_name}: {', '.join(unmatched_conditions)}"
                ),
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=unmatched_conditions,
            )

        uwp_obs = observation_data.get("uwp") or {}
        uwp_id = getattr(expected_state, "uwp_app_id", None) or uwp_obs.get("uwp_app_id")

        if expected_state.process_name and observation_data.get("process_running") is True and not uwp_obs.get("shared_host_only"):
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details=f"UWP application process '{expected_state.process_name}' verified running for '{uwp_id}'.",
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[],
            )

        if uwp_obs.get("package_process_running") is True and not uwp_obs.get("shared_host_only"):
            procs = ", ".join(uwp_obs.get("package_processes") or [])
            matched_conditions.append(f"UWP package process running: {procs}")
            if uwp_obs.get("window_matched"):
                win = uwp_obs.get("matched_window") or {}
                matched_conditions.append(
                    f"Package-attributed window HWND {win.get('hwnd')} ('{win.get('title')}') observed"
                )
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details=f"UWP package process ({procs}) verified running for '{uwp_id}' (UI content not inspected).",
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[],
            )

        if uwp_obs.get("shared_host_window_matched"):
            win = uwp_obs.get("matched_window") or {}
            matched_conditions.append(
                f"Shared-host ApplicationFrameWindow HWND {win.get('hwnd')} ('{win.get('title')}') matched display hint"
            )
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.PARTIAL,
                category=None,
                details=(
                    f"Shared host ApplicationFrameHost.exe window '{win.get('title')}' observed, "
                    f"but package-level process identity for '{uwp_id}' could not be independently confirmed."
                ),
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=["uwp_package_process_unconfirmed"],
            )

        if uwp_obs.get("package_process_running") is False and not uwp_obs.get("shared_host_only"):
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.FAILED,
                category=FailureCategory.APP_NOT_FOUND,
                details=f"UWP application '{uwp_id}' process did not appear after launch.",
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[f"UWP package '{uwp_id}' not running"],
            )

        reason = (
            f"Only shared host process was observed without target window identity for '{uwp_id}'; "
            "launch could not be independently verified."
            if uwp_obs.get("shared_host_only")
            else f"UWP launch accepted for '{uwp_id}', but dedicated process/window telemetry could not verify execution."
        )
        return VerificationResult(
            verified=False,
            status=ExecutionStatus.NOT_VERIFIED,
            category=FailureCategory.OBSERVATION_FAILED,
            details=reason,
            telemetry_available=False,
            matched_conditions=matched_conditions,
            unmatched_conditions=["uwp_runtime_unverified"],
        )

    def _verify_file_open(
        self,
        expected_state: ExpectedState,
        observation_data: Dict[str, Any],
        action_name: str,
        matched_conditions: list,
        unmatched_conditions: list,
    ) -> VerificationResult:
        """Distinguish disk existence from viewer launch and target window opening."""
        if observation_data.get("file_exists") is False or unmatched_conditions:
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.FAILED,
                category=FailureCategory.FILE_NOT_FOUND,
                details=f"Verification failed for {action_name}: {', '.join(unmatched_conditions)}",
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=unmatched_conditions,
            )

        if observation_data.get("file_exists") is None:
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.NOT_VERIFIED,
                category=FailureCategory.OBSERVATION_FAILED,
                details="File existence telemetry unavailable.",
                telemetry_available=False,
                unmatched_conditions=["file_telemetry_unavailable"],
            )

        file_obs = observation_data.get("file_outcome") or {}
        if file_obs.get("window_matched"):
            win = file_obs.get("matched_window") or {}
            matched_conditions.append(
                f"Target-matched viewer window HWND {win.get('hwnd')} ('{win.get('title')}') observed"
            )
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details=(
                    f"Target '{expected_state.file_path}' exists and matching viewer window "
                    f"'{win.get('title')}' was observed (document contents not inspected)."
                ),
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[],
            )

        if file_obs.get("new_viewer_process"):
            new_procs = ", ".join(file_obs.get("new_viewer_processes") or [])
            matched_conditions.append(f"New viewer process observed: {new_procs}")
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.PARTIAL,
                category=None,
                details=(
                    f"Target exists and new viewer process ({new_procs}) launched, "
                    "but opening/rendering of this specific file could not be independently confirmed."
                ),
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[],
            )

        return VerificationResult(
            verified=False,
            status=ExecutionStatus.NOT_VERIFIED,
            category=FailureCategory.OBSERVATION_FAILED,
            details=(
                f"Target '{expected_state.file_path}' exists on disk, but viewer launch or opening "
                "could not be confirmed (generic viewer already running or window/process delta unavailable)."
            ),
            telemetry_available=False,
            matched_conditions=matched_conditions,
            unmatched_conditions=["viewer_opening_unconfirmed"],
        )

    def _verify_web_open(
        self,
        expected_state: ExpectedState,
        observation_data: Dict[str, Any],
        action_name: str,
        matched_conditions: list,
        unmatched_conditions: list,
    ) -> VerificationResult:
        """Distinguish already-running browser, fresh launch, and target-matched browser window evidence."""
        if unmatched_conditions or observation_data.get("process_running") is False:
            category = FailureCategory.TIMEOUT if observation_data.get("timed_out") else FailureCategory.APP_NOT_FOUND
            details = (
                f"Verification timed out for {action_name}: Browser '{expected_state.process_name}' did not appear."
                if category == FailureCategory.TIMEOUT
                else f"Verification failed for {action_name}: {', '.join(unmatched_conditions)}"
            )
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.FAILED,
                category=category,
                details=details,
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=unmatched_conditions,
            )

        if observation_data.get("process_running") is None:
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.NOT_VERIFIED,
                category=FailureCategory.OBSERVATION_FAILED,
                details="Browser process telemetry unavailable.",
                telemetry_available=False,
                unmatched_conditions=["browser_telemetry_unavailable"],
            )

        web_obs = observation_data.get("web_outcome") or {}
        target_url = expected_state.url_domain or observation_data.get("url_domain")

        # 1. Explicit exact-URL confirmation ONLY yields SUCCESS when reliable target-specific
        # telemetry confirms exact requested URL matches (not merely hostname/title substring).
        confirmed_url = web_obs.get("confirmed_url")
        if (
            web_obs.get("exact_url_confirmed") is True
            and isinstance(confirmed_url, str)
            and target_url
            and confirmed_url.strip() == str(target_url).strip()
        ):
            matched_conditions.append(f"Exact target URL telemetry confirmed: '{confirmed_url}'")
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.SUCCESS,
                category=None,
                details=f"Browser target telemetry confirmed acceptance of exact URL '{target_url}' (page DOM rendering not inspected).",
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[],
            )

        # 2. Browser was already running before execution, and there is no new launch PID, no new host-window delta
        # and no sign that it took the address over from the process ARC started
        if web_obs.get("browser_already_running") and not web_obs.get("new_browser_pid") \
                and not web_obs.get("window_matched") and web_obs.get("handed_over") is not True:
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.NOT_VERIFIED,
                category=FailureCategory.OBSERVATION_FAILED,
                details=(
                    f"Browser '{expected_state.process_name}' was already running prior to execution; "
                    f"acceptance of '{target_url}' could not be confirmed from process existence alone."
                ),
                telemetry_available=False,
                matched_conditions=matched_conditions,
                unmatched_conditions=["url_acceptance_unconfirmed"],
            )

        # 3. Hostname/title match or fresh browser process launch -> PARTIAL (never exact-URL SUCCESS)
        if web_obs.get("window_matched"):
            detail_cond = web_obs.get("window_match_detail") or f"Browser window title matched host for '{target_url}'"
            matched_conditions.append(detail_cond)
            return VerificationResult(
                verified=True,
                status=ExecutionStatus.PARTIAL,
                category=None,
                details=(
                    f"Browser '{expected_state.process_name}' window title matched host for '{target_url}', "
                    "but exact URL acceptance and page rendering cannot be confirmed without browser inspection."
                ),
                telemetry_available=True,
                matched_conditions=matched_conditions,
                unmatched_conditions=[PAGE_NOT_SEEN],
            )

        if web_obs.get("process_telemetry_available") is False and not web_obs.get("browser_already_running"):
            return VerificationResult(
                verified=False,
                status=ExecutionStatus.NOT_VERIFIED,
                category=FailureCategory.OBSERVATION_FAILED,
                details=(
                    f"Browser '{expected_state.process_name}' process is running, but pre-execution baseline "
                    f"was unavailable to distinguish fresh launch or confirm '{target_url}'."
                ),
                telemetry_available=False,
                matched_conditions=matched_conditions,
                unmatched_conditions=["url_acceptance_unconfirmed"],
            )

        return VerificationResult(
            verified=True,
            status=ExecutionStatus.PARTIAL,
            category=None,
            details=(
                f"Browser '{expected_state.process_name}' is running for '{target_url}', "
                "but exact URL acceptance and page rendering could not be confirmed."
            ),
            telemetry_available=True,
            matched_conditions=matched_conditions,
            unmatched_conditions=[PAGE_NOT_SEEN],
        )
