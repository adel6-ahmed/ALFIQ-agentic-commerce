"""Deterministic multilingual normalisation over an auditable concept map.

This is not translation and not an LLM. It loads ``data/lexicon_tr_en.yaml``
and resolves free text (Turkish or English) into a set of domain concepts using
Turkish-aware casefolding plus longest-prefix / fuzzy comparison.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from .config import LEXICON_PATH
from .textutils import ascii_fold, is_turkish_infinitive, ngrams, surface_matches, tokenize


@dataclass(frozen=True)
class Concept:
    """One entry of the concept map."""

    id: str
    kind: str
    tr: tuple[str, ...]
    en: tuple[str, ...]
    categories: tuple[str, ...] = ()

    @property
    def surfaces(self) -> tuple[str, ...]:
        return self.tr + self.en


@dataclass
class ConceptHit:
    """A concept recognised in a piece of text, with the span that triggered it."""

    concept: Concept
    matched_surface: str
    source_span: str

    @property
    def id(self) -> str:
        return self.concept.id

    @property
    def kind(self) -> str:
        return self.concept.kind


@dataclass
class TextAnalysis:
    """Result of running :meth:`Lexicon.analyze` over a piece of free text."""

    tokens: list[str] = field(default_factory=list)
    content_tokens: list[str] = field(default_factory=list)
    hits: list[ConceptHit] = field(default_factory=list)
    unresolved_tokens: list[str] = field(default_factory=list)

    def by_kind(self, *kinds: str) -> list[ConceptHit]:
        return [h for h in self.hits if h.kind in kinds]

    def concept_ids(self, *kinds: str) -> set[str]:
        pool = self.hits if not kinds else self.by_kind(*kinds)
        return {h.id for h in pool}

    def categories(self) -> set[str]:
        out: set[str] = set()
        for hit in self.hits:
            out.update(hit.concept.categories)
        return out


class Lexicon:
    """Loads and queries the Turkish/English commerce concept map."""

    def __init__(self, path: Path | str = LEXICON_PATH) -> None:
        self.path = Path(path)
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        self.version: int = int(raw.get("version", 0))
        self.concepts: list[Concept] = [
            Concept(
                id=c["id"],
                kind=c["kind"],
                tr=tuple(ascii_fold(str(s)) for s in c.get("tr", [])),
                en=tuple(ascii_fold(str(s)) for s in c.get("en", [])),
                categories=tuple(c.get("categories", [])),
            )
            for c in raw.get("concepts", [])
        ]
        self.raw_concepts: list[dict] = raw.get("concepts", [])
        self.stopwords: set[str] = {
            ascii_fold(str(w))
            for w in list(raw.get("stopwords_tr", [])) + list(raw.get("stopwords_en", []))
        }
        # surface -> concepts, longest surfaces first for greedy phrase matching
        self._by_surface: list[tuple[str, Concept]] = sorted(
            ((s, c) for c in self.concepts for s in c.surfaces),
            key=lambda pair: (-len(pair[0].split()), -len(pair[0]), pair[0]),
        )

    # ------------------------------------------------------------------ query
    def analyze(self, text: str) -> TextAnalysis:
        """Resolve ``text`` into concepts, keeping unresolved content tokens.

        Longer phrases are tried first, so "türk kahvesi" is recognised before the
        bare token "kahve". A phrase does NOT block its own tokens from feeding
        other concepts, because one Turkish word legitimately carries several
        commerce concepts at once ("kahvesi" is both Turkish-coffee and coffee).

        Unresolved content tokens matter: a request naming something the catalog
        simply does not carry ("laptop") must not silently become a generic
        browse. That distinction is what lets the system answer ``no_match``.
        """
        tokens = tokenize(text)
        analysis = TextAnalysis(tokens=tokens)
        consumed: set[int] = set()
        hits: list[ConceptHit] = []
        seen: set[tuple[str, str]] = set()

        for start, end, phrase in ngrams(tokens, max_n=3):
            match = self._match_phrase(phrase)
            if match is None:
                continue
            concept, surface = match
            key = (concept.id, phrase)
            if key not in seen:
                seen.add(key)
                hits.append(ConceptHit(concept=concept, matched_surface=surface, source_span=phrase))
            consumed.update(range(start, end))

        analysis.hits = hits
        matched_tokens = {t for h in hits for t in h.source_span.split()}
        analysis.content_tokens = [
            t
            for t in tokens
            if t not in self.stopwords
            and not t.replace(".", "").replace(",", "").isdigit()
            and not (t not in matched_tokens and is_turkish_infinitive(t))
        ]
        analysis.unresolved_tokens = [
            t for t in analysis.content_tokens if t not in matched_tokens
        ]
        return analysis

    def _match_phrase(self, phrase: str) -> tuple[Concept, str] | None:
        if phrase in self.stopwords:
            return None
        for surface, concept in self._by_surface:
            if surface_matches(surface, phrase):
                return concept, surface
        return None

    # ---------------------------------------------------------------- helpers
    def concept(self, concept_id: str) -> Concept | None:
        for c in self.concepts:
            if c.id == concept_id:
                return c
        return None

    def categories_for(self, concept_ids: set[str]) -> set[str]:
        out: set[str] = set()
        for c in self.concepts:
            if c.id in concept_ids:
                out.update(c.categories)
        return out


@lru_cache(maxsize=4)
def get_lexicon(path: str | None = None) -> Lexicon:
    """Process-wide cached lexicon (the file is read-only at runtime)."""
    return Lexicon(Path(path) if path else LEXICON_PATH)
