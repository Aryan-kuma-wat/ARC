"""
ARC Desktop Window Resolver Layer — Milestone M5D.1
Interface specification, dependency-injection contract, and deterministic mock harness.

STRICT GATE 5D CONSTRAINTS:
- The resolver MUST NOT instantiate executors.
- The resolver MUST NOT launch processes.
- The resolver MUST NOT close applications.
- The resolver MUST NOT execute shell commands.
- The resolver MUST NOT inject keyboard or mouse input.
- The interface has ZERO execution authority.
- Real Windows API operations (ctypes/Win32) are strictly prohibited in M5D.1.
- All implementations must be explicitly injected via dependency injection.
"""

from __future__ import annotations
import os
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Set, Tuple

from models import (
    AmbiguousWindowError,
    WindowDisplayState,
    WindowInfo,
    WindowState,
    ExpectedWindowState,
)


class WindowResolverError(Exception):
    """Base exception for all window resolution and verification errors."""
    pass


class StaleWindowHandleError(WindowResolverError):
    """
    Raised when an HWND is no longer valid, has closed, or was recycled.
    Window handles are transient OS handles and cannot be assumed persistent.
    """
    pass


class WindowNotFoundError(WindowResolverError):
    """Raised when a requested window cannot be found by query or process."""
    pass


class WindowResponsivenessTimeoutError(WindowResolverError):
    """Raised when probing window message queue responsiveness exceeds timeout."""
    pass


def is_valid_hwnd(hwnd: Any) -> bool:
    """Return True strictly for positive non-boolean integer window handles."""
    return isinstance(hwnd, int) and not isinstance(hwnd, bool) and hwnd > 0


# A Store (UWP) app does not own its window. Windows draws it as an ApplicationFrameWindow owned by the shared
# ApplicationFrameHost.exe, which can hold windows of several apps; the app's own part is a CoreWindow inside it.
STORE_FRAME_CLASS = "ApplicationFrameWindow"
STORE_CORE_CLASS = "Windows.UI.Core.CoreWindow"
STORE_FRAME_HOST = "applicationframehost.exe"


def is_store_frame(window: Any) -> bool:
    """True for the desktop window of a Store app."""
    return getattr(window, "class_name", None) == STORE_FRAME_CLASS


def is_starting_store_app(window: Any) -> bool:
    """
    True for a visible Store app window whose app cannot be told yet: Windows draws the frame first and the app fills it
    a moment later. A frame can also stay like this, so whoever waits for it needs a time limit.
    """
    name = getattr(window, "process_name", None)
    return (is_store_frame(window) and getattr(window, "is_visible", False) is True
            and (not isinstance(name, str) or os.path.basename(name.strip()).lower() in ("", STORE_FRAME_HOST)))


# Windows draws the menus and tooltips of modern apps as windows of their own, all with this title, and a tooltip can stay
# "visible" long after it is gone (Calculator, seen on a home computer and on the test runner).
_POPUP_CLASSES = frozenset({"Xaml_WindowedPopupClass", "Microsoft.UI.Content.PopupWindowSiteBridge"})
_POPUP_TITLE = "PopupHost"


def is_app_popup(window: Any) -> bool:
    """True for a menu or tooltip that Windows draws for an app. It is never the app's window: another window owns it."""
    return getattr(window, "class_name", None) in _POPUP_CLASSES and getattr(window, "title", None) == _POPUP_TITLE


EXPLORER = "explorer.exe"
_EXPLORER_FOLDER_CLASSES = frozenset({"CabinetWClass", "ExploreWClass"})


def shows_app(window: Any, window_process: Optional[str], process: str) -> bool:
    """
    True if ``window`` is one of the windows of the app whose program is ``process``. ``window_process`` is what
    get_process_name says about the window; for a Store app's frame that is the app inside it.
    """
    if not window_process or window_process.lower() != process.lower() or is_app_popup(window):
        return False
    if process.lower() == EXPLORER:  # the taskbar and the desktop belong to the same process
        return window.class_name in _EXPLORER_FOLDER_CLASSES
    return window.class_name != STORE_CORE_CLASS  # the inner part of a Store app, which its frame stands for


