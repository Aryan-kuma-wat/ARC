"""
ARC window controls setting - Milestone M13.1

One yes or no, off by default: may the command line focus, minimize, maximize, restore, move, resize and close
windows? It changes only through the "windows" command in arc.py, which runs before the engine: no plan, model
answer or file content can turn it on.

Turning it on does not approve anything. It lets such a step reach the usual checks and the usual prompt, which
still shows each window and asks. arc.py reads the setting before each command and builds a new engine if it has
changed, so an engine's own authorization never changes while it exists. A plan that is already on the screen when
another ARC window turns the setting off can still be approved.
"""

import json
import os
from typing import Optional

from file_access import settings_dir, write_settings


class WindowSettingError(ValueError):
    """The setting cannot be saved."""


class WindowSetting:
    """Off unless loaded from a file that says exactly ``true``. Without ``store_path`` it cannot be changed."""

    def __init__(self, store_path: Optional[str] = None):
        self.store_path = store_path
        self.load_error: Optional[str] = None
        self._on = False
        self._kept_off = False  # "windows off" could not be saved, so the file still says on

    @classmethod
    def load(cls, store_path: Optional[str] = None) -> "WindowSetting":
        """Read the setting. A damaged file means off, and it is reported and not overwritten."""
        setting = cls(store_path or os.path.join(settings_dir(), "window_controls.json"))
        setting.refresh()
        return setting

    def refresh(self) -> None:
        """Read the setting again: another ARC window may have changed it. arc.py does so before each command."""
        if self.store_path is None:
            return
        self._on, self.load_error = False, None
        if not os.path.lexists(self.store_path):
            return
        try:
            with open(self.store_path, encoding="utf-8") as fh:
                value = json.load(fh)["window_controls"]
            if type(value) is not bool:
                raise ValueError("the setting must be true or false")
            self._on = value and not self._kept_off
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            self.load_error = f"Window controls are off, because {self.store_path} could not be read: {exc}"

    @property
    def on(self) -> bool:
        return self._on

    def change(self, on: bool) -> None:
        """Save first, then use it. Turning it off always takes effect here, even if it cannot be saved."""
        if type(on) is not bool:
            raise WindowSettingError("the setting must be on or off.")
        if not on:
            self._on, self._kept_off = False, True
        if self.store_path is None:
            raise WindowSettingError("this setting is not saved anywhere, so it cannot be changed.")
        if self.load_error:
            raise WindowSettingError(f"{self.load_error}. Repair or delete that file first.")
        try:
            write_settings(self.store_path, {"window_controls": on})
        except OSError as exc:
            raise WindowSettingError(f"the setting could not be saved ({exc}).") from exc
        self._on, self._kept_off = on, False
