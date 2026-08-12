"""The single deterministic price formatter, and basket arithmetic."""

from __future__ import annotations

import pytest

from alfiq.pricing import (
    RANGE_SEPARATOR,
    basket_totals,
    format_amount,
    format_price_display,
    qualifying_price,
)
from conftest import make_catalog, product_record


@pytest.mark.parametrize(
    "low,high,expected",
    [
        (49.0, None, "$49.00"),
        (456.0, None, "$456.00"),
        (245.7, 395.7, f"$245.70{RANGE_SEPARATOR}$395.70"),
        (88.0, 118.0, f"$88.00{RANGE_SEPARATOR}$118.00"),
        (302.0, 723.71, f"$302.00{RANGE_SEPARATOR}$723.71"),
        (1234.5, None, "$1,234.50"),
        (100.0, 100.0, "$100.00"),   # equal bounds are not a range
        (None, None, "price unavailable"),
    ],
)
def test_display_renders_ranges_honestly(low, high, expected):
    assert format_price_display(low, high) == expected


def test_a_range_is_never_shown_as_a_single_number():
    rendered = format_price_display(245.7, 395.7)
    assert "395.70" in rendered and RANGE_SEPARATOR in rendered


def test_non_usd_currency_falls_back_to_a_suffix():
    assert format_amount(100.0, "SEK") == "100.00 SEK"
    assert format_amount(100.0, "TRY") == "₺100.00"


def test_qualifying_price_depends_on_policy():
    catalog = make_catalog([product_record("ALF-0001", price=90.0, price_max=140.0)])
    p = catalog.products[0]
    assert qualifying_price(p, "optimistic_disclosed") == 90.0
    assert qualifying_price(p, "conservative") == 140.0


def test_sum_basis_distinguishes_exact_from_range_totals():
    catalog = make_catalog(
        [
            product_record("ALF-0001", price=100.0),
            product_record("ALF-0002", price=120.0, price_max=260.0),
        ]
    )
    fixed_only = basket_totals(catalog.products[:1])
    assert fixed_only.sum_basis == "exact_total"
    assert fixed_only.min_possible_total == fixed_only.max_possible_total == 100.0

    mixed = basket_totals(catalog.products)
    assert mixed.sum_basis == "range_total"
    assert (mixed.min_possible_total, mixed.max_possible_total) == (220.0, 360.0)


def test_range_caveat_is_required_between_the_two_totals():
    catalog = make_catalog([product_record("ALF-0001", price=120.0, price_max=260.0)])
    totals = basket_totals(catalog.products)
    assert totals.needs_range_caveat(150.0) is True     # fits low, not high
    assert totals.needs_range_caveat(300.0) is False    # fits either way
    assert totals.under(150.0, "optimistic_disclosed") is True
    assert totals.under(150.0, "conservative") is False


def test_empty_basket_totals_are_zero_and_exact():
    totals = basket_totals([])
    assert (totals.min_possible_total, totals.max_possible_total) == (0.0, 0.0)
    assert totals.sum_basis == "exact_total"
