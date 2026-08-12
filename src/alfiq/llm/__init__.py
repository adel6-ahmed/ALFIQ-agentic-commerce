"""Provider and scoring-strategy implementations (see :mod:`alfiq.llm.base`)."""

from .base import (
    CallStats,
    LLMError,
    LLMProvider,
    LLMResponse,
    LLMUnavailable,
    PromptTemplate,
    extract_json,
    load_prompt,
)
from .fake import FakeLLMProvider
from .strategies import (
    LLMScoringStrategy,
    OfflineRecommendationStrategy,
    ScoringOutcome,
    candidate_payload,
)

__all__ = [
    "CallStats",
    "FakeLLMProvider",
    "LLMError",
    "LLMProvider",
    "LLMResponse",
    "LLMScoringStrategy",
    "LLMUnavailable",
    "OfflineRecommendationStrategy",
    "PromptTemplate",
    "ScoringOutcome",
    "candidate_payload",
    "extract_json",
    "load_prompt",
]
