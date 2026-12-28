"""
ARC Observer Component - Milestone 1B
Gathers current OS system state telemetry without evaluation.
"""

import csv
import filecmp
import io
import os
import math
import time
import subprocess
from typing import Dict, Any, Optional, List, Tuple
from executor import windows_program
from file_access import FileAccessError, identity
from models import ExpectedState, ExpectedWindowState, WindowDisplayState, WindowInfo
from window_resolver import EXPLORER, STORE_FRAME_HOST, IWindowResolver, WindowResolverError, is_store_frame, shows_app
from windows_resolver import running_processes


# tasklist can take more than ten seconds while a large app is starting. After this time the list is read from Windows
# directly (running_processes). That is not the first way, because it is so fast that a new program may not be there yet.
TASKLIST_TIMEOUT_S = 5
_Process = subprocess.Popen  # bound at import, so that a patched subprocess.Popen is not taken for a class


class Observer:
    """Gathers actual OS system state observations into raw telemetry objects"""

    SHARED_UWP_HOST_PROCESSES = frozenset({"applicationframehost.exe"})

    _IGNORED_BACKGROUND_PROCESSES = frozenset({
        "svchost.exe", "conhost.exe", "tasklist.exe", "dllhost.exe",
        "runtimebroker.exe", "searchprotocolhost.exe", "searchindexer.exe",
        "wmiprvse.exe", "backgroundtaskhost.exe", "ctfmon.exe",
        "csrss.exe", "wininit.exe", "services.exe", "smartscreen.exe", "audiodg.exe",
    })

    _GENERIC_FILE_VIEWER_PROCESSES = frozenset({
        "explorer.exe", "notepad.exe", "winword.exe", "excel.exe", "powerpnt.exe",
        "acrord32.exe", "acrobat.exe", "foxitpdfreader.exe", "code.exe",
        "msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "photos.exe",
        "mediaplayer.exe", "vlc.exe",
    })

    def __init__(
        self,
        timeout_seconds: float = 2.0,
        poll_interval: float = 0.15,
        window_resolver: Optional[IWindowResolver] = None,
        launch_settle_seconds: float = 0.5,
    ):
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds < 0:
            raise ValueError(f"timeout_seconds must be a non-negative number, got {timeout_seconds!r}")
        if not isinstance(poll_interval, (int, float)) or poll_interval <= 0:
            raise ValueError(f"poll_interval must be a positive number, got {poll_interval!r}")
        self.timeout_seconds = float(timeout_seconds)
        self.poll_interval = float(poll_interval)
        self.window_resolver = window_resolver
        if (
            isinstance(launch_settle_seconds, bool)
            or not isinstance(launch_settle_seconds, (int, float))
            or not math.isfinite(launch_settle_seconds)
            or launch_settle_seconds < 0
        ):
            raise ValueError(f"launch_settle_seconds must be a finite non-negative number, got {launch_settle_seconds!r}")
        self.launch_settle_seconds = float(launch_settle_seconds)

    def _check_process_running_once(self, process_name: str) -> Optional[bool]:
        """Execute tasklist once to check if process_name is running"""
        if not process_name:
            return None
        
        proc_clean = process_name.lower().strip()
        if not proc_clean.endswith('.exe') and not 'shell:' in proc_clean:
            proc_clean += '.exe'
        try:
            result = subprocess.run(
                [windows_program('tasklist.exe'), '/FI', f'IMAGENAME eq {proc_clean}'],
                capture_output=True,
                text=True,
                timeout=TASKLIST_TIMEOUT_S,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            if result.returncode == 0:
                return proc_clean.lower() in result.stdout.lower()
        except Exception:
            pass
        running = running_processes()
        return None if running is None else any(image == proc_clean for _pid, image in running)

    def is_process_running(
        self,
        process_name: Optional[str],
        timeout_seconds: Optional[float] = None,
        poll_interval: Optional[float] = None,
        expect_running: bool = True
    ) -> Optional[bool]:
        """
        Check if a process is running using bounded settlement polling.

        Args:
            process_name: Process name (e.g. "chrome.exe")
            timeout_seconds: Maximum time to poll in seconds (defaults to self.timeout_seconds)
            poll_interval: Polling sleep interval in seconds (defaults to self.poll_interval)
            expect_running: Target state. If True, exits immediately when process is found.
                            If False, exits immediately when process is not found.
        """
        if not process_name:
            return None

        timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        interval = self.poll_interval if poll_interval is None else poll_interval

        # Check once immediately
        running = self._check_process_running_once(process_name)
        if running is None:
            return None  # Telemetry query failed

        if expect_running and running is True:
            return True
        if not expect_running and running is False:
            return False

        if timeout <= 0:
            return running

        # Bounded polling loop
        start_time = time.time()
        while (time.time() - start_time) < timeout:
            time.sleep(interval)
            running = self._check_process_running_once(process_name)
            if running is None:
                return None
            if expect_running and running is True:
                return True
            if not expect_running and running is False:
                return False

        return running

    def file_exists(self, path: Optional[str]) -> Optional[bool]:
        """
        Check if a file or directory exists on disk.
        Returns True if exists, False if not, None if check fails.
        """
        if not path:
            return None
        try:
            return os.path.exists(path)
        except Exception:
            return None

    def _get_running_processes(self) -> Optional[List[Tuple[int, str]]]:
        """Query running processes as [(pid, image_name_lower), ...] with tasklist, or else from Windows directly."""
        try:
            res = subprocess.run(
                [windows_program("tasklist.exe"), "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=TASKLIST_TIMEOUT_S,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if res.returncode != 0:
                return running_processes()
            processes: List[Tuple[int, str]] = []
            reader = csv.reader(io.StringIO(res.stdout or ""))
            for row in reader:
                if len(row) >= 2:
                    img = row[0].strip().lower()
                    try:
                        pid = int(row[1].strip())
                    except ValueError:
                        continue
                    if img:
                        processes.append((pid, img))
            return processes
        except Exception:
            return running_processes()

    def _capture_window_snapshot(self) -> Optional[List[Dict[str, Any]]]:
        """Capture a lightweight read-only snapshot of current desktop windows if resolver is configured."""
        if self.window_resolver is None:
            return None
        try:
            windows = self.window_resolver.enumerate_windows()
            return [
                {
                    "hwnd": w.hwnd,
                    "pid": w.pid,
                    "title": w.title,
                    "class_name": w.class_name,
                    "is_visible": w.is_visible,
                    "is_responsive": w.is_responsive,
                }
                for w in windows
            ]
        except Exception:
            return None

    def capture_pre_execution_snapshot(self, expected_state: Optional[ExpectedState]) -> Optional[Dict[str, Any]]:
        """Capture pre-execution baseline telemetry for launch-delta and window-delta checks."""
        if expected_state is None:
            return None
        snapshot: Dict[str, Any] = {
            "processes": self._get_running_processes(),
            "windows": self._capture_window_snapshot(),
            "file_exists_before": self.file_exists(expected_state.file_path) if expected_state.file_path else None,
            "captured_at": time.time(),
        }
        return snapshot

    def _find_matching_windows(
        self,
        keywords: Tuple[str, ...],
        after_windows: Optional[List[Dict[str, Any]]],
        before_windows: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Match visible windows against non-fabricated title keywords without inspecting page/document DOM."""
        if after_windows is None:
            return {"window_telemetry_available": False, "matched": False, "new_match": False, "matches": []}

        clean_keywords = [kw.strip().lower() for kw in (keywords or ()) if isinstance(kw, str) and len(kw.strip()) >= 2]
        if not clean_keywords:
            return {"window_telemetry_available": True, "matched": False, "new_match": False, "matches": []}

        before_titles_by_hwnd = {w["hwnd"]: (w.get("title") or "").lower() for w in (before_windows or [])}
        matches: List[Dict[str, Any]] = []
        new_match = False

        for w in after_windows:
            if not w.get("is_visible", True):
                continue
            title = w.get("title") or ""
            title_lower = title.lower()
            if any(kw in title_lower for kw in clean_keywords):
                matches.append(w)
                prev_title = before_titles_by_hwnd.get(w.get("hwnd"))
                if prev_title is None or not any(kw in prev_title for kw in clean_keywords):
                    new_match = True

        # Require either new window/title change when baseline windows were recorded,
        # or visible window match when baseline had no windows snapshot
        if before_windows is not None and matches and not new_match:
            # Target window already had the same title prior to execution; do not claim fresh launch
            return {
                "window_telemetry_available": True,
                "matched": True,
                "new_match": False,
                "matches": matches,
            }

        return {
            "window_telemetry_available": True,
            "matched": bool(matches),
            "new_match": bool(matches),
            "matches": matches,
        }

    def _query_uwp_package_processes(
        self,
        package_family: Optional[str],
        uwp_app_id: Optional[str] = None,
    ) -> Optional[List[Dict[str, Any]]]:
        """
        Query running processes linked to a UWP PackageFamilyName under WindowsApps.
        Returns list of {'pid': int, 'process_name': str, 'is_shared_host': bool}, or None if unavailable.
        """
        pkg_prefix = (package_family or "").split("_", 1)[0].strip()
        if not pkg_prefix:
            return None

        ps_script = (
            "$ErrorActionPreference='SilentlyContinue'; "
            f"$pfx='{pkg_prefix}'.ToLowerInvariant(); "
            "Get-Process | Where-Object { $_.Path -and $_.Path.ToLowerInvariant().Contains('\\windowsapps\\' + $pfx) } | "
            "ForEach-Object { ($_.Id.ToString()) + '|' + ($_.ProcessName + '.exe') }"
        )
        try:
            res = subprocess.run(
                [windows_program("powershell.exe"), "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if res.returncode != 0:
                return None
            found: List[Dict[str, Any]] = []
            for line in (res.stdout or "").splitlines():
                if "|" not in line:
                    continue
                pid_str, proc_name = line.split("|", 1)
                proc_clean = proc_name.strip()
                try:
                    pid_val = int(pid_str.strip())
                except ValueError:
                    pid_val = 0
                if proc_clean:
                    found.append({
                        "pid": pid_val,
                        "process_name": proc_clean,
                        "is_shared_host": proc_clean.lower() in self.SHARED_UWP_HOST_PROCESSES,
                    })
            return found
        except Exception:
            return None

    def _observe_uwp_outcome(
        self,
        expected_state: ExpectedState,
        proc_running: Optional[bool],
        baseline: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Gather package/process/window telemetry for UWP apps without substituting display-name matching."""
        after_windows = self._capture_window_snapshot()
        before_windows = baseline.get("windows") if isinstance(baseline, dict) else None
        win_match = self._find_matching_windows(
            getattr(expected_state, "expected_title_keywords", ()),
            after_windows,
            before_windows=before_windows,
        )

        running_procs = self._get_running_processes()
        shared_host_pids = {
            pid for pid, img in (running_procs or []) if img in self.SHARED_UWP_HOST_PROCESSES
        }
        shared_host_running = bool(shared_host_pids)

        # Resolve dedicated non-shared package processes first when package_family is available
        pkg_procs: Optional[List[Dict[str, Any]]] = None
        if not (expected_state.process_name and expected_state.process_name.lower() not in self.SHARED_UWP_HOST_PROCESSES):
            pkg_procs = self._query_uwp_package_processes(
                getattr(expected_state, "uwp_package_family", None),
                getattr(expected_state, "uwp_app_id", None),
            )

        non_shared = [p for p in (pkg_procs or []) if not p.get("is_shared_host")]
        non_shared_pids = {p.get("pid") for p in non_shared if p.get("pid")}

        # Dedicated package-attributed window (window PID belongs to non-shared package process)
        package_win = None
        shared_host_win = None
        if win_match.get("matched") and win_match.get("new_match", True):
            for w in win_match.get("matches", []):
                wpid = w.get("pid")
                if wpid in non_shared_pids:
                    package_win = w
                    break
                if (
                    wpid in shared_host_pids
                    and (w.get("class_name") or "").lower() == "applicationframewindow"
                    and shared_host_win is None
                ):
                    shared_host_win = w

        # 1. Authoritative dedicated process_name (e.g., SystemSettings.exe, CalculatorApp.exe)
        if expected_state.process_name and expected_state.process_name.lower() not in self.SHARED_UWP_HOST_PROCESSES:
            return {
                "uwp_app_id": getattr(expected_state, "uwp_app_id", None),
                "uwp_package_family": getattr(expected_state, "uwp_package_family", None),
                "window_matched": False,
                "shared_host_window_matched": False,
                "matched_window": None,
                "package_process_running": proc_running,
                "package_processes": [expected_state.process_name] if proc_running else [],
                "shared_host_only": False,
                "evidence_source": "process_name",
            }

        # 2. Dedicated non-shared WindowsApps process genuinely associated with package_family
        if non_shared:
            return {
                "uwp_app_id": getattr(expected_state, "uwp_app_id", None),
                "uwp_package_family": getattr(expected_state, "uwp_package_family", None),
                "window_matched": bool(package_win),
                "shared_host_window_matched": False,
                "matched_window": package_win,
                "package_process_running": True,
                "package_processes": [p["process_name"] for p in non_shared],
                "shared_host_only": False,
                "evidence_source": "package_window_and_process" if package_win else "package_process",
            }

        # 3. Shared ApplicationFrameHost.exe window matching display title without package PID -> PARTIAL only
        if shared_host_win is not None:
            return {
                "uwp_app_id": getattr(expected_state, "uwp_app_id", None),
                "uwp_package_family": getattr(expected_state, "uwp_package_family", None),
                "window_matched": False,
                "shared_host_window_matched": True,
                "matched_window": shared_host_win,
                "package_process_running": None,
                "package_processes": [],
                "shared_host_only": True,
                "evidence_source": "shared_host_window_title_only",
            }

        only_shared = (
            shared_host_running or any(p.get("is_shared_host") for p in (pkg_procs or []))
        ) and not non_shared

        return {
            "uwp_app_id": getattr(expected_state, "uwp_app_id", None),
            "uwp_package_family": getattr(expected_state, "uwp_package_family", None),
            "window_matched": False,
            "shared_host_window_matched": False,
            "matched_window": None,
            "package_process_running": None,
            "package_processes": [],
            "shared_host_only": bool(only_shared),
            "evidence_source": "shared_host_only" if only_shared else "unavailable",
        }

    def _observe_app_launch_outcome(
        self,
        expected_state: ExpectedState,
        baseline: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Launch delta for native app launches (M6.4.1, hardened in M6.4.3).

        SUCCESS evidence = at least one PID whose image name equals the expected process name
        (case-insensitive), absent from the pre-execution baseline, and present at a liveness
        re-check after a short settle delay (``launch_settle_seconds``). The re-check runs whenever
        telemetry is available, so a process that first appears during the settle window counts.

        Fail closed: a missing OR empty process list (before, after, or at the liveness re-check)
        counts as unavailable telemetry. A real Windows process list always contains System/Idle,
        so an empty list means tasklist output could not be parsed, not "nothing was running".

        Limits: the liveness re-check filters short-lived launcher stubs (e.g. System32 notepad.exe
        handing off to an already-running Store Notepad) and apps that crash within the settle
        window; a process that dies later is not detected. A concurrent launch of the same app by
        something else, or PID reuse between snapshots, can still look like a fresh launch.
        """
        proc_lower = (expected_state.process_name or "").strip().lower()
        before_procs = baseline.get("processes") if isinstance(baseline, dict) else None
        after_procs = self._get_running_processes()

        def _usable(procs: Any) -> bool:
            return isinstance(procs, list) and len(procs) > 0

        before_pids = {pid for pid, img in (before_procs or []) if img == proc_lower}
        after_pids = {pid for pid, img in (after_procs or []) if img == proc_lower}
        candidate_pids = after_pids - before_pids
        available = bool(proc_lower) and _usable(before_procs) and _usable(after_procs)

        alive_pids: List[int] = []
        if available:
            # Liveness re-check (M6.4.3), widened in M6.5 (audit C1): any matching PID that is
            # absent from the baseline and alive at the re-check counts, including one that first
            # appears only in the re-check (launcher stub replaced by the real Store process).
            if self.launch_settle_seconds > 0:
                time.sleep(self.launch_settle_seconds)
            confirm_procs = self._get_running_processes()
            if not _usable(confirm_procs):
                available = False
            else:
                confirm_pids = {pid for pid, img in confirm_procs if img == proc_lower}
                alive_pids = sorted(confirm_pids - before_pids)

        new_pids = alive_pids if available else []
        # An app that was open already often takes over from the program that ARC started, so there is no new process (M46).
        open_window = available and not new_pids and any(
            window["pid"] in before_pids & after_pids and window["is_visible"] and (window["title"] or "").strip()
            for window in self._capture_window_snapshot() or [])
        return {
            "was_open_window": open_window,
            "process_telemetry_available": available,
            "already_running": bool(before_pids),
            "candidate_pids": sorted(candidate_pids) if available else [],
            "new_pids": new_pids,
            "new_pid": bool(new_pids),
        }

    def _observe_file_outcome(
        self,
        expected_state: ExpectedState,
        baseline: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Gather pre/post viewer process and window evidence for FileOpen without claiming document rendering."""
        after_windows = self._capture_window_snapshot()
        before_windows = baseline.get("windows") if isinstance(baseline, dict) else None
        win_match = self._find_matching_windows(
            getattr(expected_state, "expected_title_keywords", ()),
            after_windows,
            before_windows=before_windows,
        )

        before_procs = baseline.get("processes") if isinstance(baseline, dict) else None
        after_procs = self._get_running_processes()

        new_viewer_pids: List[Tuple[int, str]] = []
        already_running_viewers: List[str] = []
        if before_procs is not None and after_procs is not None:
            before_set = set(before_procs)
            after_set = set(after_procs)
            new_viewer_pids = sorted(
                (pid, img)
                for pid, img in (after_set - before_set)
                if img not in self._IGNORED_BACKGROUND_PROCESSES
            )
            already_running_viewers = sorted({
                img for _, img in before_procs if img in self._GENERIC_FILE_VIEWER_PROCESSES
            })

        matched_win = win_match["matches"][0] if win_match.get("matched") and win_match.get("new_match", True) else None
        return {
            "file_exists_before": baseline.get("file_exists_before") if isinstance(baseline, dict) else None,
            "window_matched": bool(matched_win),
            "matched_window": matched_win,
            "new_viewer_process": bool(new_viewer_pids),
            "new_viewer_processes": [img for _, img in new_viewer_pids],
            "already_running_generic_viewers": already_running_viewers,
            "process_telemetry_available": (before_procs is not None and after_procs is not None),
        }

    def _observe_web_outcome(
        self,
        expected_state: ExpectedState,
        proc_running: Optional[bool],
        baseline: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Distinguish already-running browser, fresh launch, host-title match, and exact URL acceptance."""
        proc_lower = (expected_state.process_name or "").lower().strip()
        after_windows = self._capture_window_snapshot()
        before_windows = baseline.get("windows") if isinstance(baseline, dict) else None
        win_match = self._find_matching_windows(
            getattr(expected_state, "expected_title_keywords", ()),
            after_windows,
            before_windows=before_windows,
        )

        before_procs = baseline.get("processes") if isinstance(baseline, dict) else None
        after_procs = self._get_running_processes()

        process_telemetry_available = (before_procs is not None and after_procs is not None)
        browser_already_running = False
        new_browser_pid = False
        browser_after_pids = set()
        if proc_lower and after_procs is not None:
            browser_after_pids = {pid for pid, img in after_procs if img == proc_lower}
        if proc_lower and before_procs is not None:
            before_browser_pids = {pid for pid, img in before_procs if img == proc_lower}
            browser_already_running = bool(before_browser_pids)
            if after_procs is not None:
                new_browser_pid = bool(browser_after_pids - before_browser_pids)

        # Restrict window title corroboration to windows owned by the target browser PIDs when known
        matched_win = None
        if win_match.get("matched") and win_match.get("new_match", True):
            for cand in win_match.get("matches", []):
                if not browser_after_pids or cand.get("pid") in browser_after_pids:
                    matched_win = cand
                    break

        window_detail = None
        if matched_win:
            window_detail = (
                f"Browser window HWND {matched_win.get('hwnd')} title '{matched_win.get('title')}' "
                f"matched host keywords for '{expected_state.url_domain}'"
            )

        # An open browser takes the address over from the process ARC started, which then ends. It can end before the
        # process list is read, so that no new process is seen. Its exit code 0 says that the address was handed over.
        handed_over = False
        process = getattr(expected_state, "launched_process", None)
        if browser_already_running and not new_browser_pid and not matched_win and isinstance(process, _Process):
            try:
                handed_over = process.wait(timeout=self.timeout_seconds) == 0
            except subprocess.TimeoutExpired:
                pass

        # Standard Win32 title/process telemetry cannot independently verify exact URL acceptance
        # (no CDP/DOM/UIA inspection); only reliable target-specific telemetry sets exact_url_confirmed=True.
        return {
            "url_domain": expected_state.url_domain,
            "browser_process": expected_state.process_name,
            "browser_process_running": proc_running,
            "process_telemetry_available": process_telemetry_available,
            "browser_already_running": browser_already_running,
            "new_browser_pid": new_browser_pid,
            "handed_over": handed_over,
            "window_matched": bool(matched_win),
            "matched_window": matched_win,
            "window_match_detail": window_detail,
            "exact_url_confirmed": False,
            "confirmed_url": None,
        }

    def observe_window_state(self, expected_window: Optional[ExpectedWindowState]) -> Dict[str, Any]:
        """
        Gather raw, read-only desktop window observation telemetry.

        Args:
            expected_window: ExpectedWindowState specifying target criteria.

        Returns:
            Structured observation dictionary.
        """
        if not expected_window:
            return {
                "telemetry_available": False,
                "error": "NO_CRITERIA",
                "details": "No ExpectedWindowState criteria provided.",
                "exists": False,
                "hwnd": None,
                "pid": None,
                "title": None,
                "is_visible": None,
                "is_responsive": None,
                "is_foreground": False,
                "display_state": None,
                "foreground_hwnd": None,
                "candidate_hwnds": [],
            }

        if self.window_resolver is None:
            return {
                "telemetry_available": False,
                "error": "RESOLVER_UNAVAILABLE",
                "details": "No window_resolver configured on Observer.",
                "exists": False,
                "hwnd": None,
                "pid": None,
                "title": None,
                "is_visible": None,
                "is_responsive": None,
                "is_foreground": False,
                "display_state": None,
                "foreground_hwnd": None,
                "candidate_hwnds": [],
            }

        try:
            return self._observe_window_state_inner(expected_window)
        except (WindowResolverError, OSError, RuntimeError) as exc:
            diag = f"{type(exc).__name__}: {exc}"
            return {
                "telemetry_available": False,
                "error": "RESOLVER_ERROR",
                "exception_class": type(exc).__name__,
                "details": f"Window observation failed due to resolver error ({diag}).",
                "exists": False,
                "hwnd": getattr(expected_window, "target_hwnd", None),
                "pid": None,
                "title": None,
                "is_visible": None,
                "is_responsive": None,
                "is_foreground": False,
                "display_state": None,
                "foreground_hwnd": None,
                "candidate_hwnds": [],
            }

    def _observe_window_state_inner(self, expected_window: ExpectedWindowState) -> Dict[str, Any]:
        target_hwnd = getattr(expected_window, "target_hwnd", None)
        title_query = expected_window.expected_title_contains
        app_query = expected_window.target_app

        target_window: Optional[WindowInfo] = None
        candidate_hwnds: List[int] = []

        # 1. Exact HWND lookup validation
        if target_hwnd is not None:
            if not isinstance(target_hwnd, int) or target_hwnd <= 0:
                fg_w = self.window_resolver.get_foreground_window()
                return {
                    "telemetry_available": True,
                    "error": "INVALID_TARGET",
                    "details": f"Invalid HWND target: {target_hwnd!r}",
                    "exists": False,
                    "hwnd": target_hwnd,
                    "pid": None,
                    "title": None,
                    "is_visible": None,
                    "is_responsive": None,
                    "is_foreground": False,
                    "display_state": None,
                    "foreground_hwnd": fg_w.hwnd if fg_w else None,
                    "candidate_hwnds": [],
                }
            target_window = self.window_resolver.get_window_by_hwnd(target_hwnd)

        # 2. Title substring lookup validation
        elif title_query:
            clean_title = title_query.strip()
            if not clean_title:
                fg_w = self.window_resolver.get_foreground_window()
                return {
                    "telemetry_available": True,
                    "error": "INVALID_TARGET",
                    "details": "Title query cannot be empty.",
                    "exists": False,
                    "hwnd": None,
                    "pid": None,
                    "title": None,
                    "is_visible": None,
                    "is_responsive": None,
                    "is_foreground": False,
                    "display_state": None,
                    "foreground_hwnd": fg_w.hwnd if fg_w else None,
                    "candidate_hwnds": [],
                }
            matches = self.window_resolver.find_windows_by_title(clean_title)
            if len(matches) > 1:
                candidate_hwnds = [m.hwnd for m in matches]
                fg_w = self.window_resolver.get_foreground_window()
                return {
                    "telemetry_available": True,
                    "error": "AMBIGUOUS_TARGET",
                    "details": f"Ambiguous target: {len(matches)} windows match '{clean_title}'. Candidates: {candidate_hwnds}",
                    "exists": True,
                    "hwnd": None,
                    "pid": None,
                    "title": None,
                    "is_visible": None,
                    "is_responsive": None,
                    "is_foreground": False,
                    "display_state": None,
                    "foreground_hwnd": fg_w.hwnd if fg_w else None,
                    "candidate_hwnds": candidate_hwnds,
                }
            elif len(matches) == 1:
                target_window = matches[0]

        # 3. Application query lookup validation
        elif app_query:
            clean_app = app_query.strip()
            matches = self.window_resolver.find_windows_by_title(clean_app)
            if len(matches) > 1:
                candidate_hwnds = [m.hwnd for m in matches]
                fg_w = self.window_resolver.get_foreground_window()
                return {
                    "telemetry_available": True,
                    "error": "AMBIGUOUS_TARGET",
                    "details": f"Ambiguous target for app '{clean_app}'. Candidates: {candidate_hwnds}",
                    "exists": True,
                    "hwnd": None,
                    "pid": None,
                    "title": None,
                    "is_visible": None,
                    "is_responsive": None,
                    "is_foreground": False,
                    "display_state": None,
                    "foreground_hwnd": fg_w.hwnd if fg_w else None,
                    "candidate_hwnds": candidate_hwnds,
                }
            elif len(matches) == 1:
                target_window = matches[0]

        timeout_s = getattr(expected_window, "timeout_seconds", 3.0)
        if timeout_s is None or timeout_s < 0:
            timeout_s = 0.0

        # Handle window closure verification path (Milestone M5D.10)
        if getattr(expected_window, "expect_closed", False):
            if target_window is None:
                fg_w = self.window_resolver.get_foreground_window()
                return {
                    "telemetry_available": True,
                    "error": None,
                    "details": f"Target window HWND {target_hwnd} is not present (confirmed closed).",
                    "exists": False,
                    "is_closed": True,
                    "hwnd": target_hwnd,
                    "pid": None,
                    "title": None,
                    "is_visible": False,
                    "is_responsive": None,
                    "is_foreground": False,
                    "display_state": None,
                    "foreground_hwnd": fg_w.hwnd if fg_w else None,
                    "candidate_hwnds": [],
                    "expect_closed": True,
                    "timeout_seconds": timeout_s,
                    "elapsed_seconds": 0.0,
                }
            else:
                # Target window was still present at start; bounded poll for closure
                target_hwnd_resolved = target_window.hwnd
                start_time = time.monotonic()
                deadline = start_time + timeout_s
                poll_interval = 0.025
                closed = False

                while True:
                    refreshed = self.window_resolver.get_window_by_hwnd(target_hwnd_resolved)
                    # Windows may keep an empty, hidden frame after a Store app's window has closed. A hidden frame
                    # that still shows the app can be on another virtual desktop, so it is not closed.
                    if refreshed is None or (is_store_frame(refreshed) and not refreshed.is_visible and (
                            self.window_resolver.get_process_name(refreshed) or "").lower() == STORE_FRAME_HOST):
                        closed = True
                        break
                    target_window = refreshed
                    if time.monotonic() >= deadline or timeout_s <= 0:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(poll_interval, remaining))

                elapsed = time.monotonic() - start_time
                fg_w = self.window_resolver.get_foreground_window()
                fg_hwnd = fg_w.hwnd if fg_w else None

                if closed:
                    return {
                        "telemetry_available": True,
                        "error": None,
                        "details": f"Target window HWND {target_hwnd_resolved} closed after {elapsed:.4f}s.",
                        "exists": False,
                        "is_closed": True,
                        "hwnd": target_hwnd_resolved,
                        "pid": None,
                        "title": None,
                        "is_visible": False,
                        "is_responsive": None,
                        "is_foreground": False,
                        "display_state": None,
                        "foreground_hwnd": fg_hwnd,
                        "candidate_hwnds": [],
                        "expect_closed": True,
                        "timeout_seconds": timeout_s,
                        "elapsed_seconds": round(elapsed, 4),
                    }
                else:
                    is_responsive = self.window_resolver.is_window_responsive(target_window.hwnd)
                    return {
                        "telemetry_available": True,
                        "error": "WINDOW_STILL_PRESENT",
                        "details": f"Target window HWND {target_window.hwnd} remained open after close request.",
                        "exists": True,
                        "is_closed": False,
                        "hwnd": target_window.hwnd,
                        "pid": target_window.pid,
                        "title": target_window.title,
                        "is_visible": target_window.is_visible,
                        "is_responsive": is_responsive,
                        "is_foreground": (fg_hwnd is not None and fg_hwnd == target_window.hwnd),
                        "display_state": (
                            target_window.display_state.value
                            if isinstance(target_window.display_state, WindowDisplayState)
                            else str(target_window.display_state)
                        ),
                        "foreground_hwnd": fg_hwnd,
                        "candidate_hwnds": [target_window.hwnd],
                        "expect_closed": True,
                        "timeout_seconds": timeout_s,
                        "elapsed_seconds": round(elapsed, 4),
                    }

        # Evaluate observed window for open window states (Focus, Minimize, Maximize, Restore)
        if target_window is None:
            fg_w = self.window_resolver.get_foreground_window()
            return {
                "telemetry_available": True,
                "error": "WINDOW_NOT_FOUND",
                "details": "Target window was not found in resolver.",
                "exists": False,
                "hwnd": target_hwnd,
                "pid": None,
                "title": None,
                "is_visible": None,
                "is_responsive": None,
                "is_foreground": False,
                "display_state": None,
                "foreground_hwnd": fg_w.hwnd if fg_w else None,
                "candidate_hwnds": [],
            }

        target_hwnd_resolved = target_window.hwnd
        timeout_s = getattr(expected_window, "timeout_seconds", 3.0)
        if timeout_s is None or timeout_s < 0:
            timeout_s = 0.0

        needs_fg = expected_window.require_foreground
        needs_ds = expected_window.expected_display_state is not None
        needs_pos = (getattr(expected_window, "expected_x", None) is not None or getattr(expected_window, "expected_y", None) is not None)
        needs_dim = (getattr(expected_window, "expected_width", None) is not None or getattr(expected_window, "expected_height", None) is not None)
        should_poll = (needs_fg or needs_ds or needs_pos or needs_dim)

        # Bounded polling for foreground, display state, coordinate, or dimension convergence (Milestones M5D.6-LR, M5D.7, M5D.12, M5D.13)
        fg_hwnd: Optional[int] = None
        elapsed = 0.0
        start_time = time.monotonic()

        if should_poll:
            poll_interval = 0.025  # 25 ms bounded polling interval
            deadline = start_time + timeout_s

            while True:
                # Refresh target_window snapshot to observe state transition
                refreshed = self.window_resolver.get_window_by_hwnd(target_hwnd_resolved)
                if refreshed is not None:
                    target_window = refreshed

                fg_w = self.window_resolver.get_foreground_window()
                fg_hwnd = fg_w.hwnd if fg_w else None
                elapsed = time.monotonic() - start_time

                fg_ok = (not needs_fg) or (fg_hwnd is not None and fg_hwnd == target_hwnd_resolved)
                ds_ok = (not needs_ds) or (
                    target_window.display_state == expected_window.expected_display_state
                    or (
                        expected_window.expected_display_state == WindowDisplayState.NORMAL
                        and target_window.display_state in (WindowDisplayState.NORMAL, WindowDisplayState.MAXIMIZED)
                    )
                )
                pos_ok = (not needs_pos) or (
                    (expected_window.expected_x is None or target_window.x == expected_window.expected_x)
                    and (expected_window.expected_y is None or target_window.y == expected_window.expected_y)
                )
                dim_ok = (not needs_dim) or (
                    (expected_window.expected_width is None or target_window.width == expected_window.expected_width)
                    and (expected_window.expected_height is None or target_window.height == expected_window.expected_height)
                )

                if fg_ok and ds_ok and pos_ok and dim_ok:
                    break

                if time.monotonic() >= deadline or timeout_s <= 0:
                    break

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(poll_interval, remaining))

            # Final refresh after loop exit
            refreshed = self.window_resolver.get_window_by_hwnd(target_hwnd_resolved)
            if refreshed is not None:
                target_window = refreshed
        else:
            fg_w = self.window_resolver.get_foreground_window()
            fg_hwnd = fg_w.hwnd if fg_w else None
            elapsed = time.monotonic() - start_time

        # Determine responsiveness and foreground status
        is_responsive = self.window_resolver.is_window_responsive(target_window.hwnd)
        is_fg = (fg_hwnd is not None and fg_hwnd == target_window.hwnd)

        return {
            "telemetry_available": True,
            "error": None,
            "details": f"Observed window HWND {target_window.hwnd} ('{target_window.title}').",
            "exists": True,
            "hwnd": target_window.hwnd,
            "pid": target_window.pid,
            "title": target_window.title,
            "is_visible": target_window.is_visible,
            "is_responsive": is_responsive,
            "is_foreground": is_fg,
            "display_state": (
                target_window.display_state.value
                if isinstance(target_window.display_state, WindowDisplayState)
                else str(target_window.display_state)
            ),
            "x": target_window.x,
            "y": target_window.y,
            "width": target_window.width,
            "height": target_window.height,
            "expected_x": getattr(expected_window, "expected_x", None),
            "expected_y": getattr(expected_window, "expected_y", None),
            "expected_width": getattr(expected_window, "expected_width", None),
            "expected_height": getattr(expected_window, "expected_height", None),
            "foreground_hwnd": fg_hwnd,
            "candidate_hwnds": [target_window.hwnd],
            "expected_foreground_hwnd": target_hwnd_resolved if expected_window.require_foreground else None,
            "expected_display_state": (
                expected_window.expected_display_state.value
                if expected_window.expected_display_state
                else None
            ),
            "timeout_seconds": timeout_s if should_poll else None,
            "elapsed_seconds": round(elapsed, 4) if should_poll else None,
        }

    def _observe_app_close(self, close: Optional[Dict[str, Any]], timeout_s: float = 5.0) -> Dict[str, Any]:
        """
        Which windows of an app are left after a close request: ``open`` on the screen, and ``hidden`` ones that were
        asked or are a Store app's frame. Hidden alone is not closed: the app may have gone to the tray, or the user
        may have switched desktop while the app asks about unsaved work. Other hidden windows are the app's helpers.
        ``running``: the program still runs without a window, or None if that is unknown. Not looked up for Store apps,
        which Windows keeps for a while, and for File Explorer, which is also the taskbar.
        """
        seen: Dict[str, Any] = {"telemetry_available": False, "open": [], "hidden": [], "running": False}
        if not close or self.window_resolver is None:
            return seen
        asked = close["windows"]
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                windows = self.window_resolver.enumerate_windows()
                names = {w.hwnd: self.window_resolver.get_process_name(w) or "" for w in windows}
            except Exception as exc:
                return dict(seen, telemetry_available=False, error=f"{type(exc).__name__}: {exc}")
            if not windows:  # a desktop always has windows, so this is a failed read, not an empty desktop
                return dict(seen, telemetry_available=False, error="No window could be read.")
            # A window that was asked still counts while it is on the screen and its app cannot be identified.
            left = [w for w in windows if (
                shows_app(w, names[w.hwnd], close["process"]) and (w.is_visible or w.hwnd in asked or is_store_frame(w))
            ) or (w.hwnd in asked and w.is_visible and names[w.hwnd].lower() in ("", STORE_FRAME_HOST))]
            seen = {"telemetry_available": True, "open": [w.hwnd for w in left if w.is_visible],
                    "hidden": [w.hwnd for w in left if not w.is_visible], "running": False}
            if not left and not close.get("store") and close["process"].lower() != EXPLORER:
                processes = self._get_running_processes()
                seen["running"] = any(name == close["process"].lower() for _pid, name in processes) if processes else None
            if not left and seen["running"] is False or time.monotonic() >= deadline:
                return seen
            time.sleep(0.1)

    @staticmethod
    def _observe_file_change(change: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """M11: what is on disk at both ends of a file action, read without following links."""
        def look(path: Optional[str]) -> Any:
            if path is None or not os.path.lexists(path):
                return None
            return identity(path)

        seen: Dict[str, Any] = {"telemetry_available": False, "source": None, "destination": None,
                                "same_content": None}
        if not change:
            return seen
        try:
            seen["source"], seen["destination"] = look(change["source"]), look(change["destination"])
            if change["kind"] == "copy" and seen["source"] and seen["destination"]:
                seen["same_content"] = filecmp.cmp(change["source"], change["destination"], shallow=False)
            seen["telemetry_available"] = True
        except (OSError, FileAccessError) as exc:
            seen["error"] = str(exc)
        return seen

    def observe_state(self, expected_state: Optional[ExpectedState]) -> Dict[str, Any]:
        """
        Gather raw OS observation telemetry for an ExpectedState invariant.
        
        Returns:
            Dict containing telemetry details:
            {
                'telemetry_available': bool,
                'process_checked': str or None,
                'process_running': bool or None,
                'file_checked': str or None,
                'file_exists': bool or None,
                'url_domain': str or None,
                'timed_out': bool,
                'window': Dict[str, Any] or None,
                'timestamp': float
            }
        """
        if not expected_state:
            return {
                'telemetry_available': False,
                'process_checked': None,
                'process_running': None,
                'file_checked': None,
                'file_exists': None,
                'url_domain': None,
                'timed_out': False,
                'window': None,
                'timestamp': time.time()
            }

        proc_checked = expected_state.process_name
        expect_running = expected_state.expect_process_running
        proc_running = (
            self.is_process_running(proc_checked, expect_running=expect_running)
            if proc_checked
            else None
        )
        
        file_checked = expected_state.file_path
        file_exists = self.file_exists(file_checked) if file_checked else None
        
        # Telemetry is available if at least one requested invariant query succeeded
        telemetry_available = True
        if proc_checked and proc_running is None:
            telemetry_available = False
        if file_checked and file_exists is None:
            telemetry_available = False

        # Gather window telemetry if requested by expected_state
        window_telemetry = None
        if expected_state.window_state:
            window_telemetry = self.observe_window_state(expected_state.window_state)
            if not window_telemetry.get("telemetry_available", True):
                telemetry_available = False

        # Gather action-specific outcome telemetry for UWP, FileOpen, and WebOpen
        action_kind = getattr(expected_state, "action_kind", None)
        baseline = getattr(expected_state, "baseline_observation", None)
        uwp_outcome = None
        file_outcome = None
        web_outcome = None
        file_change_outcome = None

        if action_kind == "uwp_launch":
            uwp_outcome = self._observe_uwp_outcome(expected_state, proc_running, baseline)
        elif action_kind == "file_open" and file_exists is True:
            file_outcome = self._observe_file_outcome(expected_state, baseline)
        elif action_kind == "web_open" and proc_running is True:
            web_outcome = self._observe_web_outcome(expected_state, proc_running, baseline)

        elif action_kind == "file_change":
            file_change_outcome = self._observe_file_change(expected_state.file_change)
            telemetry_available = telemetry_available and file_change_outcome["telemetry_available"]

        app_close_outcome = None
        if action_kind == "app_close":
            app_close_outcome = self._observe_app_close(expected_state.app_close)
            telemetry_available = telemetry_available and app_close_outcome["telemetry_available"]

        app_launch_outcome = None
        if (
            action_kind == "app_launch" or getattr(expected_state, "requires_launch_delta_for_success", False) is True
        ) and action_kind not in ("uwp_launch", "file_open", "web_open") and proc_running is True:
            app_launch_outcome = self._observe_app_launch_outcome(expected_state, baseline)

        return {
            'telemetry_available': telemetry_available,
            'process_checked': proc_checked,
            'process_running': proc_running,
            'file_checked': file_checked,
            'file_exists': file_exists,
            'url_domain': expected_state.url_domain,
            'timed_out': (proc_checked is not None and expect_running is True and proc_running is False),
            'window': window_telemetry,
            'action_kind': action_kind,
            'uwp': uwp_outcome,
            'file_outcome': file_outcome,
            'web_outcome': web_outcome,
            'app_launch_outcome': app_launch_outcome,
            'file_change': file_change_outcome,
            'app_close': app_close_outcome,
            'timestamp': time.time()
        }
