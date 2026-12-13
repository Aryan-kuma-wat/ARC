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
        
        # Check if command contains any connectors
        has_connector = False
        norm_lower = normalized.lower()
        for connector in ChainParser.CONNECTORS:
            if f" {connector} " in norm_lower or f",{connector} " in norm_lower or f", {connector} " in norm_lower:
                has_connector = True
                break
        
        # If no connector found, return single action
        if not has_connector:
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
        # Start with the full command
        result = [command]
        
        # Process each connector (longer phrases first)
        for connector in ChainParser.CONNECTORS:
            new_result = []
            
            for segment in result:
                # Split each segment by the current connector (case-insensitive)
                # Supports optional comma and whitespace before connector
                parts = re.split(
                    rf"(?:,\s*|\s+){re.escape(connector)}\s+",
                    segment,
                    flags=re.IGNORECASE
                )
                new_result.extend(parts)
            
            result = new_result
        
        return result
    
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
        
        normalized = command.lower()
        
        for connector in ChainParser.CONNECTORS:
            if f" {connector} " in normalized or f",{connector} " in normalized or f", {connector} " in normalized:
                return True
        
        return False
