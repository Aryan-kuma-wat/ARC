"""
ARC Behavioral Actions Layer - Milestone 1B
Abstract base class and concrete Action implementations with ExpectedState declarations.
"""

import os
from abc import ABC, abstractmethod
from typing import Tuple, Dict, Any, Optional

from models import RiskLevel, ExpectedState
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver
from app_closer import AppCloser
from executor import Executor, SUPPORTED_FILE_EXTENSIONS
import urllib.parse

# Prohibited dangerous / internal URL schemes
FORBIDDEN_URL_SCHEMES = (
    "javascript:", "file:", "data:", "vbscript:",
    "about:", "chrome:", "edge:", "brave:", "opera:", "blob:"
)


class Action(ABC):
    """Abstract base class for executable ARC actions"""

    def __init__(self, name: str, parameters: Dict[str, Any], risk_level: RiskLevel = RiskLevel.LOW):
        self.name = name
        self.parameters = parameters
        self.risk_level = risk_level

    @abstractmethod
    def validate(self) -> Tuple[bool, str]:
        """Validate action parameters and execution prerequisites"""
        pass

    @abstractmethod
    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        """Perform the action and return (success, message, result_data)"""
        pass

    @abstractmethod
    def observe(self) -> Tuple[bool, str]:
        """Perform basic post-execution observation"""
        pass

    @abstractmethod
    def get_expected_state(self) -> ExpectedState:
        """Return expected system state invariants after action executes"""
        pass

    @abstractmethod
    def rollback(self) -> Tuple[bool, str]:
        """Rollback interface for future undo capabilities"""
        pass


class AppLaunchAction(Action):
    """Action to launch an application"""

    def __init__(self, app_name: str, app_resolver: Optional[AppResolver] = None, executor: Optional[Executor] = None):
        super().__init__(name="AppLaunch", parameters={"app_name": app_name}, risk_level=RiskLevel.LOW)
        self.app_resolver = app_resolver or AppResolver()
        self.executor = executor or Executor()
        self.resolved_path: Optional[str] = None

    def validate(self) -> Tuple[bool, str]:
        app_name = self.parameters.get("app_name", "").strip()
        if not app_name:
            return False, "Application name cannot be empty."
        
        self.resolved_path = self.app_resolver.resolve(app_name)
        if not self.resolved_path:
            return False, f"Could not find application '{app_name}'. Make sure it's installed."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        app_name = self.parameters.get("app_name", "")
        if not self.resolved_path:
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        
        success, message = self.executor.execute_app(self.resolved_path)
        if success:
            return True, f"Opening {app_name}...", {"app_path": self.resolved_path, "app_name": app_name}
        return False, f"Error opening {app_name}: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        app_name = self.parameters.get("app_name", "")
        if not self.resolved_path:
            self.resolved_path = self.app_resolver.resolve(app_name)

        proc_name: Optional[str] = None

        # 1. Derive process name from resolved target if available
        if self.resolved_path:
            # UWP app mapping
            if self.resolved_path.startswith("uwp:"):
                uwp_id = self.resolved_path[4:].lower()
                if "immersivecontrolpanel" in uwp_id:
                    proc_name = "SystemSettings.exe"
                elif "calculator" in uwp_id:
                    proc_name = "CalculatorApp.exe"
                elif "paint" in uwp_id:
                    proc_name = "mspaint.exe"
                elif "windowsstore" in uwp_id:
                    proc_name = "WinStore.App.exe"
                elif "photos" in uwp_id:
                    proc_name = "Photos.exe"
                elif "camera" in uwp_id:
                    proc_name = "WindowsCamera.exe"
            # Executable file path
            elif self.resolved_path.endswith(".exe"):
                proc_name = os.path.basename(self.resolved_path)
            # Shortcut (.lnk)
            elif self.resolved_path.endswith(".lnk"):
                base_lnk = os.path.splitext(os.path.basename(self.resolved_path))[0].lower().strip()
                app_closer = AppCloser()
                proc_name = app_closer.resolve_app_name_to_process(base_lnk)

        # 2. Fallback to AppCloser mapping for the application name
        if not proc_name:
            app_closer = AppCloser()
            proc_name = app_closer.resolve_app_name_to_process(app_name)

        if proc_name:
            return ExpectedState(
                process_name=proc_name,
                expect_process_running=True,
                is_intermediate=False,
                description=f"Application process '{proc_name}' is active."
            )
        else:
            # Process verification is unsupported or uncertain: do not fabricate false process name
            return ExpectedState(
                process_name=None,
                expect_process_running=False,
                is_intermediate=False,
                description=f"Process verification unsupported or uncertain for '{app_name}'."
            )

    def observe(self) -> Tuple[bool, str]:
        exp = self.get_expected_state()
        if exp.process_name:
            app_closer = AppCloser()
            if app_closer.is_process_running(exp.process_name):
                return True, f"Basic observation: Process '{exp.process_name}' is active."
        return True, f"Basic observation: App launch initiated for '{self.parameters.get('app_name')}'."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for application launching in Milestone 1B."


