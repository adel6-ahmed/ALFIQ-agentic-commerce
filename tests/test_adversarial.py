"""Adversarial cases, all four match statuses, and every fulfillment value.

Without a relevance floor a recommender can never honestly say "no": it will
always return the three least-bad copper products. Several of these tests exist
purely to prove the system can refuse.
"""

from __future__ import annotations

import pytest

from alfiq.config import RELEVANCE_FLOOR
from alfiq.pipeline import Pipeline
from conftest import make_pipeline, product_record


@pytest.fixture(scope="module")
def pipe(real_catalog):
    return Pipeline(real_catalog)


# ------------------------------------------------------------- out of scope
@pytest.mark.parametrize(
    "query", ["bana bir laptop öner", "bir dizüstü bilgisayar lazım", "yazılım lisansı arıyorum"]
)
def test_out_of_scope_requests_return_no_match(pipe, query):
    r = pipe.run(query)
    assert r.match_status == "no_match"
    assert r.recommendations == []
    assert r.fulfillment.status == "empty"
    assert r.clarification.required is False


def test_no_match_is_reached_through_the_relevance_floor(pipe):
    r = pipe.run("bana bir laptop öner")
    assert r.relevance_threshold == RELEVANCE_FLOOR
    assert r.meta.shortlist_size > 0, "candidates existed; they were filtered on relevance"
    assert all(
        "floor" in a.why_not_recommended or "relevance" in a.why_not_recommended
        for a in r.fallback_alternatives
    )


def test_the_relevance_floor_is_one_global_constant_not_a_per_query_value(pipe):
    thresholds = {pipe.run(q).relevance_threshold for q in ("bana bir laptop öner", "bir ürün öner")}
    assert thresholds == {RELEVANCE_FLOOR}


# ------------------------------------------------------ unsupported currency
@pytest.mark.parametrize(
    "query,currency", [("250 TL altında bir ürün öner", "TRY"), ("100 euro bütçem var", "EUR")]
)
def test_unsupported_currency_asks_for_clarification_and_invents_no_rate(pipe, query, currency):
    r = pipe.run(query)

    assert r.match_status == "clarification_required"
    assert r.match_status != "no_match", "an unevaluable request asserts nothing about the catalog"
    assert r.recommendations == []
    assert r.clarification.required is True
    assert r.clarification.reason_code == "unsupported_currency"
    assert r.clarification.message

    basket = r.query.parsed_intent.hard_constraints.basket
    assert basket.budget_currency_raw == currency      # preserved exactly as stated
    assert basket.budget_amount_raw is not None
    assert basket.total_budget_usd is None             # never converted

    assert r.budget_check.applicable is False
    assert r.budget_check.not_applicable_reason == "unsupported_currency"
    assert r.meta.fx.rate is None and r.meta.fx.source is None


def test_no_exchange_rate_appears_anywhere_in_an_unsupported_currency_response(pipe):
    payload = pipe.run("250 TL altında bir ürün öner").model_dump(mode="json")
    assert payload["meta"]["fx"] == {"rate": None, "source": None, "as_of": None}


# ---------------------------------------------------------- impossible budget
def test_an_impossible_budget_returns_no_match_not_an_over_budget_basket(pipe):
    r = pipe.run("5 dolar altında bir ürün öner")
    assert r.match_status == "no_match"
    assert r.recommendations == []
    assert r.budget_check.per_item_check.applicable is True
    assert r.budget_check.per_item_check.cap_usd == 5.0


def test_an_unmatched_category_returns_no_match(pipe):
    r = pipe.run("bakır klavye arıyorum")
    assert r.match_status in {"no_match", "partial_match"}
    if r.match_status == "no_match":
        assert r.recommendations == []


# --------------------------------------------------------------- English
def test_an_english_request_still_works(pipe):
    r = pipe.run("recommend a copper teapot under 150 dollars")
    assert r.query.language == "en"
    assert r.budget_check.per_item_check.cap_usd == 150.0
    assert all(rec.price.min <= 150.0 for rec in r.recommendations)
    for rec in r.recommendations:
        assert "in stock" in rec.reason or "stock" in rec.reason


# ------------------------------------------------------- all four statuses
def test_exact_match(pipe):
    assert pipe.run("Türk kahvesi seven birine hediye arıyorum, stokta olsun").match_status == "exact_match"


def test_partial_match_lists_every_unsatisfied_condition():
    records = [
        product_record("ALF-0001", price=50.0),
        product_record("ALF-0002", price=50.0, stock_status="out_of_stock"),
    ]
    r = make_pipeline(records).run("stokta olan 2 ürün öner")
    assert r.match_status == "partial_match"
    assert r.partial_reason and all(isinstance(x, str) for x in r.partial_reason)
    assert r.fulfillment.status == "partially_fulfilled"


def test_partial_match_when_a_rating_preference_cannot_be_met():
    records = [product_record("ALF-0001", price=50.0, rating=None, review_count=0)]
    r = make_pipeline(records).run("iyi puanlı bir ürün öner")
    assert r.match_status == "partial_match"
    assert any("rating" in reason for reason in r.partial_reason)
    rec = r.recommendations[0]
    assert rec.rating is None
    assert any("puan" in c for c in rec.data_caveats)


def test_no_match(pipe):
    assert pipe.run("bana bir laptop öner").match_status == "no_match"


def test_clarification_required(pipe):
    assert pipe.run("250 TL altında bir ürün öner").match_status == "clarification_required"


# --------------------------------------------------- every fulfillment value
def test_fulfilled():
    records = [product_record(f"ALF-{i:04d}", price=50.0) for i in range(1, 4)]
    assert make_pipeline(records).run("2 ürün öner").fulfillment.status == "fulfilled"


def test_partially_fulfilled():
    records = [product_record("ALF-0001", price=50.0)]
    assert make_pipeline(records).run("3 ürün öner").fulfillment.status == "partially_fulfilled"


def test_no_explicit_target():
    records = [product_record("ALF-0001", price=50.0)]
    assert make_pipeline(records).run("bir şeyler öner").fulfillment.status == "no_explicit_target"


def test_empty(pipe):
    assert pipe.run("bana bir laptop öner").fulfillment.status == "empty"


# ------------------------------------------------------------ generalization
def test_generalization_queries_all_produce_valid_responses(pipe):
    from queries import GENERALIZATION_QUERIES

    for query in GENERALIZATION_QUERIES:
        r = pipe.run(query)
        assert r.match_status in {"exact_match", "partial_match", "no_match", "clarification_required"}
        ids = [rec.id for rec in r.recommendations]
        assert len(ids) == len(set(ids))
        if r.match_status in {"no_match", "clarification_required"}:
            assert ids == []


def test_a_turkish_paraphrase_finds_the_right_department(pipe):
    """No official query mentions sinks, pendant lights or olive oil."""
    for query, expected in [
        ("banyo için yeşil patina lavabo", "Sinks"),
        ("otel lobisi için avize", "Copper Pendant Lights"),
        ("zeytinyağı için bakır yağlık", "Oil Dispensers"),
    ]:
        r = pipe.run(query)
        assert r.recommendations, f"{query!r} returned nothing"
        categories = {rec.category_canonical or rec.category_inferred for rec in r.recommendations}
        assert expected in categories, f"{query!r} -> {categories}"