def require_window_resolver(
    resolver: Optional[IWindowResolver], component_name: str = "Component"
) -> IWindowResolver:
    """
    Enforce explicit dependency injection of a valid IWindowResolver.

    SECURITY & INTEGRITY INVARIANTS:
    - Global resolver singletons are strictly prohibited.
    - Hidden resolver construction inside action classes is strictly prohibited.
    - Default construction of real Windows API resolvers inside actions is strictly prohibited.
    - Fallback to real desktop manipulation when mocks are missing is strictly prohibited.
    - If a resolver is not supplied, this function fails closed.

    Args:
        resolver: The candidate window resolver instance.
        component_name: Human-readable name of the dependent component for diagnostics.

    Returns:
        The validated IWindowResolver instance.

    Raises:
        ValueError: If resolver is None (fail-closed missing dependency).
        TypeError: If resolver does not implement IWindowResolver.
    """
    if resolver is None:
        raise ValueError(
            f"{component_name} requires an explicitly injected IWindowResolver instance. "
            f"Implicit real-desktop fallbacks and unconfigured resolvers are strictly prohibited."
        )
    if not isinstance(resolver, IWindowResolver):
        raise TypeError(
            f"{component_name} resolver must implement IWindowResolver, "
            f"got {type(resolver).__name__}."
        )
    return resolver


def resolve_unique_window(windows: List[WindowInfo], query_description: str) -> WindowInfo:
    """
    Resolve exactly one window from a candidate match list.

    Enforces fail-closed ambiguity safety:
    - 0 matches -> raises WindowNotFoundError
    - 1 match -> returns the unique WindowInfo
    - >1 matches -> raises AmbiguousWindowError (never silently picks the first match)

    Args:
        windows: List of candidate WindowInfo instances.
        query_description: Diagnostic string describing the search query.

    Returns:
        The single, unambiguous WindowInfo match.

    Raises:
        WindowNotFoundError: If windows list is empty.
        AmbiguousWindowError: If more than one window matched.
    """
    if not windows:
        raise WindowNotFoundError(f"No window found matching {query_description}.")
    if len(windows) == 1:
        return windows[0]
    hwnds = [w.hwnd for w in windows]
    raise AmbiguousWindowError(
        f"Ambiguous window resolution: {len(windows)} windows match {query_description}. "
        f"Matching candidate HWNDs: {hwnds}. Silent first-match selection is prohibited."
    )


