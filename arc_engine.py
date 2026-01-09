"""
ARC Engine - Core Chatbot Logic
Manages state, orchestrates intent parsing, resolution, and execution
"""

import os
import time
from intent_parser import IntentParser
from app_resolver import AppResolver
from file_resolver import FileResolver
from web_resolver import WebResolver
from executor import Executor
from chain_parser import ChainParser


class ArcEngine:
    """Main ARC chatbot engine"""
    
    STATE_INACTIVE = "INACTIVE"
    STATE_ACTIVE = "ACTIVE"
    
    def __init__(self):
        self.state = self.STATE_INACTIVE
        self.intent_parser = IntentParser()
        self.app_resolver = AppResolver()
        self.file_resolver = FileResolver()
        self.web_resolver = WebResolver()
        self.executor = Executor()
    
    def process_command(self, command: str) -> str:
        """
        Process a user command and return response
        
        Args:
            command: User input string (may be chained)
            
        Returns:
            Response message
        """
        # Parse command into action chain
        actions = ChainParser.parse_chain(command)
        
        # Single action (original behavior)
        if len(actions) == 1:
            return self._execute_single_action(actions[0])
        
        # Multi-action chain
        return self._execute_action_chain(actions)
    
    def _execute_single_action(self, command: str) -> str:
        """
        Execute a single action and return response
        
        Args:
            command: Single command string
            
        Returns:
            Response message
        """
        # Parse intent
        intent, entity = self.intent_parser.parse(command)
        
        # Handle activation
        if intent == IntentParser.INTENT_ACTIVATE:
            if self.state == self.STATE_INACTIVE:
                self.state = self.STATE_ACTIVE
                return "ARC online. Awaiting commands."
            else:
                return "ARC is already active."
        
        # Handle exit
        if intent == IntentParser.INTENT_EXIT:
            if self.state == self.STATE_ACTIVE:
                self.state = self.STATE_INACTIVE
                return "Shutting down. Goodbye."
            else:
                return "ARC is not active. Type 'start' to activate."
        
        # Require activation for other commands
        if self.state == self.STATE_INACTIVE:
            return "ARC is offline. Type 'start' to activate."
        
        # Check if user is selecting from a previous list
        if hasattr(self, 'pending_selection') and self.pending_selection:
            # Check if input is a number
            if entity and entity.isdigit():
                return self._handle_selection(int(entity))
        
        # Handle contextual actions (for chaining)
        if intent == IntentParser.INTENT_CREATE_NEW_FILE:
            return self._handle_create_new_file()
        
        if intent == IntentParser.INTENT_NEW_TAB:
            return self._handle_new_tab()
        
        if intent == IntentParser.INTENT_CLOSE:
            return self._handle_close_window()
        
        # Handle different intent types with CORRECT PRIORITY
        if intent == IntentParser.INTENT_OPEN_TARGET:
            # Ambiguous target - try multiple strategies in priority order
            return self._handle_open_target(entity)
        
        if intent == IntentParser.INTENT_OPEN_APP:
            return self._handle_open_app(entity)
        
        if intent == IntentParser.INTENT_OPEN_FILE:
            return self._handle_open_file(entity)
        
        if intent == IntentParser.INTENT_OPEN_WEBSITE:
            return self._handle_open_website(entity)
        
        # Unknown intent
        return "I didn't understand that command. Try 'open [app/file/website]' or type 'exit' to quit."
    
    def _execute_action_chain(self, actions: list) -> str:
        """
        Execute multiple actions sequentially with feedback
        
        Args:
            actions: List of action strings
            
        Returns:
            Final status message
        """
        results = []
        total_actions = len(actions)
        
        for i, action in enumerate(actions, 1):
            # Provide step feedback
            step_msg = f"[Step {i}/{total_actions}] {action}"
            print(step_msg)
            
            # Execute action
            result = self._execute_single_action(action)
            results.append((action, result))
            
            # Check for failures
            if any(keyword in result.lower() for keyword in ["failed", "error", "didn't understand", "not found"]):
                # Partial failure
                return self._format_partial_failure(results, total_actions)
            
            # Small delay between actions for UI stability
            if i < total_actions:
                time.sleep(0.5)
        
        # All actions succeeded
        return self._format_chain_success(results)
    
    def _format_chain_success(self, results: list) -> str:
        """Format successful chain execution message"""
        total = len(results)
        summary = f"\n[SUCCESS] Completed {total} action{'s' if total > 1 else ''} successfully"
        return summary
    
    def _format_partial_failure(self, results: list, total: int) -> str:
        """Format partial chain failure message"""
        completed = len(results) - 1  # Last one failed
        failed_action, failed_msg = results[-1]
        
        summary = f"\n[WARNING] Chain stopped at step {len(results)} of {total}\n"
        summary += f"Completed: {completed} action{'s' if completed != 1 else ''}\n"
        summary += f"Failed: {failed_action}\n"
        summary += f"Reason: {failed_msg}"
        return summary
    
    def _handle_open_target(self, target: str) -> str:
        """
        Handle ambiguous target with priority resolution
        
        Resolution order:
        1. Application/Browser launch (HIGHEST PRIORITY)
        2. Website resolution
        3. Explicit path handling
        4. File/folder name search (LAST RESORT)
        """
        # PRIORITY 1: Check if it's a known application or browser
        # This prevents "open chrome" from searching files
        if self.app_resolver.is_known_app_or_browser(target):
            app_path = self.app_resolver.resolve(target)
            if app_path:
                success, message = self.executor.execute_app(app_path)
                if success:
                    return f"Opening {target}..."
                else:
                    return f"Error opening {target}: {message}"
        
        # PRIORITY 2: Check if it's a website
        if self._looks_like_website(target):
            return self._handle_open_website(target)
        
        # PRIORITY 3: Check if it's an explicit path
        resolved_path = self.file_resolver.resolve(target)
        if resolved_path:
            success, message = self.executor.execute_file(resolved_path)
            if success:
                return f"Opening {target}..."
            else:
                return f"Error opening {target}: {message}"
        
        # PRIORITY 4: Recursive file/folder name search (LAST RESORT)
        # Only runs if target is NOT a known app/browser
        search_results = self.file_resolver.search_by_name(target)
        
        if search_results:
            # Found one or more matches
            if len(search_results) == 1:
                # Single match - open it directly
                path, is_exact, is_folder = search_results[0]
                success, message = self.executor.execute_file(path)
                if success:
                    item_type = "folder" if is_folder else "file"
                    return f"Opening {item_type} '{os.path.basename(path)}'..."
                else:
                    return f"Error opening: {message}"
            else:
                # Multiple matches - ask user to choose
                return self._present_selection(search_results, target)
        
        # PRIORITY 5: Try unknown application (fallback)
        # This handles apps not in the "known" list
        app_path = self.app_resolver.resolve(target)
        if app_path:
            success, message = self.executor.execute_app(app_path)
            if success:
                return f"Opening {target}..."
            else:
                return f"Error opening {target}: {message}"
        
        # Nothing found
        return f"Could not find '{target}' as a file, folder, website, or application."
    
    def _looks_like_website(self, target: str) -> bool:
        """Quick check if target looks like a website"""
        target_lower = target.lower()
        return any([
            target_lower.startswith('http://'),
            target_lower.startswith('https://'),
            target_lower.startswith('www.'),
            '.com' in target_lower,
            '.org' in target_lower,
            '.net' in target_lower,
        ])
    
    def _present_selection(self, results, target: str) -> str:
        """Present numbered selection list to user"""
        self.pending_selection = results
        
        response = f"Found {len(results)} matches for '{target}':\n\n"
        
        for i, (path, is_exact, is_folder) in enumerate(results[:10], 1):  # Limit to 10
            item_type = "[Folder]" if is_folder else "[File]  "
            match_type = "(exact)" if is_exact else "(partial)"
            response += f"  [{i}] {item_type} {path} {match_type}\n"
        
        if len(results) > 10:
            response += f"\n  ... and {len(results) - 10} more matches\n"
        
        response += "\nType the number to open, or type a new command."
        return response
    
    def _handle_selection(self, selection: int) -> str:
        """Handle user's numbered selection"""
        if not hasattr(self, 'pending_selection') or not self.pending_selection:
            return "No active selection. Please search for a file or folder first."
        
        if selection < 1 or selection > len(self.pending_selection):
            return f"Invalid selection. Please choose a number between 1 and {len(self.pending_selection)}."
        
        # Get selected item
        path, is_exact, is_folder = self.pending_selection[selection - 1]
        
        # Clear pending selection
        self.pending_selection = None
        
        # Open the selected item
        success, message = self.executor.execute_file(path)
        
        if success:
            item_type = "folder" if is_folder else "file"
            return f"Opening {item_type} '{os.path.basename(path)}'..."
        else:
            return f"Error opening: {message}"
    
    def _handle_open_app(self, app_name: str) -> str:
        """Handle application opening"""
        # Resolve application
        app_path = self.app_resolver.resolve(app_name)
        
        if not app_path:
            return f"Could not find application '{app_name}'. Make sure it's installed."
        
        # Execute
        success, message = self.executor.execute_app(app_path)
        
        if success:
            return f"Opening {app_name}..."
        else:
            return f"Error opening {app_name}: {message}"
    
    def _handle_open_file(self, path_ref: str) -> str:
        """Handle file/folder opening"""
        # Resolve path
        resolved_path = self.file_resolver.resolve(path_ref)
        
        if not resolved_path:
            return f"Could not find '{path_ref}'. Check the path and try again."
        
        # Execute
        success, message = self.executor.execute_file(resolved_path)
        
        if success:
            return f"Opening {path_ref}..."
        else:
            return f"Error opening {path_ref}: {message}"
    
    def _handle_open_website(self, website_ref: str) -> str:
        """Handle website opening"""
        # Resolve website
        url, brave_path = self.web_resolver.resolve(website_ref)
        
        if not url or not brave_path:
            return "Brave browser not found. Please install Brave to open websites."
        
        # Execute
        success, message = self.executor.execute_website(url, brave_path)
        
        if success:
            return f"Opening {website_ref} in Brave..."
        else:
            return f"Error opening website: {message}"
    
    def _handle_create_new_file(self) -> str:
        """Handle 'create new file' contextual action"""
        try:
            import pyautogui
            pyautogui.hotkey('ctrl', 'n')
            return "Triggered 'New File' (Ctrl+N)"
        except ImportError:
            return "Error: pyautogui not installed. Run: pip install pyautogui"
        except Exception as e:
            return f"Error triggering new file: {str(e)}"
    
    def _handle_new_tab(self) -> str:
        """Handle 'new tab' contextual action"""
        try:
            import pyautogui
            pyautogui.hotkey('ctrl', 't')
            return "Triggered 'New Tab' (Ctrl+T)"
        except ImportError:
            return "Error: pyautogui not installed. Run: pip install pyautogui"
        except Exception as e:
            return f"Error triggering new tab: {str(e)}"
    
    def _handle_close_window(self) -> str:
        """Handle 'close' contextual action"""
        try:
            import pyautogui
            pyautogui.hotkey('alt', 'f4')
            return "Triggered 'Close Window' (Alt+F4)"
        except ImportError:
            return "Error: pyautogui not installed. Run: pip install pyautogui"
        except Exception as e:
            return f"Error triggering close: {str(e)}"
    
    def is_active(self) -> bool:
        """Check if ARC is active"""
        return self.state == self.STATE_ACTIVE
    
    def should_exit(self) -> bool:
        """Check if ARC should exit (after shutdown command)"""
        return self.state == self.STATE_INACTIVE and hasattr(self, '_exit_requested')
    
    def request_exit(self):
        """Mark that exit has been requested"""
        self._exit_requested = True
