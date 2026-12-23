"""
Website Resolver for ARC Desktop Chatbot
Resolves website references and discovers portable Windows browsers.
"""

import os
import re
import shutil
import urllib.parse
from typing import Dict, List, Optional, Tuple

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows platforms
    winreg = None


_DNS_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


class WebResolver:
    """Resolve website references and select a browser deterministically."""

    SUPPORTED_BROWSER_ORDER: Tuple[str, ...] = ("edge", "chrome", "firefox", "brave")

    BROWSER_ALIASES: Dict[str, str] = {
        "edge": "edge",
        "msedge": "edge",
        "ms edge": "edge",
        "microsoft edge": "edge",
        "chrome": "chrome",
        "google chrome": "chrome",
        "firefox": "firefox",
        "mozilla firefox": "firefox",
        "brave": "brave",
        "brave browser": "brave",
    }

    def __init__(self, preferred_browser: Optional[str] = None):
        # Explicit browser preference takes priority over auto-discovery when present
        self.preferred_browser = preferred_browser

        # Common website shortcuts
        self.website_map: Dict[str, str] = {
            "youtube": "https://youtube.com",
            "google": "https://google.com",
            "gmail": "https://gmail.com",
            "facebook": "https://facebook.com",
            "twitter": "https://twitter.com",
            "instagram": "https://instagram.com",
            "github": "https://github.com",
            "reddit": "https://reddit.com",
            "amazon": "https://amazon.com",
            "netflix": "https://netflix.com",
            "spotify": "https://spotify.com",
            "linkedin": "https://linkedin.com",
            "wikipedia": "https://wikipedia.org",
            "stackoverflow": "https://stackoverflow.com",
            "twitch": "https://twitch.tv",
            "discord": "https://discord.com",
        }

    @property
    def brave_path(self) -> Optional[str]:
        """Locate Brave browser executable when installed."""
        return self._find_browser_by_name("brave")

    def _get_browser_candidate_paths(self, browser_name: str) -> List[str]:
        """Return portable candidate executable paths for a supported browser."""
        pf = os.environ.get("PROGRAMFILES", "")
        pf86 = os.environ.get("PROGRAMFILES(X86)", "")
        local = os.environ.get("LOCALAPPDATA", "")

        rel_paths: Dict[str, List[Tuple[str, str]]] = {
            "edge": [
                (pf, "Microsoft\\Edge\\Application\\msedge.exe"),
                (pf86, "Microsoft\\Edge\\Application\\msedge.exe"),
                (local, "Microsoft\\Edge\\Application\\msedge.exe"),
            ],
            "chrome": [
                (pf, "Google\\Chrome\\Application\\chrome.exe"),
                (pf86, "Google\\Chrome\\Application\\chrome.exe"),
                (local, "Google\\Chrome\\Application\\chrome.exe"),
            ],
            "firefox": [
                (pf, "Mozilla Firefox\\firefox.exe"),
                (pf86, "Mozilla Firefox\\firefox.exe"),
                (local, "Mozilla Firefox\\firefox.exe"),
            ],
            "brave": [
                (pf, "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
                (pf86, "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
                (local, "BraveSoftware\\Brave-Browser\\Application\\brave.exe"),
            ],
        }

        candidates: List[str] = []
        for base_dir, rel_exe in rel_paths.get(browser_name, []):
            if base_dir:
                candidates.append(os.path.join(base_dir, rel_exe))
        return candidates

    def _find_browser_by_name(self, browser_name: str) -> Optional[str]:
        """Locate an installed browser executable by canonical name."""
        canonical = self.BROWSER_ALIASES.get(browser_name.strip().lower())
        if not canonical:
            return None
        for path in self._get_browser_candidate_paths(canonical):
            if os.path.isfile(path):
                return path
        return None

    def _find_brave(self) -> Optional[str]:
        """Locate Brave browser executable (compatibility helper)."""
        return self._find_browser_by_name("brave")

    def _resolve_configured_browser(self, configured: str) -> Optional[str]:
        """Resolve an explicitly configured browser path, alias, or executable name when present."""
        if not configured or not isinstance(configured, str):
            return None
        candidate = configured.strip()
        if not candidate or candidate.startswith("-") or candidate.startswith("/"):
            return None
        if any(ord(c) < 32 or ord(c) == 127 for c in candidate):
            return None

        # Named browser preference (e.g., "chrome", "firefox", "edge", "brave")
        by_alias = self._find_browser_by_name(candidate)
        if by_alias:
            return by_alias

        # Explicit filesystem executable path
        if candidate.lower().endswith(".exe") and os.path.isfile(candidate):
            return candidate

        # Bare command on PATH
        if not any(sep in candidate for sep in ("\\", "/")) and not os.path.splitdrive(candidate)[0]:
            which_path = shutil.which(candidate)
            if which_path and which_path.lower().endswith(".exe") and os.path.isfile(which_path):
                return which_path

        return None

    def discover_browsers(self) -> List[Tuple[str, str]]:
        """Discover supported installed browsers in deterministic preference order."""
        found: List[Tuple[str, str]] = []
        for browser_name in self.SUPPORTED_BROWSER_ORDER:
            path = self._find_browser_by_name(browser_name)
            if path:
                found.append((browser_name, path))
        return found

    @staticmethod
    def _extract_executable_from_command(command: str) -> Optional[str]:
        """Safely extract a quoted or unquoted .exe path from a Windows registry command string."""
        if not command or not isinstance(command, str):
            return None
        expanded = os.path.expandvars(command.strip())
        if not expanded:
            return None

        exe_path: Optional[str] = None
        if expanded.startswith('"'):
            end_quote = expanded.find('"', 1)
            if end_quote > 1:
                exe_path = expanded[1:end_quote].strip()
        else:
            match = re.match(r"^(.*?\.exe)(?:\s|$)", expanded, flags=re.IGNORECASE)
            if match:
                exe_path = match.group(1).strip()

        if not exe_path or exe_path.startswith("-") or any(ord(c) < 32 or ord(c) == 127 for c in exe_path):
            return None
        if not exe_path.lower().endswith(".exe"):
            return None
        if os.path.isfile(exe_path):
            return exe_path
        return None

    def _find_default_http_handler(self) -> Optional[str]:
        """Fall back to the registered Windows default HTTPS/HTTP handler executable."""
        if winreg is None:
            return None

        for proto in ("https", "http"):
            user_choice_key = (
                f"Software\\Microsoft\\Windows\\Shell\\Associations\\UrlAssociations\\{proto}\\UserChoice"
            )
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, user_choice_key) as key:
                    prog_id, _ = winreg.QueryValueEx(key, "ProgId")
                if isinstance(prog_id, str) and prog_id.strip():
                    cmd_key = f"{prog_id.strip()}\\shell\\open\\command"
                    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, cmd_key) as key:
                        cmd_val, _ = winreg.QueryValueEx(key, "")
                    exe = self._extract_executable_from_command(cmd_val)
                    if exe:
                        return exe
            except OSError:
                pass

            direct_cmd_key = f"{proto}\\shell\\open\\command"
            try:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, direct_cmd_key) as key:
                    cmd_val, _ = winreg.QueryValueEx(key, "")
                exe = self._extract_executable_from_command(cmd_val)
                if exe:
                    return exe
            except OSError:
                pass

        return None

    def resolve_browser(self) -> Optional[str]:
        """
        Resolve browser executable using deterministic priority:
        1. Explicitly configured browser (preferred_browser arg or ARC_BROWSER env var) when present.
        2. Supported installed browsers (Edge, Chrome, Firefox, Brave).
        3. Windows default HTTP/HTTPS handler from registry.
        4. None if no valid browser launch mechanism is available.
        """
        configured = (
            self.preferred_browser
            if self.preferred_browser is not None
            else os.environ.get("ARC_BROWSER")
        )
        if configured:
            explicit = self._resolve_configured_browser(configured)
            if explicit:
                return explicit

        for browser_name in self.SUPPORTED_BROWSER_ORDER:
            path = self._find_browser_by_name(browser_name)
            if path:
                return path

        return self._find_default_http_handler()

    @staticmethod
    def _is_valid_http_url(candidate: str) -> bool:
        """Validate strict HTTP/HTTPS URL constraints."""
        if not candidate or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in candidate):
            return False
        if "\\" in candidate:
            # Browsers read a backslash as '/', urllib does not: evil.example\@google.com has two hosts.
            return False
        try:
            parsed = urllib.parse.urlparse(candidate)
        except ValueError:
            return False
        if "@" in parsed.netloc or "%" in parsed.netloc:
            # user:pass@ only disguises the host, and browsers decode %-escapes in it.
            return False
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        if not parsed.netloc or not parsed.hostname:
            return False
        if parsed.hostname.startswith("-") or " " in parsed.hostname:
            return False
        try:
            if parsed.port is not None and not (1 <= parsed.port <= 65535):
                return False
        except ValueError:
            return False
        return True

    @staticmethod
    def _is_valid_multi_label_domain(authority: str) -> bool:
        """Return True only for explicit domain authorities (e.g. github.com, docs.python.org:8443)."""
        if not authority or "@" in authority:
            return False
        host = authority
        if ":" in authority:
            host_part, port_part = authority.rsplit(":", 1)
            if not port_part.isdigit():
                return False
            port_num = int(port_part)
            if not (1 <= port_num <= 65535):
                return False
            host = host_part

        if "." not in host or host.startswith(".") or host.endswith(".") or ".." in host:
            return False
        labels = host.split(".")
        if len(labels) < 2:
            return False
        for label in labels:
            if not _DNS_LABEL_RE.match(label):
                return False
        tld = labels[-1].lower()
        if not ((tld.isalpha() and len(tld) >= 2) or (tld.startswith("xn--") and len(tld) > 4)):
            return False
        return True

    def _resolve_url(self, website_ref: str) -> Optional[str]:
        """Convert validated website reference to HTTP/HTTPS URL, or None if invalid/ambiguous."""
        if not website_ref or not isinstance(website_ref, str):
            return None

        raw = website_ref.strip()
        if not raw or raw.startswith("-") or raw.startswith("/"):
            return None
        if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in raw):
            return None

        raw_lower = raw.lower()

        # 1. Explicit HTTP/HTTPS URLs: preserve valid URL including path/query/fragment case
        if raw_lower.startswith("http://") or raw_lower.startswith("https://"):
            scheme_end = raw.find("://")
            normalized = raw[:scheme_end].lower() + raw[scheme_end:]
            return normalized if self._is_valid_http_url(normalized) else None

        # 2. Reject any other scheme (javascript:, file:, data:, ftp:, about:, etc.)
        authority_head = re.split(r"[/?#]", raw, maxsplit=1)[0]
        if "://" in raw:
            return None
        if ":" in authority_head:
            _, after_colon = authority_head.split(":", 1)
            if not after_colon.isdigit():
                return None

        # 3. Exact known-website shortcut lookup (without rewriting arbitrary unknown names)
        lookup_ref = raw_lower.rstrip("/")
        if lookup_ref.startswith("www."):
            lookup_ref = lookup_ref[4:]
        if lookup_ref in self.website_map:
            return self.website_map[lookup_ref]

        # 4. Explicit multi-label domain (with optional :port/path?query#fragment)
        if self._is_valid_multi_label_domain(authority_head):
            candidate = f"https://{raw}"
            return candidate if self._is_valid_http_url(candidate) else None

        # 5. Unknown bare host tokens must NOT be silently rewritten into .com domains
        return None

    def resolve(self, website_ref: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Resolve a website reference and an available browser executable.

        Returns:
            Tuple of (url, browser_path):
            - (None, None) when no browser launch mechanism is available.
            - (None, browser_path) when a browser exists but website_ref is invalid/unknown.
            - (url, browser_path) on valid resolution.
        """
        browser_path = self.resolve_browser()
        if not browser_path:
            return None, None

        url = self._resolve_url(website_ref)
        return url, browser_path

    def resolve_with_browser(self, website_ref: str, browser_path: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Resolve website URL and pair it with an explicitly specified browser path.
        """
        url = self._resolve_url(website_ref)
        return (url, browser_path)

    def is_brave_available(self) -> bool:
        """Check if Brave browser is available."""
        return self.brave_path is not None
