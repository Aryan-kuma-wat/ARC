"""
Command Chain Parser for ARC
Splits multi-step commands into sequential actions
"""

import re
from typing import List


class ChainParser:
    """Parse multi-step commands into sequential actions"""
    
    # Chain connectors in priority order (longer phrases first to avoid partial matches)
    CONNECTORS = [
        "and then",
        "after that",
        "then",
        "and"
    ]
    
    @staticmethod
    def parse_chain(command: str) -> List[str]:
        """
        Split command into list of sequential actions
        
        Args:
            command: User input (may contain multiple steps)
        
        Returns:
            List of individual action strings in execution order
        
        Examples:
            "open word and create new file" → ["open word", "create new file"]
            "open chrome then youtube" → ["open chrome", "youtube"]
            "open downloads and open screenshots" → ["open downloads", "open screenshots"]
        """
        if not command or not command.strip():
            return []
        
        # Normalize the command
        normalized = command.strip()
        
        # If no connector found, return single action
        if not ChainParser.is_chained_command(normalized):
            return [normalized]
        
        # Split by connectors (case-insensitive)
        actions = ChainParser._split_by_connectors(normalized)
        
        # Clean and filter actions
        actions = [action.strip() for action in actions if action.strip()]
        
        return actions
    
    @staticmethod
    def _split_by_connectors(command: str) -> List[str]:
        """
        Split command by all connectors in priority order
        
        Args:
            command: Command string to split
        
        Returns:
            List of action strings
        """
        # Start with the full command. Connectors are looked for in a copy whose quoted text is masked.
        result = [(command, ChainParser._mask_quoted(command))]
        
        # Process each connector (longer phrases first)
        for connector in ChainParser.CONNECTORS:
            new_result = []
            
            for segment, masked in result:
                # Split each segment by the current connector (case-insensitive)
                # Supports optional comma and whitespace before connector
                start = 0
                for m in re.finditer(rf"(?:,\s*|\s+){re.escape(connector)}\s+", masked, flags=re.IGNORECASE):
                    new_result.append((segment[start:m.start()], masked[start:m.start()]))
                    start = m.end()
                new_result.append((segment[start:], masked[start:]))
            
            result = new_result
        
        return [segment for segment, _masked in result]

    @staticmethod
    def _mask_quoted(command: str) -> str:
        """
        Same length, with text inside double quotes replaced, so "and" in a quoted name or search text is not a
        connector. Unbalanced quotes are left alone; the malformed-command checks reject them.
        """
        if command.count('"') % 2:
            return command
        return re.sub(r'"[^"]*"', lambda m: "x" * len(m.group()), command)
    
    @staticmethod
    def is_chained_command(command: str) -> bool:
        """
        Check if command contains chain connectors
        
        Args:
            command: User input string
        
        Returns:
            True if command has chain connectors, False otherwise
        """
        if not command:
            return False
        
        normalized = ChainParser._mask_quoted(command).lower()
        
        for connector in ChainParser.CONNECTORS:
            if f" {connector} " in normalized or f",{connector} " in normalized or f", {connector} " in normalized:
                return True
        
        return False
