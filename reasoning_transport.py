"""
ARC Reasoning Transport Component - Milestone 2B.2
Defines the transport abstraction, transport exceptions, and deterministic MockTransport.
Provides a decoupled communication interface for external reasoning providers with zero network dependency.
"""

from abc import ABC, abstractmethod
import copy
from typing import Dict, Any, List, Optional


class TransportError(Exception):
    """Base exception for reasoning transport and provider failures."""
    pass


class TransportTimeoutError(TransportError):
    """Raised when transport times out waiting for provider response."""
    pass


class ReasoningTransport(ABC):
    """Abstract transport interface for sending reasoning requests to a provider."""

    @abstractmethod
    def send(self, payload: Dict[str, Any]) -> str:
        """
        Send a constructed request payload to the reasoning provider.

        Args:
            payload: Serializable dictionary containing prompt and context.

        Returns:
            Raw response text from the provider (e.g., JSON string).

        Raises:
            TransportTimeoutError: If the request exceeds the timeout threshold.
            TransportError: If network, transport, or provider communication failure occurs.
        """
        pass


class MockTransport(ReasoningTransport):
    """
    Deterministic, controllable mock transport for testing reasoning components offline.
    Records immutable-in-practice snapshots of all submitted payloads.
    """

    def __init__(
        self,
        default_response: Optional[str] = None,
        responses: Optional[List[str]] = None,
        error_to_raise: Optional[Exception] = None
    ):
        self.default_response = default_response or ""
        self.responses = list(responses) if responses is not None else []
        self.error_to_raise = error_to_raise
        self.recorded_payloads: List[Dict[str, Any]] = []

    def send(self, payload: Dict[str, Any]) -> str:
        """
        Record an immutable snapshot of payload and return configured response or raise error.
        """
        # Record an immutable snapshot via deep copy to prevent mutation leakage
        self.recorded_payloads.append(copy.deepcopy(payload))

        if self.error_to_raise is not None:
            raise self.error_to_raise

        if self.responses:
            return self.responses.pop(0)

        return self.default_response

    def reset(self):
        """Clear recorded payloads and queued responses"""
        self.recorded_payloads.clear()
        self.responses.clear()
        self.error_to_raise = None
