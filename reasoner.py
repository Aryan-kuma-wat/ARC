"""
ARC Reasoning Layer Component - Milestone 2A
Abstract base class and deterministic MockReasoner test harness.
"""

from abc import ABC, abstractmethod
from typing import Optional, List
from models import ReasoningRequest, ReasoningProposal, ProposalStatus, Intent


class BaseReasoner(ABC):
    """Abstract interface for ARC reasoning components"""

    @abstractmethod
    def propose(self, request: ReasoningRequest) -> ReasoningProposal:
        """
        Generate a reasoning proposal from a request payload.

        Args:
            request: ReasoningRequest containing raw_command and context

        Returns:
            ReasoningProposal containing proposal status and proposed intents
        """
        pass


class MockReasoner(BaseReasoner):
    """Deterministic test harness reasoner mapping test requests to structured proposals"""

    def propose(self, request: ReasoningRequest) -> ReasoningProposal:
        if not request or not request.raw_command:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message="Empty or invalid request provided to Reasoner."
            )

        cmd = request.raw_command.strip().lower()

        # Predefined test mappings
        if cmd in ["prepare dev environment", "setup workspace", "prepare project for demonstration"]:
            intents = [
                Intent(
                    goal="OPEN_APP",
                    entities={"target_app": "notepad", "target": "notepad"},
                    raw_command="open notepad"
                ),
                Intent(
                    goal="OPEN_APP",
                    entities={"target_app": "calc", "target": "calc"},
                    raw_command="open calc"
                )
            ]
            return ReasoningProposal(
                status=ProposalStatus.PROPOSED,
                proposed_intents=intents,
                reasoning_summary="Decomposed project setup goal into app launch intents."
            )

        if cmd in ["open file", "open document"]:
            return ReasoningProposal(
                status=ProposalStatus.CLARIFICATION_REQUIRED,
                clarification_message="Which file would you like to open? Please specify the file name or path."
            )

        if cmd in ["fly drone", "drive car", "cook dinner"]:
            return ReasoningProposal(
                status=ProposalStatus.UNSUPPORTED,
                clarification_message="ARC does not support the requested capability."
            )

        if cmd in ["invalid request", "malformed payload"]:
            return ReasoningProposal(
                status=ProposalStatus.INVALID,
                clarification_message="Invalid or malformed request proposal."
            )

        # Default fallback for unmapped abstract commands
        return ReasoningProposal(
            status=ProposalStatus.UNSUPPORTED,
            clarification_message=f"I didn't understand '{request.raw_command}'. Try 'open [app/file/website]' or type 'exit' to quit."
        )
