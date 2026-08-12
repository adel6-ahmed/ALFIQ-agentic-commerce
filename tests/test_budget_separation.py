"""The two budget checks are separate, and neither may borrow the other's verdict.

The failure this file exists to prevent: three products at $70, $80 and $90 all
satisfy a $100 per-item cap, and comparing their $240 total against $100 would
be a false violation.
"""

from __future__ import annotations

import pytest

from conftest import make_pipeline, product_record


def _priced(*prices: float, **overrides) -> list[dict]:
    return [
        product_record(f"ALF-{i:04d}", price=price, **overrides)
        for i, price in enumerate(prices, start=1)
    ]


# --------------------------------------------------- per-item cap in isolation
def test_per_item_cap_never_compares_the_basket_total():
    pipe = make_pipeline(_priced(70.0, 80.0, 90.0))
    r = pipe.run("100 dolar altında 3 ürün öner")

    assert len(r.recommendations) == 3
    check = r.budget_check
    assert check.per_item_check.applicable is True
    assert check.per_item_check.cap_usd == 100.0
    assert check.per_item_check.all_items_within_cap is True

    # The basket total is REPORTED for transparency but never judged.
    assert check.basket_total_check.applicable is False
    assert check.basket_total_check.limit_usd is None
    assert check.basket_total_check.within_total_budget is None
    assert check.min_possible_total == 240.0
    assert r.match_status == "exact_match"


def test_an_item_over_the_cap_is_excluded_not_reported_as_over_cap():
    pipe = make_pipeline(_priced(70.0, 80.0, 150.0))
    r = pipe.run("100 dolar altında 3 ürün öner")
    ids = {rec.id for rec in r.recommendations}
    assert "ALF-0003" not in ids
    assert r.budget_check.per_item_check.all_items_within_cap is True
    assert r.match_status == "partial_match"
    assert any("ALF-0003" == a.id for a in r.fallback_alternatives)


# ------------------------------------------------- total budget in isolation
def test_two_individually_eligible_products_can_still_break_the_basket():
    """The mirror case: $190 + $190 under a $300 total is a basket violation."""
    pipe = make_pipeline(_priced(190.0, 190.0))
    r = pipe.run("300 dolar bütçeyle 2 ürün öner")

    assert len(r.recommendations) == 1, "a $380 pair must never be returned"
    assert r.budget_check.basket_total_check.applicable is True
    assert r.budget_check.basket_total_check.within_total_budget is True
    assert r.budget_check.per_item_check.applicable is False
    assert r.budget_check.per_item_check.all_items_within_cap is None
    assert r.match_status == "partial_match"
    assert r.fulfillment.status == "partially_fulfilled"
    # A budget shortfall shows up as FEWER ITEMS, never as an over-budget basket.
    assert any("2" in reason for reason in r.partial_reason)


def test_basket_never_exceeds_its_total_under_any_status():
    pipe = make_pipeline(_priced(190.0, 190.0, 195.0))
    r = pipe.run("300 dolar bütçeyle 2 ürün öner")
    assert r.budget_check.min_possible_total <= 300.0


# --------------------------------------------------------- both at once
def test_both_checks_can_apply_simultaneously():
    pipe = make_pipeline(_priced(90.0, 85.0, 150.0))
    r = pipe.run("her biri 100 dolar altında, toplam 180 dolar bütçeyle 2 ürün öner")

    check = r.budget_check
    assert check.per_item_check.applicable is True and check.per_item_check.cap_usd == 100.0
    assert check.basket_total_check.applicable is True and check.basket_total_check.limit_usd == 180.0
    assert check.per_item_check.all_items_within_cap is True
    assert check.basket_total_check.within_total_budget is True
    assert check.min_possible_total <= 180.0
    assert all(rec.price.min <= 100.0 for rec in r.recommendations)


# ----------------------------------------------------------- no budget
def test_no_budget_claims_nothing():
    pipe = make_pipeline(_priced(70.0, 80.0))
    r = pipe.run("bir ürün öner")

    check = r.budget_check
    assert check.applicable is False
    assert check.not_applicable_reason == "no_budget_stated"
    assert check.policy_applied is None
    assert check.per_item_check.applicable is False
    assert check.per_item_check.all_items_within_cap is None
    assert check.basket_total_check.applicable is False
    assert check.basket_total_check.within_total_budget is None
    # Totals are still reported.
    assert check.min_possible_total > 0


# ------------------------------------------------------ mixed fixed/range
def _mixed() -> list[dict]:
    return [
        product_record("ALF-0001", price=100.0, price_max=None),
        product_record("ALF-0002", price=120.0, price_max=260.0),
    ]


def test_mixed_basket_optimistic_qualifies_on_the_low_end_and_discloses():
    pipe = make_pipeline(_mixed(), policy="optimistic_disclosed")
    r = pipe.run("250 dolar bütçeyle 2 ürün öner")

    assert len(r.recommendations) == 2
    check = r.budget_check
    assert check.sum_basis == "range_total"
    assert check.min_possible_total == 220.0
    assert check.max_possible_total == 360.0
    assert check.basket_total_check.within_total_budget is True
    ranged = next(rec for rec in r.recommendations if rec.price.is_range)
    assert any("varyant" in c or "variant" in c for c in ranged.data_caveats)


def test_mixed_basket_conservative_qualifies_on_the_high_end():
    pipe = make_pipeline(_mixed(), policy="conservative")
    r = pipe.run("250 dolar bütçeyle 2 ürün öner")
    assert len(r.recommendations) == 1, "the $360 worst case must not pass under conservative"
    assert r.budget_check.policy_applied == "conservative"


def test_per_item_cap_uses_price_max_under_conservative():
    records = [product_record("ALF-0001", price=90.0, price_max=140.0)]
    optimistic = make_pipeline(records, policy="optimistic_disclosed").run("100 dolar altında bir ürün öner")
    conservative = make_pipeline(records, policy="conservative").run("100 dolar altında bir ürün öner")
    assert len(optimistic.recommendations) == 1
    assert len(conservative.recommendations) == 0
    assert conservative.match_status == "no_match"


@pytest.mark.parametrize("policy", ["optimistic_disclosed", "conservative"])
def test_totals_always_recompute(policy):
    pipe = make_pipeline(_mixed(), policy=policy)
    r = pipe.run("bir şey öner")
    expected_min = sum(rec.price.min for rec in r.recommendations)
    expected_max = sum(rec.price.max or rec.price.min for rec in r.recommendations)
    assert r.budget_check.min_possible_total == pytest.approx(expected_min)
    assert r.budget_check.max_possible_total == pytest.approx(expected_max)
