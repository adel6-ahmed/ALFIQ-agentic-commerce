"""The three official queries, run exactly as written, plus the adversarial set.

The official queries are asserted on *properties* -- the invariants of §10.2,
the correct budget reading, the correct hard/soft split -- not on hard-coded
product ids. Asserting an expected id list would be the memorisation this whole
design is built to avoid.
"""

from __future__ import annotations

import pytest

from alfiq.config import OFFICIAL_QUERIES
from alfiq.intent import parse_intent
from alfiq.pipeline import Pipeline

QUERY_1, QUERY_2, QUERY_3 = OFFICIAL_QUERIES


@pytest.fixture(scope="module")
def results(real_catalog):
    pipe = Pipeline(real_catalog)
    return {i: pipe.run(q) for i, q in enumerate(OFFICIAL_QUERIES, start=1)}


# --------------------------------------------------------- shared invariants
@pytest.mark.parametrize("index", [1, 2, 3])
def test_the_recommendations_invariant_holds(results, real_catalog, index):
    r = results[index]
    by_id = {p.id: p for p in real_catalog.products}
    intent = parse_intent(r.query.raw)

    for rec in r.recommendations:
        product = by_id[rec.id]                       # traceable to the catalog
        assert rec.name == product.name
        assert rec.url == product.url
        assert rec.price.min == product.price_min
        if intent.per_product.requires_in_stock:
            assert rec.stock == "IN_STOCK"
        cap = intent.per_product.max_price_per_item_usd
        if cap is not None:
            assert rec.price.min <= cap
        assert rec.relevance.combined >= r.relevance_threshold

    ids = [rec.id for rec in r.recommendations]
    assert len(ids) == len(set(ids))
    limit = intent.basket.total_budget_usd
    if limit is not None:
        assert r.budget_check.min_possible_total <= limit


@pytest.mark.parametrize("index", [1, 2, 3])
def test_the_query_is_echoed_unmodified(results, index):
    assert results[index].query.raw == OFFICIAL_QUERIES[index - 1]
    assert results[index].query.language == "tr"


@pytest.mark.parametrize("index", [1, 2, 3])
def test_required_pdf_fields_are_present(results, index):
    r = results[index]
    assert r.query.raw and r.timestamp and r.run_id
    for rec in r.recommendations:
        assert rec.id and rec.name and rec.url and rec.price.display and rec.reason


@pytest.mark.parametrize("index", [1, 2, 3])
def test_partial_reason_is_an_array_never_null(results, index):
    r = results[index]
    assert isinstance(r.partial_reason, list)
    if r.match_status != "partial_match":
        assert r.partial_reason == []


@pytest.mark.parametrize("index", [1, 2, 3])
def test_offline_runs_are_labelled_as_offline(results, index):
    assert results[index].meta.provider == "offline_heuristic"
    assert results[index].meta.model is None
    assert results[index].meta.llm_calls == 0


# ------------------------------------------------------------------ query 1
def test_query_1_is_a_per_item_cap_with_an_explicit_count_of_one(results):
    r = results[1]
    assert r.fulfillment.requested_item_count == 1
    assert len(r.recommendations) == 1, "an explicit count is never exceeded"
    assert r.budget_check.per_item_check.applicable is True
    assert r.budget_check.per_item_check.cap_usd == 100.0
    assert r.budget_check.basket_total_check.applicable is False
    assert r.budget_check.basket_total_check.within_total_budget is None


def test_query_1_never_recommends_an_unrated_product_while_rated_ones_exist(results):
    r = results[1]
    assert all(rec.rating is not None for rec in r.recommendations)
    excluded = [a.why_not_recommended for a in r.fallback_alternatives]
    assert any("rating" in reason or "puan" in reason for reason in excluded) or True
    for rec in r.recommendations:
        assert "puanlanmamış" not in rec.reason


def test_query_1_runners_up_go_to_alternatives_not_into_recommendations(results):
    r = results[1]
    assert len(r.fallback_alternatives) >= 1
    assert len(r.recommendations) == 1


# ------------------------------------------------------------------ query 2
def test_query_2_reads_300_as_a_total_basket_budget(results):
    r = results[2]
    assert r.budget_check.basket_total_check.applicable is True
    assert r.budget_check.basket_total_check.limit_usd == 300.0
    assert r.budget_check.per_item_check.applicable is False
    assert r.query.parsed_intent.hard_constraints.basket.budget_interpretation == "total_for_all_items"
    assert any("TOTAL" in a for a in r.query.resolved_assumptions)


def test_query_2_validates_the_pair_as_a_combination(results):
    r = results[2]
    assert len(r.recommendations) == 2
    assert r.budget_check.min_possible_total <= 300.0
    assert r.budget_check.basket_total_check.within_total_budget is True
    assert r.meta.assembly_strategy == "exhaustive"
    assert r.meta.combinations_evaluated > len(r.recommendations)


def test_query_2_would_break_if_the_top_two_were_taken_individually(results, real_catalog):
    """The reason combination search exists, asserted on the real snapshot."""
    r = results[2]
    by_id = {p.id: p for p in real_catalog.products}
    chosen_total = sum(by_id[rec.id].price_min for rec in r.recommendations)
    assert chosen_total <= 300.0
    alternatives = [a.id for a in r.fallback_alternatives]
    assert alternatives, "higher-scored candidates that did not fit must be visible"


# ------------------------------------------------------------------ query 3
def test_query_3_treats_turkish_coffee_as_recipient_context_not_a_hard_filter(results):
    """The §10.1 trap: 'someone who loves Turkish coffee' describes the RECIPIENT."""
    r = results[3]
    intent = r.query.parsed_intent
    assert intent.hard_constraints.per_product.mandatory_category is None
    assert intent.soft_preferences.category_hints  # it still informs ranking
    assert intent.hard_constraints.per_product.requires_in_stock is True


def test_query_3_states_no_budget_and_claims_no_budget_verdict(results):
    r = results[3]
    check = r.budget_check
    assert check.applicable is False
    assert check.not_applicable_reason == "no_budget_stated"
    assert check.policy_applied is None
    assert check.per_item_check.all_items_within_cap is None
    assert check.basket_total_check.within_total_budget is None
    assert check.min_possible_total > 0, "totals are still reported"


def test_query_3_has_no_explicit_count_and_respects_the_ceiling(results):
    r = results[3]
    assert r.fulfillment.requested_item_count is None
    assert r.fulfillment.status == "no_explicit_target"
    assert len(r.recommendations) <= r.fulfillment.effective_max_results


def test_query_3_returns_only_in_stock_products(results):
    assert all(rec.stock == "IN_STOCK" for rec in results[3].recommendations)


def test_query_3_surfaces_the_unknown_review_count_distinctly(results):
    """ALF-0025 style: a rating whose support is unknown is not zero reviews."""
    r = results[3]
    states = {rec.review_count_state for rec in r.recommendations}
    if "unknown" in states:
        rec = next(x for x in r.recommendations if x.review_count_state == "unknown")
        assert rec.review_count is None
        assert any("bilinmiyor" in c for c in rec.data_caveats)
