"""
ARC window controls setting - Milestone M13.1

One yes or no, off by default: may the command line focus, minimize, maximize, restore, move, resize and close
windows? It changes only through the "windows" command in arc.py, which runs before the engine: no plan, model
answer or file content can turn it on.

Turning it on does not approve anything. It lets such a step reach the usual checks and the usual prompt, which
still shows each window and asks. The setting is read once, when an engine is built, so an engine's own
authorization never changes while it exists.
"""

import json
import os
import tempfile
from typing import Optional

from file_access import settings_dir


class WindowSettingError(ValueError):
    """The setting cannot be saved."""


class WindowSetting:
    """Off unless loaded from a file that says exactly ``true``. Without ``store_path`` it cannot be changed."""

    def __init__(self, store_path: Optional[str] = None):
        self.store_path = store_path
        self.load_error: Optional[str] = None
        self._on = False

    @classmethod
    def load(cls, store_path: Optional[str] = None) -> "WindowSetting":
        """Read the setting. A damaged file means off, and it is reported and not overwritten."""
        setting = cls(store_path or os.path.join(settings_dir(), "window_controls.json"))
        if not os.path.lexists(setting.store_path):
            return setting
        try:
            with open(setting.store_path, encoding="utf-8") as fh:
                value = json.load(fh)["window_controls"]
            if type(value) is not bool:
                raise ValueError("the setting must be true or false")
            setting._on = value
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            setting.load_error = f"Window controls are off, because {setting.store_path} could not be read: {exc}"
        return setting

    @property
    def on(self) -> bool:
        return self._on

    def change(self, on: bool) -> None:
        """Save first, then use it. Turning it off always takes effect here, even if it cannot be saved."""
        if type(on) is not bool:
            raise WindowSettingError("the setting must be on or off.")
        if not on:
            self._on = False
        if self.store_path is None:
            raise WindowSettingError("this setting is not saved anywhere, so it cannot be changed.")
        if self.load_error:
            raise WindowSettingError(f"{self.load_error}. Repair or delete that file first.")
        parent = os.path.dirname(self.store_path)
        try:
            os.makedirs(parent, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix="window_controls.", suffix=".tmp", dir=parent)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"window_controls": on}, fh)
            os.replace(temporary, self.store_path)  # ARC's own settings file, never a user file
        except OSError as exc:
            raise WindowSettingError(f"the setting could not be saved ({exc}).") from exc
        self._on = on
