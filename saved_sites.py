"""
ARC saved sites - Milestone M12

Names the user gave to web addresses, so that "open my portfolio" works. The list changes only through the "sites"
command in arc.py, which runs before the engine: no plan, model answer or web page can add an entry. ARC does not
read the browser's own bookmarks.

A saved site gives no extra permission. Opening it goes through the same checks and the same prompt as a typed
address, and the prompt shows the real address, not only the name. Every entry is checked again when it is loaded.
"""

import contextlib
import json
import os
import re
from typing import Any, Dict, Iterator, List, Optional

from file_access import settings_dir, settings_lock, write_settings

MAX_SITES = 200

_NAME = re.compile(r"[^\W_][\w \-]{0,39}")
# Words that ARC's own grammar gives a meaning, so a site with such a name could not be opened reliably.
_RESERVED_WORDS = frozenset({
    "and", "then", "after", "in", "inside", "from", "it", "this", "that", "them", "these", "those", "tab", "tabs",
    "window", "file", "folder", "directory", "app", "application", "program", "website", "site", "page", "bookmark",
    "bookmarks", "browser", "desktop", "downloads", "documents", "pictures", "videos", "music", "home", "everything",
    "all", "something", "anything", "please", "now", "homepage", "webpage",
})
# Only characters that ARC can carry unchanged in a command. The last one must not look like sentence punctuation.
_ADDRESS = re.compile(r"https?://[A-Za-z0-9.\-]+(?::\d+)?(?:[/?#][A-Za-z0-9._~%/?#=&+:@!*$\-]*)?(?<=[A-Za-z0-9/\-_=])")


class SavedSiteError(ValueError):
    """A name or address that cannot be saved, or a list that cannot be read or written."""


def normal_name(name: str) -> str:
    """Case, spacing and a leading "the" or "my" make no difference: "open my blog" and "open blog" are the same."""
    return re.sub(r"^(?:(?:the|my) )+(?=.)", "", " ".join(name.lower().split()))


def check_entry(name: Any, address: Any) -> str:
    """The name as ARC stores it. Raises SavedSiteError if the entry cannot be used."""
    if not isinstance(name, str) or not isinstance(address, str):
        raise SavedSiteError("a site needs a name and an address.")
    clean = normal_name(name)
    if not _NAME.fullmatch(clean):
        raise SavedSiteError("a name can have up to 40 letters, digits, spaces and dashes.")
    reserved = _RESERVED_WORDS.intersection(clean.split())
    if reserved:
        raise SavedSiteError(f"a name cannot contain the word '{sorted(reserved)[0]}', because ARC uses it.")
    if len(address) > 2000 or not _ADDRESS.fullmatch(address) or "&&" in address:
        raise SavedSiteError("the address must be a web address (http or https) without unusual characters.")
    return clean


class SavedSites:
    """Name -> address. Empty unless loaded. Without ``store_path`` it cannot be changed."""

    def __init__(self, store_path: Optional[str] = None):
        self.store_path = store_path
        self.load_error: Optional[str] = None
        self._sites: Dict[str, str] = {}

    @classmethod
    def load(cls, store_path: Optional[str] = None) -> "SavedSites":
        """Read the list. A damaged file means no saved sites, and it is reported and not overwritten."""
        sites = cls(store_path or os.path.join(settings_dir(), "saved_sites.json"))
        sites.refresh()
        return sites

    def refresh(self) -> None:
        """Read the saved list again, because another ARC window may have changed it (see ApprovedFolders.refresh)."""
        if self.store_path is None:
            return
        self._sites, self.load_error = {}, None
        if not os.path.lexists(self.store_path):
            return
        try:
            with open(self.store_path, encoding="utf-8") as fh:
                saved = json.load(fh)["saved_sites"]
            if not isinstance(saved, dict) or len(saved) > MAX_SITES:
                raise ValueError("the list has the wrong format")
            self._sites = {check_entry(name, address): address for name, address in saved.items()}
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            self.load_error = f"No saved site can be used, because {self.store_path} could not be read: {exc}"

    @property
    def sites(self) -> Dict[str, str]:
        return dict(self._sites)

    def get(self, name: Any) -> Optional[str]:
        return self._sites.get(normal_name(name)) if isinstance(name, str) else None

    def names_of(self, address: str) -> List[str]:
        """The names the user gave to exactly this address."""
        return sorted(name for name, saved in self._sites.items() if saved == address)

    def add(self, name: str, address: str) -> str:
        clean = check_entry(name, address)
        with self._changing():
            if clean in self._sites:
                raise SavedSiteError(f"'{clean}' is already saved. Remove it first.")
            if len(self._sites) >= MAX_SITES:
                raise SavedSiteError(f"the list is full ({MAX_SITES} sites).")
            self._save({**self._sites, clean: address})
        return clean

    def remove(self, name: str) -> str:
        clean = normal_name(name)
        with self._changing():
            if clean not in self._sites:
                raise SavedSiteError(f"'{clean}' is not a saved site.")
            self._save({n: a for n, a in self._sites.items() if n != clean})
        return clean

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        """Each change starts from the saved list, so that it does not undo what another ARC window saved."""
        if self.store_path is None:
            raise SavedSiteError("this list of sites is not saved anywhere, so it cannot be changed.")
        try:
            with settings_lock(self.store_path):
                self.refresh()
                if self.load_error:
                    raise SavedSiteError(f"{self.load_error}. Repair or delete that file first.")
                yield
        except OSError as exc:
            raise SavedSiteError(f"the list of sites could not be saved ({exc}).") from exc

    def _save(self, sites: Dict[str, str]) -> None:
        """Write the list, then use it: a list that could not be saved is not used either. Only within _changing."""
        write_settings(self.store_path, {"saved_sites": sites})
        self._sites = sites
