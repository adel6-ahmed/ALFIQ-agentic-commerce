"""The documented, deterministic join of the two relevance signals.

No model-generated decimal ever enters this file. The model returns a
*category* (`match_level`); the numeric weight of that category lives here, in
code, under version control, and is published in the README and in every output
under ``meta.match_level_weights``.

    combined = W_LEX * lexical + W_LLM * weight(match_level)

with one exception: a candidate the model failed to score keeps its
deterministic lexical score (``combined = lexical``) and is marked
``unscored``. It is never dropped -- losing a candidate the optimiser might need
is the exact failure this design exists to prevent.

``lexical``, ``llm_level`` and ``combined`` are all exposed separately in the
output so nothing is hidden inside one number.
"""

from __future__ import annotations

from .config import (
    COMBINED_LEXICAL_WEIGHT,
    COMBINED_LLM_WEIGHT,
    MATCH_LEVEL_WEIGHTS,
    OFFLINE_LEVEL_THRESHOLDS,
)
from .models import MatchLevel


def level_weight(level: MatchLevel) -> float | None:
    """Weight of a semantic level, or ``None`` for ``unscored``."""
    return MATCH_LEVEL_WEIGHTS.get(level)


def combine(lexical: float, level: MatchLevel) -> float:
    """The single place where the two signals meet."""
    weight = level_weight(level)
    if weight is None:  # unscored -> deterministic score stands alone
        return round(lexical, 4)
    return round(COMBINED_LEXICAL_WEIGHT * lexical + COMBINED_LLM_WEIGHT * weight, 4)


def level_from_lexical(lexical: float) -> MatchLevel:
    """Offline derivation of ``match_level`` from the deterministic score.

    Both paths therefore produce the same shape of input for the same optimiser
    and the same tests; only the *source* of ``match_level`` differs.
    """
    for threshold, level in OFFLINE_LEVEL_THRESHOLDS:
        if lexical >= threshold:
            return level  # type: ignore[return-value]
    return "irrelevant"
