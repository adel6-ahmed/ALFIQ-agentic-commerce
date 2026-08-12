"""Typed contracts between pipeline stages (Pydantic v2).

Two families live here:

* the **internal** :class:`Product` -- the agent-ready, WMS/ERP-suitable record
  that carries both the raw source value and the cleaned value for every field
  that needed normalising, plus an explicit defect list;
* the **public** :class:`RecommendationResponse` -- the JSON contract of §14.

The public response deliberately exposes exactly one canonical ``price`` object
per recommendation. Flat ``price_min`` / ``price_max`` fields exist only on the
internal model and in the normalised CSV, so the two representations cannot
drift apart.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

StockState = Literal["IN_STOCK", "OUT_OF_STOCK", "UNKNOWN"]
ReviewCountState = Literal["known", "zero", "unknown"]
MatchLevel = Literal["strong_match", "possible_match", "weak_match", "irrelevant", "unscored"]
MatchStatus = Literal["exact_match", "partial_match", "no_match", "clarification_required"]
FulfillmentStatus = Literal["fulfilled", "partially_fulfilled", "no_explicit_target", "empty"]
BudgetPolicy = Literal["optimistic_disclosed", "conservative"]
BudgetInterpretation = Literal["total_for_all_items", "per_item", "both", "not_applicable"]
Provenance = Literal["explicit_in_text", "inferred"]
SumBasis = Literal["exact_total", "range_total"]


# ============================================================ internal model
class Product(BaseModel):
    """Normalised catalog record: the structure an agent (or a WMS/ERP) consumes."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    name_raw: str
    url: str

    price_raw: str | float | int | None
    price_min: float | None
    price_max: float | None
    price_is_range: bool
    currency: str

    stock: StockState
    stock_raw: str | None

    category_raw: str | None
    category_canonical: str | None
    category_inferred: str | None

    rating: float | None
    rating_raw: str | float | int | None
    review_count: int | None
    review_count_state: ReviewCountState
    rating_confidence: float | None

    source: str = "snapshot"
    defects: list[str] = Field(default_factory=list)

    @property
    def effective_category(self) -> str | None:
        return self.category_canonical or self.category_inferred

    def search_text(self) -> str:
        parts = [self.name, self.category_canonical or "", self.category_inferred or ""]
        return " ".join(p for p in parts if p)


# ============================================================= intent models
class PerProductConstraints(BaseModel):
    max_price_per_item_usd: float | None = None
    requires_in_stock: bool = False
    mandatory_category: str | None = None


class BasketConstraints(BaseModel):
    budget_amount_raw: float | None = None
    budget_currency_raw: str | None = None
    total_budget_usd: float | None = None
    budget_interpretation: BudgetInterpretation = "not_applicable"


class HardConstraints(BaseModel):
    per_product: PerProductConstraints = Field(default_factory=PerProductConstraints)
    basket: BasketConstraints = Field(default_factory=BasketConstraints)


class SoftPreferences(BaseModel):
    buyer_context: str | None = None
    occasion: str | None = None
    category_hints: list[str] = Field(default_factory=list)
    rating_preference: bool = False


class ParsedIntent(BaseModel):
    hard_constraints: HardConstraints = Field(default_factory=HardConstraints)
    soft_preferences: SoftPreferences = Field(default_factory=SoftPreferences)
    provenance: dict[str, Provenance] = Field(default_factory=dict)


class UserIntent(BaseModel):
    """Everything the system believes about the request, with provenance.

    Only conditions the user stated explicitly may be hard; an inferred
    preference never silently becomes a hard filter.
    """

    raw: str
    language: str
    parsed: ParsedIntent = Field(default_factory=ParsedIntent)
    requested_item_count: int | None = None
    resolved_assumptions: list[str] = Field(default_factory=list)
    intent_source: Literal["deterministic", "deterministic+llm"] = "deterministic"
    unsupported_currency: str | None = None
    #: Concept ids recognised in the request; drives deterministic scoring.
    concepts: dict[str, list[str]] = Field(default_factory=dict)
    unresolved_tokens: list[str] = Field(default_factory=list)
    low_confidence: bool = False

    @property
    def per_product(self) -> PerProductConstraints:
        return self.parsed.hard_constraints.per_product

    @property
    def basket(self) -> BasketConstraints:
        return self.parsed.hard_constraints.basket


# ============================================================= scoring models
class Assessment(BaseModel):
    """One semantic assessment, from the LLM or the offline strategy."""

    id: str
    match_level: MatchLevel
    evidence_tags: list[str] = Field(default_factory=list)
    basis: str | None = None
    caveats: list[str] = Field(default_factory=list)

    @field_validator("evidence_tags", "caveats", mode="before")
    @classmethod
    def _none_to_empty(cls, v):
        return v or []


