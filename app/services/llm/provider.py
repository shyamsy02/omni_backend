from abc import ABC, abstractmethod
from typing import Any, Dict

class LLMProvider(ABC):
    """Abstract interface for swappable LLM providers."""

    @abstractmethod
    async def triage(self, ticket_subject: str, message_body: str) -> Dict[str, Any]:
        """Categorizes ticket and detects urgency & sentiment."""
        pass

    @abstractmethod
    async def draft_reply(self, ticket_subject: str, conversation_thread: list[str]) -> str:
        """Drafts a helpful agent reply based on conversation history."""
        pass

    @abstractmethod
    async def summarize(self, conversation_thread: list[str]) -> str:
        """Summarizes a long customer conversation thread."""
        pass
