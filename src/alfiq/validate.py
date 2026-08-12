"""Final deterministic validation (§6.6, §10.2).

Everything the model could have got wrong is re-checked here, in code, against
the catalog: product existence, per-product hard constraints, basket-level hard
constraints with **recomputed** totals, uniqueness, the relevance floor, and
numeric grounding of every reason.

A violation found here is a **bug**, not something to paper over by downgrading
the match status. The pipeline makes at most one bounded repair (dropping the
offending item and re-assembling) and records it; if a violation survives that,
it is raised.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import RELEVANCE_FLOOR
from .models import BudgetPolicy, Product, RecommendationResponse, UserIntent
from .pricing import basket_totals, qualifying_price
from .reason import is_grounded


@dataclass
class Violation:
    code: str
    detail: str
    product_id: str | None = None


@dataclass
class ValidationReport:
    violations: list[Violation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations

    def add(self, code: str, detail: str, product_id: str | None = None) -> None:
        self.violations.append(Violation(code, detail, product_id))

    def summary(self) -> list[str]:
        return [
            f"{v.code}: {v.detail}" + (f" [{v.product_id}]" if v.product_id else "")
            for v in self.violations
        ]


def validate_response(
    response: RecommendationResponse,
    catalog: list[Product],
    intent: UserIntent,
    policy: BudgetPolicy,
    *,
    relevance_floor: float = RELEVANCE_FLOOR,
) -> ValidationReport:
    report = ValidationReport()
    by_id = {p.id: p for p in catalog}
    recs = response.recommendations

    # ---- statuses that must carry no recommendations ----------------------
    if response.match_status in {"no_match", "clarification_required"} and recs:
        report.add("recommendations_under_empty_status",
                   f"{response.match_status} must return an empty recommendations array")

    # ---- existence and traceability ---------------------------------------
    for rec in recs:
        product = by_id.get(rec.id)
        if product is None:
            report.add("unknown_product_id", "id is not present in the catalog", rec.id)
            continue
        if rec.name != product.name:
            report.add("name_mismatch", "name does not match the catalog record", rec.id)
        if rec.url != product.url:
            report.add("url_mismatch", "url does not match the catalog record", rec.id)
        if product.price_min is not None and abs(rec.price.min - product.price_min) > 0.005:
            report.add("price_mismatch", "price.min does not match the catalog record", rec.id)
        if (rec.price.max is None) != (product.price_max is None):
            report.add("price_max_mismatch", "price.max presence differs from the catalog", rec.id)
        if rec.price.is_range != product.price_is_range:
            report.add("price_range_flag_mismatch", "is_range does not match the catalog", rec.id)
        if rec.stock != product.stock:
            report.add("stock_mismatch", "stock does not match the normalized catalog", rec.id)
        if rec.rating != product.rating:
            report.add("rating_mismatch", "rating does not match the catalog", rec.id)
        if rec.review_count != product.review_count:
            report.add("review_count_mismatch", "review_count does not match the catalog", rec.id)
        if not is_grounded(rec.reason, product):
            report.add("ungrounded_reason", "reason contains a number the catalog cannot support", rec.id)

    # ---- uniqueness: an unconditional system invariant ---------------------
    ids = [r.id for r in recs]
    if len(set(ids)) != len(ids):
        report.add("duplicate_recommendation", "the same product appears more than once")

    # ---- per-product hard constraints -------------------------------------
    cap = intent.per_product.max_price_per_item_usd
    for rec in recs:
        product = by_id.get(rec.id)
        if product is None:
            continue
        if product.stock == "OUT_OF_STOCK":
            report.add("out_of_stock_recommended", "out of stock is never recommendable", rec.id)
        elif intent.per_product.requires_in_stock and product.stock != "IN_STOCK":
            report.add("stock_constraint_violated", "request required IN_STOCK", rec.id)
        mandatory = intent.per_product.mandatory_category
        if mandatory and (product.category_canonical or product.category_inferred) != mandatory:
            report.add("category_constraint_violated", f"required category {mandatory}", rec.id)
        if cap is not None:
            price = qualifying_price(product, policy)
            if price is None or price > cap + 1e-9:
                report.add("per_item_cap_violated", f"cap {cap:g} USD under {policy}", rec.id)
        if rec.relevance.combined < relevance_floor - 1e-9:
            report.add("below_relevance_floor", f"floor is {relevance_floor}", rec.id)

    # ---- basket-level hard constraints, recomputed -------------------------
    products = [by_id[r.id] for r in recs if r.id in by_id]
    totals = basket_totals(products)
    check = response.budget_check
    if abs(check.min_possible_total - totals.min_possible_total) > 0.005:
        report.add("total_recomputation_mismatch", "min_possible_total does not recompute")
    if abs(check.max_possible_total - totals.max_possible_total) > 0.005:
        report.add("total_recomputation_mismatch", "max_possible_total does not recompute")
    if check.sum_basis != totals.sum_basis:
        report.add("sum_basis_mismatch", "sum_basis does not match the selected set")

    limit = intent.basket.total_budget_usd
    if limit is not None and products:
        if not totals.under(limit, policy):
            report.add("basket_budget_violated", f"total budget {limit:g} USD under {policy}")

    # ---- the two budget sub-checks must not be conflated -------------------
    if check.per_item_check.applicable and cap is None:
        report.add("per_item_check_inconsistent", "per-item check applied without a stated cap")
    if check.basket_total_check.applicable and limit is None:
        report.add("basket_check_inconsistent", "basket check applied without a stated total budget")
    if not check.applicable and (
        check.per_item_check.all_items_within_cap is not None
        or check.basket_total_check.within_total_budget is not None
    ):
        report.add("budget_claim_without_budget", "a verdict was reported although no budget was stated")

    # ---- fulfillment -------------------------------------------------------
    f = response.fulfillment
    if f.delivered_item_count != len(recs):
        report.add("delivered_count_mismatch", "delivered_item_count does not match the array")
    if f.requested_item_count is not None and len(recs) > f.requested_item_count:
        report.add("exceeded_requested_count", "more products returned than were requested")
    if f.requested_item_count is None and len(recs) > f.effective_max_results:
        report.add("exceeded_max_results", "more products returned than effective_max_results")

    if response.match_status != "partial_match" and response.partial_reason:
        report.add("partial_reason_without_partial_match", "partial_reason must be empty")
    if response.match_status == "partial_match" and not response.partial_reason:
        report.add("partial_match_without_reason", "partial_match must list every unmet condition")

    return report