class FileOpenAction(Action):
    """Action to open a file or folder"""

    def __init__(self, path_ref: str, file_resolver: Optional[FileResolver] = None, executor: Optional[Executor] = None):
        super().__init__(name="FileOpen", parameters={"path_ref": path_ref}, risk_level=RiskLevel.LOW)
        self.file_resolver = file_resolver or FileResolver()
        self.executor = executor or Executor()
        self.resolved_path: Optional[str] = None

    def validate(self) -> Tuple[bool, str]:
        path_ref = self.parameters.get("path_ref", "").strip()
        if not path_ref:
            return False, "File/folder path reference cannot be empty."
        
        self.resolved_path = self.file_resolver.resolve(path_ref)
        if not self.resolved_path:
            results = self.file_resolver.search_by_name(path_ref)
            if results:
                self.resolved_path = results[0][0]
        
        if not self.resolved_path:
            return False, f"Could not find '{path_ref}'. Check the path and try again."

        # Allow directory targets for folder navigation
        if os.path.isdir(self.resolved_path):
            return True, "Validation successful."

        # For files: enforce explicit extension allowlist
        ext = os.path.splitext(self.resolved_path)[1].lower()
        if ext:
            if ext not in SUPPORTED_FILE_EXTENSIONS:
                return False, f"Opening files with extension '{ext}' is not supported for security reasons."
        else:
            # Extensionless targets that are regular files on disk are rejected
            if os.path.exists(self.resolved_path) and not os.path.isdir(self.resolved_path):
                return False, "Opening files without a supported extension is not supported for security reasons."

        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        path_ref = self.parameters.get("path_ref", "")
        if not self.resolved_path:
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        
        success, message = self.executor.execute_file(self.resolved_path)
        if success:
            return True, f"Opening {path_ref}...", {"path": self.resolved_path}
        return False, f"Error opening {path_ref}: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        return ExpectedState(
            file_path=self.resolved_path or self.parameters.get("path_ref"),
            is_intermediate=False,
            description=f"Target file/folder path exists on disk."
        )

    def observe(self) -> Tuple[bool, str]:
        if self.resolved_path and os.path.exists(self.resolved_path):
            return True, f"Basic observation: Target '{self.resolved_path}' exists on disk."
        return False, "Basic observation: Target path does not exist."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for file opening in Milestone 1B."


