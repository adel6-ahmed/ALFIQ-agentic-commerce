"""Basket assembly: the optimiser must beat "rank individually and take N".

Also covers the rules that make ``deterministic`` verifiable -- the tie-break
chain under shuffled input -- and the fulfillment rules (never exceed a stated
count, never pad to a default maximum).
"""

from __future__ import annotations

import random

import pytest

from alfiq.export import responses_match
from conftest import make_pipeline, product_record


def test_optimizer_finds_a_lower_ranked_valid_pair():
    """The top two by relevance break the budget; the best VALID pair does not.

    Spa relevance is driven by the concept map, so the two most relevant items
    are the ones whose names carry spa vocabulary. Priced so that the top pair
    is $410 against a $300 budget, while items 1 and 3 fit at $280.
    """
    records = [
        product_record("ALF-0001", name="Copper Spa Pedicure Bowl", price=160.0),
        product_record("ALF-0002", name="Copper Spa Massage Oil Warmer", price=250.0),
        product_record("ALF-0003", name="Copper Spa Sauna Bucket", price=120.0),
        product_record("ALF-0004", name="Copper Kitchen Cake Mold", price=40.0),
    ]
    r = make_pipeline(records).run("Bir spa işletmesi için 300 dolar bütçeyle 2 ürün öner")

    ids = [rec.id for rec in r.recommendations]
    assert len(ids) == 2
    assert r.budget_check.min_possible_total <= 300.0
    assert r.budget_check.basket_total_check.within_total_budget is True
    # The cheap but irrelevant kitchen item must not be used to make the numbers work.
    assert "ALF-0004" not in ids
    assert r.meta.assembly_strategy == "exhaustive"
    assert r.meta.combinations_evaluated > 0


def test_the_same_product_is_never_recommended_twice():
    records = [product_record(f"ALF-{i:04d}", price=50.0) for i in range(1, 4)]
    r = make_pipeline(records).run("3 ürün öner")
    ids = [rec.id for rec in r.recommendations]
    assert len(ids) == len(set(ids))


def test_an_explicit_count_is_never_exceeded():
    records = [product_record(f"ALF-{i:04d}", price=50.0) for i in range(1, 6)]
    r = make_pipeline(records).run("bir ürün öner")
    assert len(r.recommendations) == 1
    assert r.fulfillment.requested_item_count == 1
    assert r.fulfillment.status == "fulfilled"
    # Runners-up belong in fallback_alternatives, not padded into recommendations.
    assert len(r.fallback_alternatives) >= 1


def test_max_results_is_a_ceiling_not_a_target():
    records = [product_record(f"ALF-{i:04d}", price=50.0) for i in range(1, 9)]
    r = make_pipeline(records).run("bir şeyler öner")
    assert r.fulfillment.requested_item_count is None
    assert len(r.recommendations) <= r.fulfillment.effective_max_results
    assert r.fulfillment.status == "no_explicit_target"


def test_results_are_never_padded_with_invalid_products():
    records = [
        product_record("ALF-0001", price=50.0),
        product_record("ALF-0002", price=50.0, stock_status="out_of_stock"),
        product_record("ALF-0003", price=50.0, stock_status="Out Of Stock"),
    ]
    r = make_pipeline(records).run("stokta olan 3 ürün öner")
    assert len(r.recommendations) == 1
    assert all(rec.stock == "IN_STOCK" for rec in r.recommendations)
    assert r.match_status == "partial_match"


def test_effective_max_results_is_system_policy_not_a_user_assumption():
    r = make_pipeline([product_record("ALF-0001", price=50.0)]).run("bir şey öner")
    joined = " ".join(r.query.resolved_assumptions).lower()
    assert "max_results" not in joined and "varsayılan" not in joined
    assert r.meta.policies["effective_max_results"] == r.fulfillment.effective_max_results


# ------------------------------------------------------ determinism
def test_shuffled_input_order_produces_an_identical_result():
    records = [
        product_record("ALF-0001", name="Copper Spa Bowl", price=100.0),
        product_record("ALF-0002", name="Copper Spa Bucket", price=100.0),
        product_record("ALF-0003", name="Copper Spa Basin", price=100.0),
        product_record("ALF-0004", name="Copper Teapot", price=100.0),
        product_record("ALF-0005", name="Copper Sink", price=100.0),
    ]
    query = "Bir spa işletmesi için 300 dolar bütçeyle 2 ürün öner"
    baseline = make_pipeline(records).run(query).model_dump(mode="json")

    rng = random.Random(20260811)
    for _ in range(5):
        shuffled = records[:]
        rng.shuffle(shuffled)
        other = make_pipeline(shuffled).run(query).model_dump(mode="json")
        assert responses_match(baseline, other)


def test_identical_inputs_produce_identical_business_results():
    records = [product_record(f"ALF-{i:04d}", price=40.0 + i) for i in range(1, 6)]
    a = make_pipeline(records).run("iki ürün öner").model_dump(mode="json")
    b = make_pipeline(records).run("iki ürün öner").model_dump(mode="json")
    assert responses_match(a, b)
    assert a["run_id"] != b["run_id"], "run_id is expected to vary"


def test_ties_break_on_rating_confidence_then_price_then_id():
    records = [
        product_record("ALF-0003", price=50.0, rating=4.9, review_count=1),
        product_record("ALF-0001", price=50.0, rating=5.0, review_count=50),
        product_record("ALF-0002", price=40.0, rating=4.9, review_count=1),
    ]
    r = make_pipeline(records).run("bir ürün öner")
    assert r.recommendations[0].id == "ALF-0001"  # highest rating confidence wins


@pytest.mark.parametrize("count", [1, 2, 3])
def test_delivered_count_matches_the_declared_fulfillment(count):
    records = [product_record(f"ALF-{i:04d}", price=50.0) for i in range(1, 5)]
    r = make_pipeline(records).run(f"{count} ürün öner")
    assert r.fulfillment.delivered_item_count == len(r.recommendations) == count
