"""LLM provider sub-kit: any OpenAI-style service by its settings, a second one when the first cannot answer, and a stand-in for tests."""

from .code import (
    Completion,
    DeterministicStubProvider,
    FallbackProvider,
    KimiProvider,
    LLMAnswerError,
    LLMConfigurationError,
    LLMInputError,
    LLMProvider,
    LLMServiceError,
    LLMUnavailable,
    OpenAIProvider,
    OpenAIStyleProvider,
    get_provider,
)

__all__ = [
    "Completion",
    "DeterministicStubProvider",
    "FallbackProvider",
    "KimiProvider",
    "LLMAnswerError",
    "LLMConfigurationError",
    "LLMInputError",
    "LLMProvider",
    "LLMServiceError",
    "LLMUnavailable",
    "OpenAIProvider",
    "OpenAIStyleProvider",
    "get_provider",
]
