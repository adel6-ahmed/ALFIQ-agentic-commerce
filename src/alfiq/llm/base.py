"""Provider-neutral LLM interface.

Three components live under this package and are never conflated:

===============================  ============================  ================
component                        purpose                       metadata label
===============================  ============================  ================
``RealLLMProvider``              genuine external model        ``llm:<model>``
``OfflineRecommendationStrategy``credential-free scorer        ``offline_heuristic``
``FakeLLMProvider``              test double, tests only       ``fake``
===============================  ============================  ================

None of them may contain a hard-coded product id, a query-specific branch, or a
prewritten answer for the official queries. ``tests/test_no_hardcoded_answers.py``
asserts this against the source files.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..config import PROMPTS_DIR


class LLMError(RuntimeError):
    """Any provider failure the pipeline is expected to absorb."""


class LLMUnavailable(LLMError):
    """Credentials missing or the endpoint could not be reached at all."""


@dataclass
class LLMResponse:
    text: str
    model: str | None = None
    request_id: str | None = None
    transport_retries: int = 0


class LLMProvider(Protocol):
    """The only surface the pipeline may use to reach a model."""

    label: str
    model: str | None

    def complete(self, system: str, user: str, *, max_tokens: int = 2000) -> LLMResponse:
        ...


# ------------------------------------------------------------------- prompts
@dataclass
class PromptTemplate:
    """A prompt loaded from ``prompts/``. Prompts are files, never f-strings."""

    name: str
    system: str
    user: str

    def render(self, **values: str) -> tuple[str, str]:
        system, user = self.system, self.user
        for key, value in values.items():
            token = "{{" + key + "}}"
            system = system.replace(token, value)
            user = user.replace(token, value)
        return system, user


_SECTION_RE = re.compile(r"^##\s+(SYSTEM|USER)\s*$", re.MULTILINE)


def load_prompt(name: str, directory: Path | None = None) -> PromptTemplate:
    """Load ``prompts/<name>.md`` and split it on its ``## SYSTEM`` / ``## USER``."""
    path = (directory or PROMPTS_DIR) / f"{name}.md"
    text = path.read_text(encoding="utf-8")
    parts = _SECTION_RE.split(text)
    sections: dict[str, str] = {}
    for i in range(1, len(parts) - 1, 2):
        sections[parts[i].upper()] = parts[i + 1].strip()
    if "SYSTEM" not in sections or "USER" not in sections:
        raise ValueError(f"prompt {path} is missing a SYSTEM or USER section")
    return PromptTemplate(name=name, system=sections["SYSTEM"], user=sections["USER"])


# --------------------------------------------------------------- JSON output
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


def extract_json(text: str) -> dict:
    """Parse strict JSON from a model response, tolerating a markdown fence.

    Anything else raises; the caller degrades to deterministic scores rather
    than guessing at malformed output.
    """
    cleaned = _FENCE_RE.sub("", text or "").strip()
    if not cleaned:
        raise LLMError("empty model response")
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("model response contained no JSON object")
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(f"model response was not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("model response JSON was not an object")
    return parsed


@dataclass
class CallStats:
    """Counters the run metadata reports. Kept strictly separate."""

    llm_calls: int = 0
    transport_retries: int = 0
    repair_attempts: int = 0
    repairs: list[str] = field(default_factory=list)
