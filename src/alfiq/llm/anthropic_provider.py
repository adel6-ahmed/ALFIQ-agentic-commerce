"""The real LLM provider: Anthropic Messages API over plain HTTP.

Deliberately thin. The pipeline only ever sees :class:`LLMProvider`, so swapping
in another vendor means adding a sibling module, not touching the agent.

Reliability (§6.8): a hard timeout on every call, exponential backoff with
jitter, and a cap on **transport** retries -- a counter that is never mixed with
the semantic repair budget.

The model id comes from ``ALFIQ_LLM_MODEL`` so a retired model can be swapped
without a code change. No claim is made here about pricing or free tiers.
"""

from __future__ import annotations

import os
import random
import time

from ..config import (
    DEFAULT_LLM_MODEL,
    LLM_TIMEOUT_SECONDS,
    MAX_TRANSPORT_RETRIES,
    RETRY_BASE_DELAY,
    RETRY_MAX_DELAY,
)
from .base import LLMError, LLMResponse, LLMUnavailable

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
#: Status codes worth retrying: rate limit, overload, transient server errors.
_RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}


class RealLLMProvider:
    """Genuine external model behind the provider-neutral interface."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        *,
        timeout: float = LLM_TIMEOUT_SECONDS,
        max_transport_retries: int = MAX_TRANSPORT_RETRIES,
        sleep=time.sleep,
    ) -> None:
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY") or ""
        self.model = model or DEFAULT_LLM_MODEL
        self.timeout = timeout
        self.max_transport_retries = max_transport_retries
        self._sleep = sleep
        self.label = f"llm:{self.model}"

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def complete(self, system: str, user: str, *, max_tokens: int = 2000) -> LLMResponse:
        if not self.api_key:
            raise LLMUnavailable(
                "ANTHROPIC_API_KEY is not set. Run `make demo-offline` for the "
                "credential-free path, or copy .env.example to .env."
            )
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise LLMUnavailable("httpx is not installed") from exc

        payload = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": 0,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        headers = {
            "x-api-key": self.api_key,  # never logged; see logging_utils._redact
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }

        retries = 0
        last_error: Exception | None = None
        while retries <= self.max_transport_retries:
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.post(API_URL, json=payload, headers=headers)
                if resp.status_code in _RETRYABLE_STATUS:
                    raise LLMError(f"retryable status {resp.status_code}")
                if resp.status_code >= 400:
                    raise LLMError(f"provider returned {resp.status_code}: {resp.text[:200]}")
                body = resp.json()
                text = "".join(
                    block.get("text", "")
                    for block in body.get("content", [])
                    if block.get("type") == "text"
                )
                return LLMResponse(
                    text=text,
                    model=body.get("model", self.model),
                    request_id=resp.headers.get("request-id"),
                    transport_retries=retries,
                )
            except Exception as exc:  # transport or retryable status
                last_error = exc
                if retries >= self.max_transport_retries:
                    break
                delay = min(RETRY_MAX_DELAY, RETRY_BASE_DELAY * (2**retries))
                self._sleep(delay * (0.5 + random.random() / 2))  # jitter
                retries += 1
        raise LLMError(f"provider failed after {retries} transport retries: {last_error}")