class IWindowResolver(ABC):
    """
    Abstract interface for desktop window inspection and focus activation.

    IMPORTANT SAFETY & TRANSIENCE INVARIANTS:
    - HWND values are transient OS handles and may become invalid at any moment if the window closes.
    - HWND values may be reused by the OS for new, completely unrelated windows after closure.
    - PID values may also be recycled by the operating system after process termination.
    - WindowInfo represents observational state only, not an active or persistent handle.
    - Window identity must be explicitly revalidated before any future state transition.
    - Ambiguous window matching must never silently select the first match.
    - The resolver MUST NOT instantiate executors, launch processes, close applications,
      execute shell commands, or inject arbitrary keyboard or mouse input.
    """

    @abstractmethod
    def enumerate_windows(self) -> List[WindowInfo]:
        """
        Enumerate all current top-level desktop windows.

        Returns:
            List of WindowInfo snapshots representing all open top-level windows.
        """
        pass

    @abstractmethod
    def find_windows_for_process(self, pid: int) -> List[WindowInfo]:
        """
        Return all top-level windows belonging to the given process ID.

        Args:
            pid: Non-negative integer process ID.

        Returns:
            List of WindowInfo snapshots for the target process.
        """
        pass

    @abstractmethod
    def find_windows_by_title(self, title_query: str, case_sensitive: bool = False) -> List[WindowInfo]:
        """
        Search for top-level windows whose title contains the given substring.

        Args:
            title_query: Substring to search for.
            case_sensitive: Whether match should be case sensitive.

        Returns:
            List of matching WindowInfo snapshots.
        """
        pass

    def get_window_by_hwnd(self, hwnd: int) -> Optional[WindowInfo]:
        """
        Retrieve an observational snapshot of a specific window by HWND.
        Observation is strictly read-only and non-mutating.

        Args:
            hwnd: Positive integer window handle.

        Returns:
            WindowInfo snapshot if window exists and is valid, None otherwise.
        """
        if not is_valid_hwnd(hwnd):
            return None
        for w in self.enumerate_windows():
            if w.hwnd == hwnd:
                return w
        return None

    @abstractmethod
    def get_foreground_window(self) -> Optional[WindowInfo]:
        """
        Return an observational snapshot of the current active foreground window.

        Returns:
            WindowInfo snapshot of the foreground window, or None if no window has focus.
        """
        pass

    @abstractmethod
    def set_foreground_window(self, hwnd: int) -> bool:
        """
        Request foreground activation for the specified window handle.

        Args:
            hwnd: Positive integer window handle.

        Returns:
            True if activation succeeded, False if window could not be activated or is invalid.
        """
        pass

    @abstractmethod
    def is_window_responsive(self, hwnd: int, timeout_ms: int = 500) -> bool:
        """
        Check if the window's message queue is responsive (not hung / deadlocked).

        Args:
            hwnd: Positive integer window handle.
            timeout_ms: Maximum milliseconds to wait for responsiveness probe.

        Returns:
            True if responsive, False if hung or handle is invalid.
        """
        pass

    @abstractmethod
    def set_window_display_state(self, hwnd: int, display_state: WindowDisplayState) -> bool:
        """
        Request a display state transition (e.g. MINIMIZED, MAXIMIZED, NORMAL) for the window.

        Args:
            hwnd: Positive integer window handle.
            display_state: Target WindowDisplayState enum value.

        Returns:
            True if state transition succeeded, False if handle is invalid or transition failed.
        """
        pass

    def minimize_window(self, hwnd: int) -> bool:
        """Minimize the specified window."""
        return self.set_window_display_state(hwnd, WindowDisplayState.MINIMIZED)

    def maximize_window(self, hwnd: int) -> bool:
        """Maximize the specified window."""
        return self.set_window_display_state(hwnd, WindowDisplayState.MAXIMIZED)

    def restore_window(self, hwnd: int) -> bool:
        """Restore the specified window to its normal display state."""
        return self.set_window_display_state(hwnd, WindowDisplayState.NORMAL)

    def close_window(self, hwnd: int) -> bool:
        """
        Request closure of the specified window handle.

        Args:
            hwnd: Positive integer window handle.

        Returns:
            True if close request was accepted/dispatched, False if handle is invalid or request refused.
        """
        return False

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        """
        Request movement of the specified window handle to destination coordinates (x, y).

        Args:
            hwnd: Positive integer window handle.
            x: Destination screen X coordinate (integer).
            y: Destination screen Y coordinate (integer).

        Returns:
            True if move request was accepted/dispatched, False if handle is invalid or request refused.
        """
        return False

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        """
        Request resizing of the specified window handle to dimensions (width, height).

        Args:
            hwnd: Positive integer window handle.
            width: Destination screen width in pixels (positive integer).
            height: Destination screen height in pixels (positive integer).

        Returns:
            True if resize request was accepted/dispatched, False if handle is invalid or request refused.
        """
        return False

    def get_process_name(self, window: Optional[WindowInfo]) -> Optional[str]:
        """
        Return trustworthy executable basename for `window` if supplied by the resolver.
        Never fabricates a process name from window titles or class names.
        """
        raw = getattr(window, "process_name", None) if window is not None else None
        if isinstance(raw, str):
            clean = raw.strip()
            if clean:
                return os.path.basename(clean)
        return None


    def get_store_app_id(self, window: Optional[WindowInfo]) -> Optional[str]:
        """The application id of the Store app shown in ``window``, or None if it is something else or unknown."""
        return None

    def is_own_window(self, window: Optional[WindowInfo]) -> bool:
        """True only if ``window`` is certain to be the one in which the user types to ARC."""
        return False

    def get_work_area(self, hwnd: Optional[int] = None) -> Optional[Tuple[int, int, int, int]]:
        """
        (left, top, width, height) without the taskbar of the screen that shows most of window ``hwnd``, or of the main
        screen if none is given. None if unknown. Read-only.
        """
        return None