class WebOpenAction(Action):
    """Action to open a website in a browser"""

    def __init__(self, website_ref: str, browser_name: Optional[str] = None, web_resolver: Optional[WebResolver] = None, app_resolver: Optional[AppResolver] = None, executor: Optional[Executor] = None):
        super().__init__(name="WebOpen", parameters={"website_ref": website_ref, "browser_name": browser_name}, risk_level=RiskLevel.LOW)
        self.web_resolver = web_resolver or WebResolver()
        self.app_resolver = app_resolver or AppResolver()
        self.executor = executor or Executor()
        self.url: Optional[str] = None
        self.browser_path: Optional[str] = None

    def validate(self) -> Tuple[bool, str]:
        website_ref = self.parameters.get("website_ref", "").strip()
        browser_name = self.parameters.get("browser_name")
        
        if not website_ref:
            return False, "Website reference cannot be empty."

        # Prevent browser CLI option switches and command flags
        if website_ref.startswith("-") or website_ref.startswith("/"):
            return False, f"Invalid website destination '{website_ref}': destination cannot start with '-' or '/'."

        # Check for forbidden protocol schemes upfront
        ref_lower = website_ref.lower().strip()
        if any(ref_lower.startswith(scheme) for scheme in FORBIDDEN_URL_SCHEMES):
            return False, f"Invalid URL scheme in '{website_ref}'. Only HTTP and HTTPS destinations are permitted."

        # Reject control characters
        if any(ord(c) < 32 or ord(c) == 127 for c in website_ref):
            return False, "Invalid website destination: contains control characters."

        # Validate browser name if explicitly specified (OPEN_IN_BROWSER)
        if browser_name:
            if not isinstance(browser_name, str) or not browser_name.strip():
                return False, "Browser name cannot be empty."
            if browser_name.strip().startswith("-") or browser_name.strip().startswith("/"):
                return False, f"Invalid browser name '{browser_name}': cannot start with '-' or '/'."
            self.browser_path = self.app_resolver.resolve(browser_name.strip())
            if not self.browser_path:
                return False, f"Could not find specified browser '{browser_name}'."
            self.url, _ = self.web_resolver.resolve_with_browser(website_ref, self.browser_path)
        else:
            self.url, self.browser_path = self.web_resolver.resolve(website_ref)
        
        if not self.browser_path:
            return False, "Browser not found. Please install a supported browser to open websites."

        if not self.url:
            return False, f"Could not resolve destination '{website_ref}' to a valid URL."

        # Strict URL parsing and destination validation
        parsed = urllib.parse.urlparse(self.url)
        if parsed.scheme.lower() not in ("http", "https"):
            return False, f"Invalid URL scheme '{parsed.scheme}'. Only HTTP and HTTPS are permitted."

        if not parsed.netloc or not parsed.hostname:
            return False, f"Invalid URL: missing or malformed hostname in '{self.url}'."

        if parsed.hostname.startswith("-"):
            return False, f"Invalid URL hostname '{parsed.hostname}': cannot start with '-'."

        if " " in parsed.hostname:
            return False, f"Invalid URL hostname: contains spaces in '{parsed.hostname}'."

        try:
            if parsed.port is not None:
                if not (1 <= parsed.port <= 65535):
                    return False, f"Invalid port number '{parsed.port}' in URL."
        except ValueError:
            return False, f"Malformed port in URL '{self.url}'."

        if self.url.startswith("-"):
            return False, "Invalid URL: destination cannot be interpreted as a command-line flag."
        
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        website_ref = self.parameters.get("website_ref", "")
        browser_name = self.parameters.get("browser_name") or "default browser"
        
        if not self.url or not self.browser_path:
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        
        success, message = self.executor.execute_website(self.url, self.browser_path)
        if success:
            return True, f"Opening {website_ref} in {browser_name}...", {"url": self.url, "browser_path": self.browser_path}
        return False, f"Error opening website: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        browser_exe = os.path.basename(self.browser_path) if self.browser_path else "browser.exe"
        return ExpectedState(
            process_name=browser_exe,
            url_domain=self.url,
            expect_process_running=True,
            is_intermediate=False,
            description=f"Browser process '{browser_exe}' launched for URL."
        )

    def observe(self) -> Tuple[bool, str]:
        return True, f"Basic observation: Browser process launched for URL '{self.url}'."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for web navigation in Milestone 1B."