class ScoredCandidate(BaseModel):
    """A shortlist product with its deterministic and semantic scores joined."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    product: Product
    lexical: float
    llm_level: MatchLevel
    combined: float
    evidence_tags: list[str] = Field(default_factory=list)
    basis: str | None = None
    caveats: list[str] = Field(default_factory=list)
    matched_on: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)


# ============================================================== public output
class PriceView(BaseModel):
    """The single canonical price representation in the public contract."""

    min: float
    max: float | None
    is_range: bool
    currency: str
    display: str


class RelevanceView(BaseModel):
    lexical: float
    llm_level: MatchLevel
    combined: float


class EvidenceView(BaseModel):
    matched_on: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)


class Recommendation(BaseModel):
    rank: int
    id: str
    name: str
    url: str
    price: PriceView
    stock: StockState
    category_canonical: str | None
    category_inferred: str | None
    rating: float | None
    review_count: int | None
    review_count_state: ReviewCountState
    rating_confidence: float | None
    relevance: RelevanceView
    reason: str
    evidence: EvidenceView = Field(default_factory=EvidenceView)
    data_caveats: list[str] = Field(default_factory=list)


class FallbackAlternative(BaseModel):
    id: str
    name: str
    url: str
    price: dict[str, str]
    why_not_recommended: str


class PerItemCheck(BaseModel):
    applicable: bool
    cap_usd: float | None = None
    all_items_within_cap: bool | None = None


class BasketTotalCheck(BaseModel):
    applicable: bool
    limit_usd: float | None = None
    within_total_budget: bool | None = None


class BudgetCheck(BaseModel):
    applicable: bool
    not_applicable_reason: Literal["no_budget_stated", "unsupported_currency"] | None = None
    sum_basis: SumBasis
    min_possible_total: float
    max_possible_total: float
    policy_applied: BudgetPolicy | None = None
    per_item_check: PerItemCheck
    basket_total_check: BasketTotalCheck


class Fulfillment(BaseModel):
    requested_item_count: int | None
    effective_max_results: int
    delivered_item_count: int
    status: FulfillmentStatus


class FxInfo(BaseModel):
    rate: float | None = None
    source: str | None = None
    as_of: str | None = None


class RunMeta(BaseModel):
    #: "snapshot" for every graded run, "live" when the optional live source was
    #: used. Never claims snapshot provenance for live rows.
    catalog_source: str = "snapshot"
    #: Present only when the live source was requested; records whether it
    #: succeeded or why the run degraded to the snapshot.
    live_status: str | None = None
    snapshot_date: str | None = None
    #: Only populated for snapshot runs; a checksum of the frozen file says
    #: nothing about live rows.
    snapshot_sha256: str | None = None
    catalog_currency: str = "USD"
    products_considered: int = 0
    shortlist_size: int = 0
    assessments_received: int = 0
    unscored_candidates: list[str] = Field(default_factory=list)
    match_level_weights: dict[str, float] = Field(default_factory=dict)
    assembly_strategy: Literal["exhaustive", "greedy", "none"] = "none"
    combinations_evaluated: int = 0
    provider: str
    model: str | None = None
    fallback_triggered: bool = False
    llm_calls: int = 0
    transport_retries: int = 0
    repair_attempts: int = 0
    repairs: list[str] = Field(default_factory=list)
    fx: FxInfo = Field(default_factory=FxInfo)
    latency_ms: int = 0
    data_quality_flags: list[str] = Field(default_factory=list)
    #: System policies. Never assumptions about what the user meant.
    policies: dict[str, object] = Field(default_factory=dict)


class ClarificationView(BaseModel):
    required: bool = False
    reason_code: Literal["unsupported_currency"] | None = None
    message: str | None = None


class QueryView(BaseModel):
    raw: str
    language: str
    parsed_intent: ParsedIntent
    resolved_assumptions: list[str] = Field(default_factory=list)
    intent_source: Literal["deterministic", "deterministic+llm"]


class RecommendationResponse(BaseModel):
    """The exported JSON contract (§14)."""

    run_id: str
    timestamp: str
    match_status: MatchStatus
    partial_reason: list[str] = Field(default_factory=list)
    clarification: ClarificationView = Field(default_factory=ClarificationView)
    query: QueryView
    fulfillment: Fulfillment
    budget_policy: BudgetPolicy
    relevance_threshold: float
    recommendations: list[Recommendation] = Field(default_factory=list)
    fallback_alternatives: list[FallbackAlternative] = Field(default_factory=list)
    budget_check: BudgetCheck
    meta: RunMeta
