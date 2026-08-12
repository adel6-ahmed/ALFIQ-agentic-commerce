"""Semantic scoring strategies.

Both strategies return **exactly one assessment per shortlist candidate**, keyed
by catalog id, and both feed the same deterministic optimiser and the same
tests. Only the source of ``match_level`` differs:

* :class:`OfflineRecommendationStrategy` derives it from the lexical score using
  documented thresholds — no credentials, fully reproducible;
* :class:`LLMScoringStrategy` asks a real model in **one** structured call and
  then repairs, discards or backfills whatever the model got wrong.

The model scores every candidate and code chooses. Two individually top-ranked
products can exceed a total budget together while the second and fourth form the
best valid pair, so the optimiser must see the whole scored shortlist (§6.5).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..config import MAX_PRODUCT_TEXT_CHARS, MAX_QUERY_CHARS, MAX_REPAIR_ATTEMPTS
from ..models import Assessment
from ..retrieve import Candidate
from ..scoring import level_from_lexical
from ..textutils import truncate
from .base import CallStats, LLMError, LLMProvider, extract_json, load_prompt

_VALID_LEVELS = {"strong_match", "possible_match", "weak_match", "irrelevant"}


@dataclass
class ScoringOutcome:
    assessments: dict[str, Assessment]
    unscored: list[str] = field(default_factory=list)
    stats: CallStats = field(default_factory=CallStats)
    provider_label: str = "offline_heuristic"
    model: str | None = None
    fallback_triggered: bool = False
    notes: list[str] = field(default_factory=list)


# ============================================================ offline strategy
class OfflineRecommendationStrategy:
    """Credential-free deterministic scorer.

    This is an offline fallback and is labelled as one everywhere it appears.
    It is never presented as an LLM result.
    """

    label = "offline_heuristic"
    model = None

    def score(self, query: str, candidates: list[Candidate]) -> ScoringOutcome:
        assessments = {
            c.product.id: Assessment(
                id=c.product.id,
                match_level=level_from_lexical(c.lexical),
                evidence_tags=list(c.matched_terms)[:6],
                # No `basis`: the offline path has no semantic judgement to add,
                # and every reason is composed by code from catalog facts anyway.
                basis=None,
            )
            for c in candidates
        }
        return ScoringOutcome(
            assessments=assessments,
            provider_label=self.label,
            model=None,
        )


# ================================================================ LLM strategy
def candidate_payload(candidates: list[Candidate]) -> str:
    """Strict, delimited, structured representation of untrusted catalog text.

    Prices, ratings and review counts are deliberately **withheld** from the
    model: it has no legitimate use for them (all arithmetic and all evidence
    claims are deterministic) and withholding them makes a fabricated price
    structurally harder rather than merely forbidden.
    """
    rows = [
        {
            "id": c.product.id,
            "name": truncate(c.product.name, MAX_PRODUCT_TEXT_CHARS),
            "category": c.product.category_canonical or c.product.category_inferred,
            "stock": c.product.stock,
        }
        for c in candidates
    ]
    return json.dumps(rows, ensure_ascii=False, indent=1)


class LLMScoringStrategy:
    """One structured call over the complete shortlist, then repair in code."""

    def __init__(self, provider: LLMProvider, *, max_repair_attempts: int = MAX_REPAIR_ATTEMPTS):
        self.provider = provider
        self.max_repair_attempts = max_repair_attempts
        self.label = getattr(provider, "label", "llm:unknown")
        self.model = getattr(provider, "model", None)

    def score(self, query: str, candidates: list[Candidate]) -> ScoringOutcome:
        stats = CallStats()
        notes: list[str] = []
        wanted = [c.product.id for c in candidates]
        payload = candidate_payload(candidates)

        prompt = load_prompt("shortlist_scoring.v1")
        system, user = prompt.render(
            QUERY=truncate(query, MAX_QUERY_CHARS),
            CANDIDATES=payload,
            N=str(len(candidates)),
        )

        assessments: dict[str, Assessment] = {}
        response = self.provider.complete(system, user, max_tokens=2000)
        stats.llm_calls += 1
        stats.transport_retries += response.transport_retries
        assessments, repairs = self._collect(response.text, wanted, assessments)
        stats.repairs.extend(repairs)

        missing = [pid for pid in wanted if pid not in assessments]
        if missing and self.max_repair_attempts > 0:
            stats.repair_attempts += 1
            try:
                repair_prompt = load_prompt("scoring_repair.v1")
                r_system, r_user = repair_prompt.render(
                    QUERY=truncate(query, MAX_QUERY_CHARS),
                    CANDIDATES=candidate_payload(
                        [c for c in candidates if c.product.id in set(missing)]
                    ),
                    MISSING_IDS=", ".join(missing),
                )
                repair_response = self.provider.complete(r_system, r_user, max_tokens=1200)
                stats.llm_calls += 1
                stats.transport_retries += repair_response.transport_retries
                assessments, repairs = self._collect(repair_response.text, wanted, assessments)
                stats.repairs.extend(repairs)
                stats.repairs.append(
                    f"repair call requested {len(missing)} missing assessment(s)"
                )
            except LLMError as exc:
                notes.append(f"repair call failed: {exc}")

        unscored = [pid for pid in wanted if pid not in assessments]
        if unscored:
            stats.repairs.append(
                f"{len(unscored)} candidate(s) fell back to deterministic lexical scoring"
            )
        return ScoringOutcome(
            assessments=assessments,
            unscored=unscored,
            stats=stats,
            provider_label=self.label,
            model=self.model,
            notes=notes,
        )

    # ------------------------------------------------------------------ parse
    @staticmethod
    def _collect(
        text: str, wanted: list[str], existing: dict[str, Assessment]
    ) -> tuple[dict[str, Assessment], list[str]]:
        """Validate a raw model response against the shortlist.

        Duplicates keep the first; unknown ids are discarded; both are logged as
        repairs. Missing ids are handled by the caller.
        """
        repairs: list[str] = []
        assessments = dict(existing)
        allowed = set(wanted)
        payload = extract_json(text)
        items = payload.get("assessments")
        if not isinstance(items, list):
            raise LLMError("model response has no 'assessments' array")

        for item in items:
            if not isinstance(item, dict):
                repairs.append("discarded a non-object assessment entry")
                continue
            pid = str(item.get("id", "")).strip()
            level = str(item.get("match_level", "")).strip()
            if pid not in allowed:
                repairs.append(f"discarded unknown id {pid!r} returned by the model")
                continue
            if pid in assessments:
                repairs.append(f"duplicate assessment for {pid}; kept the first")
                continue
            if level not in _VALID_LEVELS:
                repairs.append(f"invalid match_level {level!r} for {pid}; treated as unscored")
                continue
            basis = item.get("basis")
            if level in {"weak_match", "irrelevant"}:
                basis = None  # the schema does not ask for one; never keep it
            assessments[pid] = Assessment(
                id=pid,
                match_level=level,  # type: ignore[arg-type]
                evidence_tags=[str(t) for t in (item.get("evidence_tags") or [])][:6],
                basis=str(basis).strip() if basis else None,
                caveats=[str(c) for c in (item.get("caveats") or [])][:4],
            )
        return assessments, repairs