class AppCloseAction(Action):
    """Action to close an application with safety freeze checks"""

    def __init__(self, app_name: str, app_closer: Optional[AppCloser] = None):
        super().__init__(name="AppClose", parameters={"app_name": app_name}, risk_level=RiskLevel.HIGH)
        self.app_closer = app_closer or AppCloser()

    def validate(self) -> Tuple[bool, str]:
        # SAFETY FREEZE: Check if running inside development/controller environment
        if os.environ.get('ANTIGRAVITY_AGENT') is not None:
            return False, "Close actions are disabled in development mode."
        
        app_name = self.parameters.get("app_name", "").strip()
        if not app_name:
            return False, "Please specify which app to close."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        valid, msg = self.validate()
        if not valid:
            return False, msg, {}
        
        app_name = self.parameters.get("app_name", "")
        success, message = self.app_closer.close_app(app_name)
        return success, message, {"app_name": app_name}

    def get_expected_state(self) -> ExpectedState:
        app_name = self.parameters.get("app_name", "")
        proc_name = self.app_closer.resolve_app_name_to_process(app_name)
        return ExpectedState(
            process_name=proc_name,
            expect_process_running=False,
            is_intermediate=False,
            description=f"Process '{proc_name}' is terminated."
        )

    def observe(self) -> Tuple[bool, str]:
        app_name = self.parameters.get("app_name", "")
        proc_name = self.app_closer.resolve_app_name_to_process(app_name)
        running = self.app_closer.is_process_running(proc_name)
        if not running:
            return True, f"Basic observation: Process '{proc_name}' is no longer running."
        return True, f"Basic observation: Close request sent to '{app_name}'."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for app closing."


class CreateFilePrepareAction(Action):
    """Action to launch/prepare an application for creating a new file"""

    def __init__(self, target_app: str, app_resolver: Optional[AppResolver] = None, executor: Optional[Executor] = None):
        super().__init__(name="CreateFilePrepare", parameters={"target_app": target_app}, risk_level=RiskLevel.LOW)
        self.app_resolver = app_resolver or AppResolver()
        self.executor = executor or Executor()
        self.resolved_path: Optional[str] = None

    def validate(self) -> Tuple[bool, str]:
        target_app = self.parameters.get("target_app", "").strip()
        if not target_app:
            return False, "Target application for file creation not specified."
        
        self.resolved_path = self.app_resolver.resolve(target_app)
        if not self.resolved_path:
            return False, f"Could not find application '{target_app}' to prepare file creation."
        return True, "Validation successful."

    def execute(self) -> Tuple[bool, str, Dict[str, Any]]:
        target_app = self.parameters.get("target_app", "")
        if not self.resolved_path:
            valid, msg = self.validate()
            if not valid:
                return False, msg, {}
        
        success, message = self.executor.execute_app(self.resolved_path)
        if success:
            msg = f"{target_app.title()} was opened/prepared for creating a new file. The document itself was not created."
            return True, msg, {"target_app": target_app, "app_path": self.resolved_path}
        return False, f"Error preparing {target_app}: {message}", {}

    def get_expected_state(self) -> ExpectedState:
        target_app = self.parameters.get("target_app", "")
        app_closer = AppCloser()
        proc_name = app_closer.resolve_app_name_to_process(target_app)
        return ExpectedState(
            process_name=proc_name,
            expect_process_running=True,
            is_intermediate=True, # PARTIAL status marker
            description=f"Application '{target_app}' opened for preparation. Document creation incomplete."
        )

    def observe(self) -> Tuple[bool, str]:
        target_app = self.parameters.get("target_app", "")
        return True, f"Basic observation: Application '{target_app}' prepared for document creation."

    def rollback(self) -> Tuple[bool, str]:
        return False, "Rollback is not supported for document preparation."
