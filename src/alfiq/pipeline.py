"""End-to-end orchestration.

    ingest -> normalize/validate -> deterministic filter + lexical score
           -> semantic scoring of the FULL shortlist
           -> deterministic basket assembly -> validation -> export

Division of authority (§6.1): the model interprets language and judges semantic
relevance per candidate. Deterministic code owns product existence, stock, price
eligibility, totals, counts, uniqueness, the relevance floor, final selection,
price display, currency handling, reason composition and schema compliance.
The model never selects the basket and never does price arithmetic.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .assemble import AssemblyResult, assemble
from .config import (
    CATALOG_CURRENCY,
    DEFAULT_BUDGET_POLICY,
    DEFAULT_MAX_RESULTS,
    MATCH_LEVEL_WEIGHTS,
    MAX_FALLBACK_ALTERNATIVES,
    OFFLINE_LEVEL_THRESHOLDS,
    RELEVANCE_FLOOR,
    SHORTLIST_SIZE,
)
from .ingest import Snapshot, SnapshotLoader
from .intent import IntentParser
from .lexicon import get_lexicon
from .llm.base import CallStats, LLMError
from .llm.strategies import (
    LLMScoringStrategy,
    OfflineRecommendationStrategy,
    ScoringOutcome,
)
from .logging_utils import RunLogger, new_run_id
from .models import (
    BasketTotalCheck,
    BudgetCheck,
    BudgetPolicy,
    ClarificationView,
    EvidenceView,
    FallbackAlternative,
    Fulfillment,
    FulfillmentStatus,
    MatchStatus,
    PerItemCheck,
    PriceView,
    Product,
    QueryView,
    Recommendation,
    RecommendationResponse,
    RelevanceView,
    RunMeta,
    ScoredCandidate,
    UserIntent,
)
from .normalize import normalize_catalog
from .pricing import basket_totals, format_price_display, qualifying_price
from .reason import compose_caveats, compose_reason
from .retrieve import Candidate, RetrievalResult, retrieve
from .scoring import combine
from .validate import ValidationReport, validate_response


@dataclass
class Catalog:
    """Normalised catalog plus the snapshot metadata it came from."""

    snapshot: Snapshot
    products: list[Product]
    defect_details: list[dict] = field(default_factory=list)
    #: "snapshot" for every graded run; "live" only when live data was both
    #: requested AND successfully fetched.
    origin: str = "snapshot"
    #: Populated when live enrichment was asked for and did not succeed. The run
    #: continues on the snapshot; the reason is surfaced, never swallowed.
    live_status: str | None = None

    @classmethod
    def load(cls, loader: SnapshotLoader | None = None) -> "Catalog":
        snapshot = (loader or SnapshotLoader()).load()
        products, details = normalize_catalog(snapshot.records, snapshot.currency)
        return cls(snapshot=snapshot, products=products, defect_details=details)

    @classmethod
    def load_live(
        cls, loader: SnapshotLoader | None = None, *, endpoint: str | None = None, **kwargs
    ) -> "Catalog":
        """Opt-in live source, with a guaranteed fall back to the snapshot.

        The snapshot is loaded first and always, so a live failure degrades to a
        fully working run instead of an error. This is the "canlı veri
        değişkenlik gösterdiğinden değerlendirme her koşulda ekteki sabit veri
        üzerinden yapılır" requirement, honoured structurally.
        """
        from .live import PRODUCTS_ENDPOINT, load_live_catalog

        catalog = cls.load(loader)
        result = load_live_catalog(endpoint or PRODUCTS_ENDPOINT, **kwargs)
        if not result.ok:
            catalog.live_status = f"live source unavailable, using snapshot: {result.error}"
            return catalog
        catalog.products = result.products
        catalog.origin = "live"
        catalog.live_status = (
            f"live source ok: {len(result.products)} product(s) from {result.endpoint}"
        )
        return catalog


class Pipeline:
    """One configured run of the agent."""

    def __init__(
        self,
        catalog: Catalog | None = None,
        strategy=None,
        *,
        policy: BudgetPolicy = DEFAULT_BUDGET_POLICY,
        max_results: int = DEFAULT_MAX_RESULTS,
        relevance_floor: float = RELEVANCE_FLOOR,
        shortlist_size: int = SHORTLIST_SIZE,
        logger: RunLogger | None = None,
        fx: tuple[float, str, str] | None = None,
    ) -> None:
        self.catalog = catalog or Catalog.load()
        self.strategy = strategy or OfflineRecommendationStrategy()
        self.policy = policy
        self.max_results = max_results
        self.relevance_floor = relevance_floor
        self.shortlist_size = shortlist_size
        self.logger = logger
        self.fx = fx
        self.lex = get_lexicon()
        self.parser = IntentParser(self.lex)

    # ------------------------------------------------------------------ run
    def run(self, query: str) -> RecommendationResponse:
        started = time.perf_counter()
        run_id = new_run_id()
        log = self.logger or RunLogger(run_id)
        log.info("run_started", query=query, provider=getattr(self.strategy, "label", "?"))

        intent = self.parser.parse(query)
        log.info(
            "intent_parsed",
            language=intent.language,
            requested_count=intent.requested_item_count,
            per_item_cap=intent.per_product.max_price_per_item_usd,
            total_budget=intent.basket.total_budget_usd,
            requires_in_stock=intent.per_product.requires_in_stock,
            mandatory_category=intent.per_product.mandatory_category,
        )

        # ---- unsupported currency: evaluable? (§9.6) -----------------------
        if intent.unsupported_currency and not self._fx_available(intent.unsupported_currency):
            log.warning("clarification_required", reason="unsupported_currency")
            return self._clarification_response(run_id, intent, started)

        analysis = self.lex.analyze(query)
        retrieval = retrieve(
            self.catalog.products,
            intent,
            analysis,
            self.policy,
            shortlist_size=self.shortlist_size,
            lexicon=self.lex,
        )
        log.info(
            "shortlist_built",
            considered=retrieval.considered,
            eligible=retrieval.eligible,
            shortlist=len(retrieval.shortlist),
        )

        if retrieval.unsatisfiable:
            intent.resolved_assumptions.append(
                "The request names "
                + ", ".join(f"'{t}'" for t in retrieval.unsatisfiable)
                + ", which matches no catalog vocabulary; no product can satisfy it and the "
                "relevance score is penalised accordingly."
            )
            log.info("unsatisfiable_terms", terms=retrieval.unsatisfiable)

        outcome, fallback_triggered = self._score(query, retrieval.shortlist, log)
        scored = self._join(retrieval.shortlist, outcome)
        log.info(
            "shortlist_scored",
            provider=outcome.provider_label,
            assessments=len(outcome.assessments),
            unscored=len(outcome.unscored),
        )

        assembly = assemble(
            scored,
            intent,
            self.policy,
            relevance_floor=self.relevance_floor,
            max_results=self.max_results,
        )
        log.info(
            "basket_assembled",
            strategy=assembly.strategy,
            combinations=assembly.combinations_evaluated,
            selected=[c.product.id for c in assembly.selected],
        )

        stats = outcome.stats
        response = self._build_response(
            run_id, intent, retrieval, assembly, outcome, stats, started, fallback_triggered
        )

        report = validate_response(response, self.catalog.products, intent, self.policy,
                                   relevance_floor=self.relevance_floor)
        if not report.ok:
            log.warning("validation_failed", violations=report.summary())
            response, report = self._repair_once(
                run_id, intent, retrieval, assembly, outcome, stats, started,
                fallback_triggered, report, log,
            )
        if not report.ok:
            log.error("validation_failed_after_repair", violations=report.summary())
            raise AssertionError(
                "deterministic validation failed after one bounded repair: "
                + "; ".join(report.summary())
            )

        log.info(
            "run_completed",
            match_status=response.match_status,
            delivered=response.fulfillment.delivered_item_count,
            latency_ms=response.meta.latency_ms,
        )
        return response

    # -------------------------------------------------------------- scoring
    def _score(self, query: str, shortlist: list[Candidate], log: RunLogger):
        if not shortlist:
            return ScoringOutcome(
                assessments={}, provider_label=getattr(self.strategy, "label", "offline_heuristic"),
                model=getattr(self.strategy, "model", None),
            ), False
        try:
            return self.strategy.score(query, shortlist), False
        except LLMError as exc:
            log.warning("llm_unavailable_falling_back", error=str(exc))
            outcome = OfflineRecommendationStrategy().score(query, shortlist)
            outcome.notes.append(f"LLM unavailable, degraded to offline scoring: {exc}")
            outcome.stats.repairs.append("degraded to the offline strategy after a provider failure")
            return outcome, True

    def _join(self, shortlist: list[Candidate], outcome: ScoringOutcome) -> list[ScoredCandidate]:
        joined: list[ScoredCandidate] = []
        for c in shortlist:
            assessment = outcome.assessments.get(c.product.id)
            level = assessment.match_level if assessment else "unscored"
            joined.append(
                ScoredCandidate(
                    product=c.product,
                    lexical=c.lexical,
                    llm_level=level,
                    combined=combine(c.lexical, level),
                    evidence_tags=assessment.evidence_tags if assessment else [],
                    basis=assessment.basis if assessment else None,
                    caveats=assessment.caveats if assessment else [],
                    matched_on=c.matched_on,
                    matched_terms=c.matched_terms,
                )
            )
        return joined

    # ------------------------------------------------------------- assembly
    def _build_response(
        self,
        run_id: str,
        intent: UserIntent,
        retrieval: RetrievalResult,
        assembly: AssemblyResult,
        outcome: ScoringOutcome,
        stats: CallStats,
        started: float,
        fallback_triggered: bool,
    ) -> RecommendationResponse:
        repairs = list(stats.repairs)
        recommendations: list[Recommendation] = []
        for rank, cand in enumerate(assembly.selected, start=1):
            reason, reason_repairs = compose_reason(cand, intent)
            repairs.extend(reason_repairs)
            p = cand.product
            recommendations.append(
                Recommendation(
                    rank=rank,
                    id=p.id,
                    name=p.name,
                    url=p.url,
                    price=PriceView(
                        min=p.price_min or 0.0,
                        max=p.price_max,
                        is_range=p.price_is_range,
                        currency=p.currency,
                        display=format_price_display(p.price_min, p.price_max, p.currency),
                    ),
                    stock=p.stock,
                    category_canonical=p.category_canonical,
                    category_inferred=p.category_inferred,
                    rating=p.rating,
                    review_count=p.review_count,
                    review_count_state=p.review_count_state,
                    rating_confidence=p.rating_confidence,
                    relevance=RelevanceView(
                        lexical=cand.lexical, llm_level=cand.llm_level, combined=cand.combined
                    ),
                    reason=reason,
                    evidence=EvidenceView(
                        matched_on=cand.matched_on,
                        matched_terms=cand.matched_terms or cand.evidence_tags,
                    ),
                    data_caveats=compose_caveats(p, intent, self.policy) + list(cand.caveats),
                )
            )

        products = [c.product for c in assembly.selected]
        totals = basket_totals(products)
        budget_check = self._budget_check(intent, products, totals)
        fulfillment = self._fulfillment(intent, len(recommendations))
        status, partial_reason = self._match_status(intent, assembly, fulfillment, budget_check)

        return RecommendationResponse(
            run_id=run_id,
            timestamp=_now(),
            match_status=status,
            partial_reason=partial_reason,
            clarification=ClarificationView(),
            query=QueryView(
                raw=intent.raw,
                language=intent.language,
                parsed_intent=intent.parsed,
                resolved_assumptions=intent.resolved_assumptions,
                intent_source=intent.intent_source,
            ),
            fulfillment=fulfillment,
            budget_policy=self.policy,
            relevance_threshold=self.relevance_floor,
            recommendations=recommendations,
            fallback_alternatives=self._alternatives(retrieval, assembly, intent),
            budget_check=budget_check,
            meta=self._meta(retrieval, assembly, outcome, stats, repairs, started, fallback_triggered),
        )

    def _repair_once(
        self, run_id, intent, retrieval, assembly, outcome, stats, started, fallback_triggered,
        report: ValidationReport, log: RunLogger,
    ) -> tuple[RecommendationResponse, ValidationReport]:
        """One bounded repair: drop every offending product and re-assemble."""
        offending = {v.product_id for v in report.violations if v.product_id}
        stats.repair_attempts += 1
        if not offending:
            stats.repairs.append(
                "validation reported a basket-level violation; re-assembled without the last item"
            )
            offending = {assembly.selected[-1].product.id} if assembly.selected else set()
        else:
            stats.repairs.append(
                "dropped " + ", ".join(sorted(offending)) + " after deterministic validation"
            )
        log.warning("repair_attempted", dropped=sorted(offending))

        remaining = [c for c in self._join(retrieval.shortlist, outcome) if c.product.id not in offending]
        repaired = assemble(
            remaining, intent, self.policy,
            relevance_floor=self.relevance_floor, max_results=self.max_results,
        )
        response = self._build_response(
            run_id, intent, retrieval, repaired, outcome, stats, started, fallback_triggered
        )
        return response, validate_response(
            response, self.catalog.products, intent, self.policy, relevance_floor=self.relevance_floor
        )

    # ---------------------------------------------------------------- parts
    def _budget_check(self, intent: UserIntent, products: list[Product], totals) -> BudgetCheck:
        cap = intent.per_product.max_price_per_item_usd
        limit = intent.basket.total_budget_usd
        applicable = cap is not None or limit is not None

        per_item = PerItemCheck(applicable=cap is not None, cap_usd=cap)
        if cap is not None:
            per_item.all_items_within_cap = all(
                (qualifying_price(p, self.policy) or 0.0) <= cap + 1e-9 for p in products
            ) if products else None

        basket = BasketTotalCheck(applicable=limit is not None, limit_usd=limit)
        if limit is not None:
            basket.within_total_budget = totals.under(limit, self.policy) if products else None

        return BudgetCheck(
            applicable=applicable,
            not_applicable_reason=None if applicable else "no_budget_stated",
            sum_basis=totals.sum_basis,
            min_possible_total=totals.min_possible_total,
            max_possible_total=totals.max_possible_total,
            policy_applied=self.policy if applicable else None,
            per_item_check=per_item,
            basket_total_check=basket,
        )

    @staticmethod
    def _fulfillment(intent: UserIntent, delivered: int) -> Fulfillment:
        requested = intent.requested_item_count
        status: FulfillmentStatus
        if delivered == 0:
            status = "empty"
        elif requested is None:
            status = "no_explicit_target"
        elif delivered == requested:
            status = "fulfilled"
        else:
            status = "partially_fulfilled"
        return Fulfillment(
            requested_item_count=requested,
            effective_max_results=DEFAULT_MAX_RESULTS,
            delivered_item_count=delivered,
            status=status,
        )

    def _match_status(
        self, intent: UserIntent, assembly: AssemblyResult, fulfillment: Fulfillment,
        budget_check: BudgetCheck,
    ) -> tuple[MatchStatus, list[str]]:
        if fulfillment.delivered_item_count == 0:
            return "no_match", []

        unmet: list[str] = []
        if fulfillment.status == "partially_fulfilled":
            unmet.append(
                f"requested {fulfillment.requested_item_count} products, "
                f"{fulfillment.delivered_item_count} satisfied every hard constraint"
            )
            unmet.extend(assembly.notes)
        if intent.parsed.soft_preferences.rating_preference:
            unrated = [c.product.id for c in assembly.selected if c.product.rating is None]
            if unrated:
                unmet.append(
                    "a well-rated product was requested but "
                    + ", ".join(unrated)
                    + " has no rating in the catalog"
                )
        return ("partial_match", unmet) if unmet else ("exact_match", [])

    def _alternatives(
        self, retrieval: RetrievalResult, assembly: AssemblyResult, intent: UserIntent
    ) -> list[FallbackAlternative]:
        out: list[FallbackAlternative] = []
        seen: set[str] = {c.product.id for c in assembly.selected}

        def add(product: Product, why: str) -> None:
            if product.id in seen or len(out) >= MAX_FALLBACK_ALTERNATIVES:
                return
            seen.add(product.id)
            out.append(
                FallbackAlternative(
                    id=product.id,
                    name=product.name,
                    url=product.url,
                    price={"display": format_price_display(product.price_min, product.price_max, product.currency)},
                    why_not_recommended=why,
                )
            )

        for cand in assembly.runners_up:
            add(cand.product, self._why_not_selected(cand, assembly, intent))
        for exc in assembly.excluded:
            add(exc.candidate.product, exc.reason)
        for rej in retrieval.rejected:
            add(rej.product, rej.constraint)
        return out

    def _why_not_selected(
        self, cand: ScoredCandidate, assembly: AssemblyResult, intent: UserIntent
    ) -> str:
        """A computed, checkable reason -- never a vague 'not selected'.

        Under a total budget this is where the §9.3 point becomes visible: a
        candidate can be individually top-ranked and still be impossible to
        substitute into the winning set without breaking the budget.
        """
        limit = intent.basket.total_budget_usd
        selected = [c.product for c in assembly.selected]
        if limit is not None:
            alone = basket_totals([cand.product])
            if not alone.under(limit, self.policy):
                return (
                    f"its own price alone exceeds the stated total budget of {limit:g} USD "
                    f"under the {self.policy} policy"
                )
            if selected:
                worst = min(selected, key=lambda p: (p.price_min or 0.0))
                swapped = [p for p in selected if p.id != worst.id] + [cand.product]
                if not basket_totals(swapped).under(limit, self.policy):
                    return (
                        "cannot be substituted into the selected set without exceeding the "
                        f"total budget of {limit:g} USD"
                    )
        best = assembly.selected[-1].combined if assembly.selected else None
        if best is not None and cand.combined < best:
            return (
                f"valid candidate; combined relevance {cand.combined:.2f} ranks below the "
                f"selected set ({best:.2f})"
            )
        return (
            "valid candidate; the requested number of products was already met by "
            "higher-ranked items under the documented tie-break chain"
        )

    def _meta(
        self, retrieval: RetrievalResult, assembly: AssemblyResult, outcome: ScoringOutcome,
        stats: CallStats, repairs: list[str], started: float, fallback_triggered: bool,
    ) -> RunMeta:
        snap = self.catalog.snapshot
        return RunMeta(
            # Provenance must describe what was actually searched. A run over
            # live data is NOT a snapshot run, and saying otherwise would be the
            # same false-provenance claim that `outputs/llm/` exists to prevent.
            catalog_source=self.catalog.origin,
            snapshot_date=snap.snapshot_date,
            # The checksum identifies the frozen file; it is meaningless as a
            # description of live rows, so it is reported only for snapshot runs.
            snapshot_sha256=snap.sha256 if self.catalog.origin == "snapshot" else None,
            live_status=self.catalog.live_status,
            catalog_currency=snap.currency,
            products_considered=retrieval.considered,
            shortlist_size=len(retrieval.shortlist),
            assessments_received=len(outcome.assessments),
            unscored_candidates=outcome.unscored,
            match_level_weights=dict(MATCH_LEVEL_WEIGHTS),
            assembly_strategy=assembly.strategy,  # type: ignore[arg-type]
            combinations_evaluated=assembly.combinations_evaluated,
            provider=outcome.provider_label,
            model=outcome.model,
            fallback_triggered=fallback_triggered,
            llm_calls=stats.llm_calls,
            transport_retries=stats.transport_retries,
            repair_attempts=stats.repair_attempts,
            repairs=repairs,
            latency_ms=int((time.perf_counter() - started) * 1000),
            data_quality_flags=sorted({d for p in self.catalog.products for d in p.defects}),
            policies={
                "effective_max_results": self.max_results,
                "relevance_floor": self.relevance_floor,
                "shortlist_size": self.shortlist_size,
                "offline_level_thresholds": [list(t) for t in OFFLINE_LEVEL_THRESHOLDS],
                "tie_break_chain": [
                    "total combined relevance (desc)",
                    "aggregate rating confidence (desc)",
                    "basket total (asc)",
                    "product ids (lexicographic)",
                ],
                # Prompts actually reachable on a run. intent_enrichment.v1 exists
                # in prompts/ but is NOT wired in: the deterministic parser resolved
                # every official and generalisation query without it, and adding an
                # LLM call purely to look more "agentic" is an anti-goal.
                "prompt_versions_used": ["shortlist_scoring.v1", "scoring_repair.v1"],
                "prompts_present_but_unused": ["intent_enrichment.v1"],
            },
        )

    # ------------------------------------------------------------ currency
    def _fx_available(self, currency: str) -> bool:
        return bool(self.fx) and currency != CATALOG_CURRENCY

    def _clarification_response(
        self, run_id: str, intent: UserIntent, started: float
    ) -> RecommendationResponse:
        ccy = intent.unsupported_currency
        message_tr = (
            f"Katalog {CATALOG_CURRENCY} cinsindendir ve bütçeniz {ccy} olarak belirtilmiştir. "
            f"Gerçek bir kur bilgisi olmadan dönüşüm yapılmaz. Lütfen bütçeyi "
            f"{CATALOG_CURRENCY} cinsinden belirtin veya kullanılacak kuru sağlayın."
        )
        message_en = (
            f"The catalog is priced in {CATALOG_CURRENCY} and the budget was given in {ccy}. "
            f"No exchange rate is assumed. Please restate the budget in {CATALOG_CURRENCY} or "
            "supply the rate to use."
        )
        totals = basket_totals([])
        return RecommendationResponse(
            run_id=run_id,
            timestamp=_now(),
            match_status="clarification_required",
            partial_reason=[],
            clarification=ClarificationView(
                required=True,
                reason_code="unsupported_currency",
                message=message_tr if intent.language == "tr" else message_en,
            ),
            query=QueryView(
                raw=intent.raw,
                language=intent.language,
                parsed_intent=intent.parsed,
                resolved_assumptions=intent.resolved_assumptions,
                intent_source=intent.intent_source,
            ),
            fulfillment=Fulfillment(
                requested_item_count=intent.requested_item_count,
                effective_max_results=self.max_results,
                delivered_item_count=0,
                status="empty",
            ),
            budget_policy=self.policy,
            relevance_threshold=self.relevance_floor,
            recommendations=[],
            fallback_alternatives=[],
            budget_check=BudgetCheck(
                applicable=False,
                not_applicable_reason="unsupported_currency",
                sum_basis=totals.sum_basis,
                min_possible_total=totals.min_possible_total,
                max_possible_total=totals.max_possible_total,
                policy_applied=None,
                per_item_check=PerItemCheck(applicable=False),
                basket_total_check=BasketTotalCheck(applicable=False),
            ),
            meta=RunMeta(
                snapshot_date=self.catalog.snapshot.snapshot_date,
                snapshot_sha256=self.catalog.snapshot.sha256,
                catalog_currency=self.catalog.snapshot.currency,
                products_considered=len(self.catalog.products),
                match_level_weights=dict(MATCH_LEVEL_WEIGHTS),
                provider=getattr(self.strategy, "label", "offline_heuristic"),
                model=getattr(self.strategy, "model", None),
                latency_ms=int((time.perf_counter() - started) * 1000),
            ),
        )


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
