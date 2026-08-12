"""Test double. Used **only inside tests** and labelled ``fake`` so it can never
be mistaken for a real result in a shipped output file.

It holds no knowledge of the catalog and no query-specific behaviour: every test
configures the exact responses it wants, which is what makes the failure paths
(malformed JSON, missing / duplicate / unknown assessments, ungrounded reasons,
transport errors, repair) testable without a network.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from .base import LLMError, LLMResponse


class FakeLLMProvider:
    """Returns pre-programmed responses in order.

    ``responses`` may contain:
      * ``str``  -- returned verbatim as the model's text
      * ``dict`` -- serialised to JSON and returned
      * ``Exception`` instance -- raised (to exercise transport failure paths)
      * ``callable(system, user) -> str`` -- computed per call
    """

    label = "fake"

    def __init__(self, responses: Sequence[object] | None = None, model: str = "fake-model"):
        self.responses: list[object] = list(responses or [])
        self.model = model
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, *, max_tokens: int = 2000) -> LLMResponse:
        self.calls.append((system, user))
        if not self.responses:
            raise LLMError("FakeLLMProvider exhausted: no response configured for this call")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, Callable):  # type: ignore[arg-type]
            item = item(system, user)
        if isinstance(item, (dict, list)):
            item = json.dumps(item)
        return LLMResponse(text=str(item), model=self.model, transport_retries=0)

    @property
    def call_count(self) -> int:
        return len(self.calls)

    @property
    def last_user_prompt(self) -> str:
        return self.calls[-1][1] if self.calls else ""
