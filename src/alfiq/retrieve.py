"""Deterministic retrieval: hard per-product filtering, then lexical scoring.

Why no vector database: the catalog is 40 rows. An embedding index would add
hundreds of megabytes and a second failure mode to a problem that a concept map
plus prefix/fuzzy matching solves exactly, and it would make "runs from a clean
clone with no credentials" false. See the README trade-offs section.

Why a shortlist instead of sending all 40 products to the model: the shortlist
is the products that survived the *hard* constraints, ranked. Sending items that
are already disqualified spends tokens on candidates the optimiser may not pick
anyway, and dilutes the model's attention across irrelevant rows. Twelve rows is
small enough for one cheap structured call and large enough that the
deterministic optimiser still has real combinations to choose between (§9.3).

The scoring formula (published in the README):

    lexical = resolution_ratio x (BASE + (1 - BASE) x weighted_channels)

``resolution_ratio`` is ``UNSATISFIABLE_TERM_PENALTY ** k``, where k counts the
content words the catalog cannot express at all -- neither a known concept nor
any word appearing in a product name or category. It is what allows an honest
``no_match``: in "bana bir laptop öner" and "bakır klavye arıyorum" the head noun
is unsatisfiable, every product is capped below the relevance floor, and the
system says no instead of returning the three least-bad copper products.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import (
    GENERIC_REQUEST_BASE,
    LEXICAL_CHANNEL_WEIGHTS,
    SHORTLIST_SIZE,
    UNSATISFIABLE_TERM_PENALTY,
)
from .lexicon import ConceptHit, Lexicon, TextAnalysis, get_lexicon
from .models import BudgetPolicy, Product, UserIntent
from .pricing import qualifying_price
from .textutils import ascii_fold, ngrams, surface_matches, tokenize

#: Concept kinds consumed by the intent parser; they carry no product meaning
#: and must never contribute to a relevance score.
_PARSER_KINDS = {"stock", "quality", "budget", "count", "generic"}
#: Kinds that behave as soft context in the scorer.
_CONTEXT_KINDS = {"occasion", "recipient", "modifier"}

_INFERRED_CATEGORY_CREDIT = 0.9
_CATEGORY_ONLY_MATCH = 0.85


@dataclass
class ProductIndex:
    """Pre-folded lookup text for one product."""

    product: Product
    name_phrases: set[str]
    category_phrases: set[str]

    @property
    def all_phrases(self) -> set[str]:
        return self.name_phrases | self.category_phrases


def build_index(products: list[Product]) -> list[ProductIndex]:
    out: list[ProductIndex] = []
    for p in products:
        name_tokens = tokenize(p.name)
        cat_text = " ".join(x for x in (p.category_canonical, p.category_inferred) if x)
        cat_tokens = tokenize(cat_text)
        out.append(
            ProductIndex(
                product=p,
                name_phrases={ph for _, _, ph in ngrams(name_tokens, 3)},
                category_phrases={ph for _, _, ph in ngrams(cat_tokens, 3)},
            )
        )
    return out


def catalog_vocabulary(products: list[Product]) -> set[str]:
    vocab: set[str] = set()
    for p in products:
        vocab.update(tokenize(p.name))
        for cat in (p.category_canonical, p.category_inferred):
            if cat:
                vocab.update(tokenize(cat))
    return vocab


def unsatisfiable_terms(analysis: TextAnalysis, vocabulary: set[str]) -> list[str]:
    """Content words the catalog cannot express at all.

    Reported in ``resolved_assumptions`` so a ``no_match`` says *which* word it
    could not serve, rather than leaving the user to guess.
    """
    return [t for t in analysis.unresolved_tokens if t not in vocabulary]


def _phrase_in(surface: str, phrases: set[str]) -> bool:
    if surface in phrases:
        return True
    width = len(surface.split())
    return any(surface_matches(surface, ph) for ph in phrases if len(ph.split()) == width)


@dataclass
class RelevanceResult:
    lexical: float
    matched_on: list[str] = field(default_factory=list)
    matched_terms: list[str] = field(default_factory=list)
    channels: dict[str, float] = field(default_factory=dict)


class LexicalScorer:
    """Turns a parsed request plus a product into one deterministic number."""

    def __init__(self, analysis: TextAnalysis, vocabulary: set[str], lexicon: Lexicon | None = None):
        self.lex = lexicon or get_lexicon()
        self.analysis = analysis
        self.vocabulary = vocabulary

        self.category_hits = [h for h in analysis.hits if h.kind == "category"]
        self.type_hits = [h for h in analysis.hits if h.kind == "product_type"]
        self.context_hits = [h for h in analysis.hits if h.kind in _CONTEXT_KINDS]
        self.wanted_categories = {c for h in self.category_hits for c in h.concept.categories}

        # Expansion set for the continuous overlap channel: the English surface
        # forms of every *meaning-bearing* concept the request resolved to, plus
        # any unresolved content word (so an off-catalog word costs relevance).
        expansion: set[str] = set()
        for hit in analysis.hits:
            if hit.kind in _PARSER_KINDS:
                continue
            expansion.update(s for s in hit.concept.en if s)
        expansion.update(analysis.unresolved_tokens)
        self.expansion = sorted(expansion)

        # A word the request names that resolves to no concept AND appears
        # nowhere in the catalog's own vocabulary is an unsatisfiable
        # requirement, not a weak preference: nothing in this catalog can ever
        # satisfy "klavye". Each such word multiplies the score by a steep
        # documented penalty, which is what makes an honest `no_match` reachable.
        self.unsatisfiable = unsatisfiable_terms(analysis, self.vocabulary)
        self.resolution_ratio = UNSATISFIABLE_TERM_PENALTY ** len(self.unsatisfiable)

    # ------------------------------------------------------------------ score
    def score(self, index: ProductIndex) -> RelevanceResult:
        p = index.product
        matched_on: set[str] = set()
        matched_terms: set[str] = set()
        channels: dict[str, float] = {}

        if self.category_hits:
            value = 0.0
            if p.category_canonical and p.category_canonical in self.wanted_categories:
                value = 1.0
                matched_on.add("category_canonical")
            elif p.category_inferred and p.category_inferred in self.wanted_categories:
                value = _INFERRED_CATEGORY_CREDIT
                matched_on.add("category_inferred")
            if value:
                matched_terms.update(
                    h.id for h in self.category_hits
                    if set(h.concept.categories) & {p.category_canonical, p.category_inferred}
                )
            channels["category"] = value

        if self.type_hits:
            channels["product_type"] = self._concept_channel(
                self.type_hits, index, matched_on, matched_terms
            )
        if self.context_hits:
            channels["occasion"] = self._concept_channel(
                self.context_hits, index, matched_on, matched_terms
            )
        if self.expansion:
            hits = [s for s in self.expansion if _phrase_in(s, index.all_phrases)]
            if hits:
                matched_terms.update(hits)
                matched_on.add("name" if any(_phrase_in(s, index.name_phrases) for s in hits) else "category")
            channels["token_overlap"] = len(hits) / len(self.expansion)

        weights = {k: LEXICAL_CHANNEL_WEIGHTS[k] for k in channels}
        total_w = sum(weights.values())
        weighted = (
            sum(channels[k] * weights[k] for k in channels) / total_w if total_w else 0.0
        )
        lexical = self.resolution_ratio * (
            GENERIC_REQUEST_BASE + (1.0 - GENERIC_REQUEST_BASE) * weighted
        )
        return RelevanceResult(
            lexical=round(min(1.0, max(0.0, lexical)), 4),
            matched_on=sorted(matched_on),
            matched_terms=sorted(matched_terms),
            channels={k: round(v, 4) for k, v in channels.items()},
        )

    def _concept_channel(
        self,
        hits: list[ConceptHit],
        index: ProductIndex,
        matched_on: set[str],
        matched_terms: set[str],
    ) -> float:
        best = 0.0
        for hit in hits:
            for surface in hit.concept.en or hit.concept.surfaces:
                if _phrase_in(surface, index.name_phrases):
                    best = max(best, 1.0)
                    matched_on.add("name")
                    matched_terms.add(hit.id)
                elif _phrase_in(surface, index.category_phrases):
                    best = max(best, _CATEGORY_ONLY_MATCH)
                    matched_on.add("category_canonical")
                    matched_terms.add(hit.id)
        return best


# ============================================================ hard filtering
@dataclass
class Candidate:
    product: Product
    lexical: float
    matched_on: list[str]
    matched_terms: list[str]


@dataclass
class Rejected:
    product: Product
    constraint: str


@dataclass
class RetrievalResult:
    shortlist: list[Candidate]
    rejected: list[Rejected]
    considered: int
    eligible: int
    #: Content words the request used that neither the concept map nor the
    #: catalog vocabulary can satisfy ("laptop"). These are what drive
    #: `resolution_ratio` down and make an honest `no_match` reachable.
    unsatisfiable: list[str] = field(default_factory=list)
    #: Content words the catalog cannot express at all (see `unsatisfiable_terms`).
    unsatisfiable: list[str] = field(default_factory=list)


def apply_hard_constraints(
    products: list[Product], intent: UserIntent, policy: BudgetPolicy
) -> tuple[list[Product], list[Rejected]]:
    """Per-product hard constraints only (§10.1 layer A). Basket rules come later."""
    kept: list[Product] = []
    rejected: list[Rejected] = []
    cap = intent.per_product.max_price_per_item_usd
    for p in products:
        if p.price_min is None:
            rejected.append(Rejected(p, "price unavailable in the catalog record"))
            continue
        if intent.per_product.requires_in_stock and p.stock != "IN_STOCK":
            rejected.append(Rejected(p, f"stock is {p.stock}, request requires IN_STOCK"))
            continue
        mandatory = intent.per_product.mandatory_category
        if mandatory and (p.category_canonical or p.category_inferred) != mandatory:
            rejected.append(Rejected(p, f"category is not the required '{mandatory}'"))
            continue
        if cap is not None:
            price = qualifying_price(p, policy)
            if price is None or price > cap + 1e-9:
                rejected.append(
                    Rejected(p, f"price {price} exceeds the per-item cap of {cap:g} USD")
                )
                continue
        kept.append(p)
    return kept, rejected


def retrieve(
    products: list[Product],
    intent: UserIntent,
    analysis: TextAnalysis,
    policy: BudgetPolicy,
    *,
    shortlist_size: int = SHORTLIST_SIZE,
    lexicon: Lexicon | None = None,
) -> RetrievalResult:
    """Filter, score, and shortlist -- all deterministic, all in code."""
    eligible, rejected = apply_hard_constraints(products, intent, policy)
    scorer = LexicalScorer(analysis, catalog_vocabulary(products), lexicon)
    index = build_index(eligible)

    scored: list[Candidate] = []
    for entry in index:
        result = scorer.score(entry)
        scored.append(
            Candidate(
                product=entry.product,
                lexical=result.lexical,
                matched_on=result.matched_on,
                matched_terms=result.matched_terms,
            )
        )

    # Documented tie-break chain, so "deterministic" survives dict/set ordering.
    scored.sort(
        key=lambda c: (
            -c.lexical,
            -(c.product.rating_confidence or 0.0),
            c.product.price_min or 0.0,
            c.product.id,
        )
    )
    return RetrievalResult(
        shortlist=scored[:shortlist_size],
        rejected=rejected,
        considered=len(products),
        eligible=len(eligible),
        unsatisfiable=list(scorer.unsatisfiable),
    )