class MockWindowResolver(IWindowResolver):
    """
    Deterministic in-memory mock window resolver for testing and offline execution.

    CONSTRAINTS:
    - 100% in-memory data structures.
    - ZERO calls to ctypes, Win32, psutil, tasklist, or OS libraries.
    - ZERO process launches, process terminations, or shell executions.
    - ZERO keyboard, mouse, or GUI events.
    - ZERO network access.
    """

    def __init__(self):
        self._windows: Dict[int, WindowInfo] = {}
        self._foreground_hwnd: Optional[int] = None
        self._hung_hwnds: Set[int] = set()
        self._activation_failures: Set[int] = set()
        self._false_success_hwnds: Set[int] = set()
        self._close_failures: Set[int] = set()
        self._prompt_blocked_hwnds: Set[int] = set()
        self._delayed_close_configs: Dict[int, int] = {}
        self._active_delayed_closes: Dict[int, int] = {}
        self._move_failures: Set[int] = set()
        self._no_op_move_hwnds: Set[int] = set()
        self._resize_failures: Set[int] = set()
        self._no_op_resize_hwnds: Set[int] = set()

    # --- Test Harness Configuration Methods ---

    def add_window(self, window: WindowInfo) -> None:
        """Register or update a window snapshot in the mock desktop."""
        if not isinstance(window, WindowInfo):
            raise TypeError(f"window must be a WindowInfo instance, got {type(window).__name__}")
        
        if window.is_foreground:
            # Enforce single foreground window invariant across the system (R-1)
            self._foreground_hwnd = window.hwnd
            for h, w in list(self._windows.items()):
                if h != window.hwnd and w.is_foreground:
                    self._windows[h] = WindowInfo(
                        hwnd=w.hwnd,
                        pid=w.pid,
                        title=w.title,
                        class_name=w.class_name,
                        is_visible=w.is_visible,
                        is_responsive=w.is_responsive,
                        display_state=w.display_state,
                        is_foreground=False,
                        x=w.x,
                        y=w.y,
                        width=w.width,
                        height=w.height,
                        process_name=w.process_name,
                    )
        elif self._foreground_hwnd == window.hwnd:
            # Overwriting the current foreground window with a non-foreground window clears foreground
            self._foreground_hwnd = None

        self._windows[window.hwnd] = window

    def remove_window(self, hwnd: int) -> Optional[WindowInfo]:
        """Remove a window snapshot from the mock desktop (simulates window closure)."""
        if hwnd in self._hung_hwnds:
            self._hung_hwnds.discard(hwnd)
        if hwnd in self._activation_failures:
            self._activation_failures.discard(hwnd)
        if hwnd in self._false_success_hwnds:
            self._false_success_hwnds.discard(hwnd)
        if hwnd in self._close_failures:
            self._close_failures.discard(hwnd)
        if hwnd in self._prompt_blocked_hwnds:
            self._prompt_blocked_hwnds.discard(hwnd)
        if hwnd in self._delayed_close_configs:
            del self._delayed_close_configs[hwnd]
        if hwnd in self._active_delayed_closes:
            del self._active_delayed_closes[hwnd]
        if hwnd in self._move_failures:
            self._move_failures.discard(hwnd)
        if hwnd in self._no_op_move_hwnds:
            self._no_op_move_hwnds.discard(hwnd)
        if hwnd in self._resize_failures:
            self._resize_failures.discard(hwnd)
        if hwnd in self._no_op_resize_hwnds:
            self._no_op_resize_hwnds.discard(hwnd)
        if self._foreground_hwnd == hwnd:
            self._foreground_hwnd = None
        return self._windows.pop(hwnd, None)

    def clear(self) -> None:
        """Clear all windows and reset mock state."""
        self._windows.clear()
        self._foreground_hwnd = None
        self._hung_hwnds.clear()
        self._activation_failures.clear()
        self._false_success_hwnds.clear()
        self._close_failures.clear()
        self._prompt_blocked_hwnds.clear()
        self._delayed_close_configs.clear()
        self._active_delayed_closes.clear()
        self._move_failures.clear()
        self._no_op_move_hwnds.clear()
        self._resize_failures.clear()
        self._no_op_resize_hwnds.clear()

    def set_close_failure(self, hwnd: int, fail: bool = True) -> None:
        """Configure whether closing the specified HWND should fail/be refused."""
        if fail:
            self._close_failures.add(hwnd)
        else:
            self._close_failures.discard(hwnd)

    def set_prompt_blocked(self, hwnd: int, blocked: bool = True) -> None:
        """Configure whether closing the specified HWND gets blocked by a prompt (leaves window open & unresponsive)."""
        if blocked:
            self._prompt_blocked_hwnds.add(hwnd)
            self._hung_hwnds.add(hwnd)
        else:
            self._prompt_blocked_hwnds.discard(hwnd)
            self._hung_hwnds.discard(hwnd)

    def set_delayed_close(self, hwnd: int, delay_probes: int = 1) -> None:
        """Configure delayed window closure across a number of observation probes."""
        self._delayed_close_configs[hwnd] = delay_probes

    def set_move_failure(self, hwnd: int, fail: bool = True) -> None:
        """Configure whether moving the specified HWND should fail/be refused."""
        if fail:
            self._move_failures.add(hwnd)
        else:
            self._move_failures.discard(hwnd)

    def set_no_op_move(self, hwnd: int, enable: bool = True) -> None:
        """Configure whether moving HWND succeeds in dispatch but does not update coordinates (simulates no-op / unchanged position)."""
        if enable:
            self._no_op_move_hwnds.add(hwnd)
        else:
            self._no_op_move_hwnds.discard(hwnd)

    def set_resize_failure(self, hwnd: int, fail: bool = True) -> None:
        """Configure whether resizing the specified HWND should fail/be refused."""
        if fail:
            self._resize_failures.add(hwnd)
        else:
            self._resize_failures.discard(hwnd)

    def set_no_op_resize(self, hwnd: int, enable: bool = True) -> None:
        """Configure whether resizing HWND succeeds in dispatch but does not update dimensions (simulates no-op / unchanged dimensions)."""
        if enable:
            self._no_op_resize_hwnds.add(hwnd)
        else:
            self._no_op_resize_hwnds.discard(hwnd)

    def set_window_dimensions(self, hwnd: int, width: int, height: int) -> None:
        """Direct test harness helper to explicitly set mock window dimensions."""
        if hwnd not in self._windows:
            raise StaleWindowHandleError(f"Cannot set dimensions on non-existent HWND {hwnd}")
        w = self._windows[hwnd]
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd,
            pid=w.pid,
            title=w.title,
            class_name=w.class_name,
            is_visible=w.is_visible,
            is_responsive=w.is_responsive,
            display_state=w.display_state,
            is_foreground=w.is_foreground,
            x=w.x,
            y=w.y,
            width=width,
            height=height,
            process_name=w.process_name,
        )

    def set_window_position(self, hwnd: int, x: int, y: int) -> None:
        """Direct test harness helper to explicitly set mock window coordinates."""
        if hwnd not in self._windows:
            raise StaleWindowHandleError(f"Cannot set position on non-existent HWND {hwnd}")
        w = self._windows[hwnd]
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd,
            pid=w.pid,
            title=w.title,
            class_name=w.class_name,
            is_visible=w.is_visible,
            is_responsive=w.is_responsive,
            display_state=w.display_state,
            is_foreground=w.is_foreground,
            x=x,
            y=y,
            width=w.width,
            height=w.height,
            process_name=w.process_name,
        )

    def set_foreground_hwnd(self, hwnd: Optional[int]) -> None:
        """Directly set the mock foreground window handle."""
        if hwnd is not None and hwnd not in self._windows:
            raise StaleWindowHandleError(f"Cannot set foreground to non-existent HWND {hwnd}")
        self._foreground_hwnd = hwnd
        for h, w in list(self._windows.items()):
            should_be_fg = (h == hwnd)
            if w.is_foreground != should_be_fg:
                # Replace with updated immutable snapshot
                self._windows[h] = WindowInfo(
                    hwnd=w.hwnd,
                    pid=w.pid,
                    title=w.title,
                    class_name=w.class_name,
                    is_visible=w.is_visible,
                    is_responsive=w.is_responsive,
                    display_state=w.display_state,
                    is_foreground=should_be_fg,
                    x=w.x,
                    y=w.y,
                    width=w.width,
                    height=w.height,
                    process_name=w.process_name,
                )

    def mark_window_hung(self, hwnd: int, hung: bool = True) -> None:
        """Mark a window as hung/unresponsive for responsiveness checks."""
        if hwnd not in self._windows:
            raise StaleWindowHandleError(f"Cannot mark non-existent HWND {hwnd} as hung")
        if hung:
            self._hung_hwnds.add(hwnd)
        else:
            self._hung_hwnds.discard(hwnd)

    def set_activation_failure(self, hwnd: int, fail: bool = True) -> None:
        """Configure set_foreground_window to fail for a specific window handle."""
        if fail:
            self._activation_failures.add(hwnd)
        else:
            self._activation_failures.discard(hwnd)

    def set_simulate_false_success(self, hwnd: int, enable: bool = True) -> None:
        """
        Configure set_foreground_window to report True (success) for HWND
        without actually updating desktop foreground state.
        Used to test ARC's independent verification and false-success detection.
        """
        if enable:
            self._false_success_hwnds.add(hwnd)
        else:
            self._false_success_hwnds.discard(hwnd)

    # --- IWindowResolver Interface Implementation ---

    def enumerate_windows(self) -> List[WindowInfo]:
        """Return all registered mock desktop windows."""
        return list(self._windows.values())

    def find_windows_for_process(self, pid: int) -> List[WindowInfo]:
        """Return all registered mock windows belonging to the given PID."""
        if not isinstance(pid, int) or pid < 0:
            raise ValueError(f"pid must be a non-negative integer, got {pid!r}")
        return [w for w in self._windows.values() if w.pid == pid]

    def find_windows_by_title(self, title_query: str, case_sensitive: bool = False) -> List[WindowInfo]:
        """Search mock windows whose title contains title_query."""
        if not isinstance(title_query, str):
            raise ValueError(f"title_query must be a string, got {type(title_query).__name__}")
        if not title_query.strip():
            raise ValueError("title_query must be a non-empty string")
        target = title_query if case_sensitive else title_query.lower()
        matches = []
        for w in self._windows.values():
            title = w.title if case_sensitive else w.title.lower()
            if target in title:
                matches.append(w)
        return matches

    def get_window_by_hwnd(self, hwnd: int) -> Optional[WindowInfo]:
        """
        Authoritative mock observation of a window by HWND.
        """
        if not is_valid_hwnd(hwnd):
            return None
        if hwnd in self._active_delayed_closes:
            if self._active_delayed_closes[hwnd] <= 0:
                del self._active_delayed_closes[hwnd]
                self.remove_window(hwnd)
                return None
            self._active_delayed_closes[hwnd] -= 1
        return self._windows.get(hwnd)

    def get_foreground_window(self) -> Optional[WindowInfo]:
        """Return the active mock foreground window, or None."""
        if self._foreground_hwnd is not None and self._foreground_hwnd in self._windows:
            return self._windows[self._foreground_hwnd]
        return None

    def set_foreground_window(self, hwnd: int) -> bool:
        """
        Simulate activating the specified window handle.
        Returns False if handle does not exist or was configured to fail.
        """
        if not is_valid_hwnd(hwnd):
            return False
        if hwnd not in self._windows:
            return False
        if hwnd in self._activation_failures:
            return False

        if hwnd in self._false_success_hwnds:
            # Simulate API claiming success without OS transferring foreground focus
            return True

        # Transition foreground state
        self.set_foreground_hwnd(hwnd)
        return True

    def is_window_responsive(self, hwnd: int, timeout_ms: int = 500) -> bool:
        """
        Check if the window is responsive.
        Returns False if window handle does not exist, is marked hung, or has is_responsive=False.
        """
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise ValueError(
                f"timeout_ms must be a positive integer strictly greater than zero, got {timeout_ms!r}"
            )
        if not is_valid_hwnd(hwnd):
            return False
        if hwnd not in self._windows:
            return False
        if hwnd in self._hung_hwnds:
            return False
        return self._windows[hwnd].is_responsive

    def set_window_display_state(self, hwnd: int, display_state: WindowDisplayState) -> bool:
        """
        Simulate a display state transition (MINIMIZED, MAXIMIZED, NORMAL) for the specified window handle.
        """
        if not is_valid_hwnd(hwnd):
            return False
        if not isinstance(display_state, WindowDisplayState):
            raise ValueError(f"display_state must be a WindowDisplayState enum, got {display_state!r}")
        if hwnd not in self._windows:
            return False
        if hwnd in self._activation_failures:
            return False

        if hwnd in self._false_success_hwnds:
            # Simulate API claiming success without actually mutating display state
            return True

        w = self._windows[hwnd]

        # Enforce state consistency invariants:
        if display_state == WindowDisplayState.HIDDEN:
            new_visible = False
            new_foreground = False
            if self._foreground_hwnd == hwnd:
                self._foreground_hwnd = None
        elif display_state == WindowDisplayState.MINIMIZED:
            new_visible = True
            new_foreground = False
            if self._foreground_hwnd == hwnd:
                self._foreground_hwnd = None
        elif display_state in (WindowDisplayState.NORMAL, WindowDisplayState.MAXIMIZED):
            new_visible = True
            new_foreground = w.is_foreground
        else:
            new_visible = w.is_visible
            new_foreground = False

        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd,
            pid=w.pid,
            title=w.title,
            class_name=w.class_name,
            is_visible=new_visible,
            is_responsive=w.is_responsive,
            display_state=display_state,
            is_foreground=new_foreground,
            x=w.x,
            y=w.y,
            width=w.width,
            height=w.height,
            process_name=w.process_name,
        )
        return True

    def close_window(self, hwnd: int) -> bool:
        """
        Simulate requesting closure of the specified window handle.
        """
        if not is_valid_hwnd(hwnd):
            return False
        if hwnd not in self._windows:
            return False
        if hwnd in self._close_failures:
            return False

        if hwnd in self._false_success_hwnds:
            # Simulate API claiming success without actually removing/closing the window
            return True

        if hwnd in self._prompt_blocked_hwnds:
            # Window remained open due to save/confirmation prompt (unresponsive)
            return True

        if hwnd in self._delayed_close_configs:
            # Delayed closure: close accepted, armed to close after specified probe count
            self._active_delayed_closes[hwnd] = self._delayed_close_configs[hwnd]
            return True

        # Normal closure: remove window from mock desktop
        self.remove_window(hwnd)
        return True

    def move_window(self, hwnd: int, x: int, y: int) -> bool:
        """
        Simulate moving the specified window handle to coordinates (x, y).

        BEHAVIOR & INTEGRITY CONSTRAINTS:
        - Validates hwnd exists in mock desktop.
        - Validates x and y are integers.
        - Checks simulation failure flags (_move_failures, _activation_failures).
        - Checks false-success flag (_false_success_hwnds, _no_op_move_hwnds).
        - Updates mock window coordinates upon success.
        """
        if not is_valid_hwnd(hwnd):
            return False
        if not isinstance(x, int) or isinstance(x, bool):
            return False
        if not isinstance(y, int) or isinstance(y, bool):
            return False
        if hwnd not in self._windows:
            return False
        if hwnd in self._move_failures:
            return False

        if hwnd in self._false_success_hwnds or hwnd in self._no_op_move_hwnds:
            # Simulate dispatch reporting success while window does not update position
            return True

        w = self._windows[hwnd]
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd,
            pid=w.pid,
            title=w.title,
            class_name=w.class_name,
            is_visible=w.is_visible,
            is_responsive=w.is_responsive,
            display_state=w.display_state,
            is_foreground=w.is_foreground,
            x=x,
            y=y,
            width=w.width,
            height=w.height,
            process_name=w.process_name,
        )
        return True

    def resize_window(self, hwnd: int, width: int, height: int) -> bool:
        """
        Simulate resizing the specified window handle to dimensions (width, height).

        BEHAVIOR & INTEGRITY CONSTRAINTS:
        - Validates hwnd exists in mock desktop.
        - Validates width and height are positive integers (not bools).
        - Checks simulation failure flags (_resize_failures, _activation_failures).
        - Checks false-success flag (_false_success_hwnds, _no_op_resize_hwnds).
        - Updates mock window dimensions upon success (preserving x, y).
        """
        if not is_valid_hwnd(hwnd):
            return False
        if not isinstance(width, int) or isinstance(width, bool) or width <= 0 or width > 50_000:
            return False
        if not isinstance(height, int) or isinstance(height, bool) or height <= 0 or height > 50_000:
            return False
        if hwnd not in self._windows:
            return False
        if hwnd in self._resize_failures:
            return False

        if hwnd in self._false_success_hwnds or hwnd in self._no_op_resize_hwnds:
            # Simulate dispatch reporting success while window does not update dimensions
            return True

        w = self._windows[hwnd]
        self._windows[hwnd] = WindowInfo(
            hwnd=w.hwnd,
            pid=w.pid,
            title=w.title,
            class_name=w.class_name,
            is_visible=w.is_visible,
            is_responsive=w.is_responsive,
            display_state=w.display_state,
            is_foreground=w.is_foreground,
            x=w.x,
            y=w.y,
            width=width,
            height=height,
            process_name=w.process_name,
        )
        return True


# Export concrete Windows observation resolver (Milestone M5D.5)
try:
    from windows_resolver import WindowsApiResolver
except ImportError:
    pass
