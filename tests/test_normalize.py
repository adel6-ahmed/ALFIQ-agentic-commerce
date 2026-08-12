"""Normalisation: every defect in §3 individually, plus the defects that are
absent from this snapshot and therefore need synthetic fixtures."""

from __future__ import annotations

import pytest

from alfiq.normalize import (
    PriceParseError,
    build_category_map,
    normalize_catalog,
    normalize_stock,
    parse_decimal,
    parse_price,
    parse_rating,
    rating_confidence,
    url_is_valid,
)


# --------------------------------------------------------------------- price
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("302", 302.0),            # bare numeric string (ALF-0037)
        ("456.00", 456.0),
        ("189,00", 189.0),         # decimal comma (ALF-0019)
        ("1.234,56", 1234.56),     # European grouping
        ("1,234.56", 1234.56),     # US grouping
        ("1,234", 1234.0),         # lone comma + 3 digits -> thousands
        ("1.234.567", 1234567.0),  # repeated dot -> thousands
        ("0.5", 0.5),
    ],
)
def test_parse_decimal_disambiguates_separators(raw, expected):
    assert parse_decimal(raw) == pytest.approx(expected)


def test_parse_decimal_rejects_non_numeric():
    with pytest.raises(PriceParseError):
        parse_decimal("free")


@pytest.mark.parametrize(
    "raw,amount,transformed,currency",
    [
        (114.0, 114.0, False, None),
        ("$456.00", 456.0, True, "USD"),      # ALF-0004: symbol prefix
        ("189,00 USD", 189.0, True, "USD"),   # ALF-0019: comma + suffix
        ("302", 302.0, True, None),           # ALF-0037: bare string
        ("₺250", 250.0, True, "TRY"),
        (None, None, False, None),
    ],
)
def test_parse_price_records_transformations(raw, amount, transformed, currency):
    value, was_transformed, detected = parse_price(raw)
    assert value == (pytest.approx(amount) if amount is not None else None)
    assert was_transformed is transformed
    assert detected == currency


def test_bool_is_never_a_price():
    assert parse_price(True) == (None, True, None)


# -------------------------------------------------------------------- rating
def test_string_rating_with_decimal_comma():
    """ALF-0013: a decimal comma in a RATING field, not a price field."""
    assert parse_rating("5,0") == (5.0, True)


def test_numeric_rating_is_untouched():
    assert parse_rating(4.9) == (4.9, False)


def test_missing_rating_stays_missing():
    assert parse_rating(None) == (None, False)


# --------------------------------------------------------------------- stock
@pytest.mark.parametrize(
    "raw,state",
    [
        ("in_stock", "IN_STOCK"),
        ("IN STOCK", "IN_STOCK"),
        ("out_of_stock", "OUT_OF_STOCK"),
        ("Out Of Stock", "OUT_OF_STOCK"),
        ("  in-stock  ", "IN_STOCK"),
        ("gibberish", "UNKNOWN"),
        (None, "UNKNOWN"),
    ],
)
def test_four_spellings_two_states(raw, state):
    assert normalize_stock(raw)[0] == state


def test_in_stock_caps():
    """Regression: Turkish casefolding maps 'I' -> 'ı', which silently turned the
    real catalog value "IN STOCK" into UNKNOWN before ascii folding was applied."""
    assert normalize_stock("IN STOCK") == ("IN_STOCK", True)


# ------------------------------------------------------------------ category
def test_category_map_collapses_whitespace_and_case():
    mapping = build_category_map(["Spa & Wellness", "Spa & Wellness", "  spa & wellness  "])
    assert mapping["spa and wellness"] == "Spa & Wellness"


def test_explicit_alias_folds_onto_canonical_name():
    mapping = build_category_map(["ALFIQ x Copper Design Collection", "design collection"])
    assert mapping["design collection"] == "ALFIQ x Copper Design Collection"


# ------------------------------------------------------------------ ratings
def test_zero_reviews_and_unknown_reviews_are_different_states():
    products, _ = normalize_catalog(
        [
            _record("A", rating=None, review_count=0),
            _record("B", rating=4.9, review_count=None),
        ]
    )
    a, b = products
    assert a.review_count_state == "zero" and a.review_count == 0
    assert b.review_count_state == "unknown" and b.review_count is None
    assert "review_count_unknown" in b.defects
    assert "review_count_unknown" not in a.defects


def test_rating_confidence_shrinks_unknown_support_to_the_catalog_mean():
    assert rating_confidence(5.0, None, 4.95) == pytest.approx(4.95)
    assert rating_confidence(5.0, 50, 4.95) == pytest.approx((50 * 5.0 + 10 * 4.95) / 60, abs=1e-4)
    assert rating_confidence(None, 0, 4.95) is None


# ---------------------------------------------------- synthetic-only defects
def _record(pid: str, **overrides):
    record = {
        "id": pid,
        "name": f"Product {pid}",
        "url": f"https://alfiqcopper.com/products/{pid.lower()}",
        "price": 100.0,
        "price_max": None,
        "currency": "USD",
        "stock_status": "in_stock",
        "category": "Copper Drinkware",
        "rating": 4.9,
        "review_count": 5,
    }
    record.update(overrides)
    return record


def test_inverted_price_range_is_flagged_and_neutralised():
    products, _ = normalize_catalog([_record("X", price=200.0, price_max=100.0)])
    p = products[0]
    assert "price_range_inverted" in p.defects
    assert p.price_is_range is False and p.price_max is None


def test_non_positive_price_is_flagged():
    products, _ = normalize_catalog([_record("X", price=0)])
    assert "price_non_positive" in products[0].defects


def test_malformed_url_is_flagged():
    products, _ = normalize_catalog([_record("X", url="not-a-url")])
    assert "url_malformed" in products[0].defects
    assert url_is_valid("https://alfiqcopper.com/products/a") is True


def test_unexpected_currency_is_flagged():
    products, _ = normalize_catalog([_record("X", currency="EUR")], envelope_currency="USD")
    assert "currency_unexpected" in products[0].defects


def test_out_of_range_rating_is_flagged():
    products, _ = normalize_catalog([_record("X", rating=9.9)])
    assert "rating_out_of_range" in products[0].defects


def test_absent_price_max_key_uses_get_not_indexing():
    record = _record("X")
    del record["price_max"]
    products, _ = normalize_catalog([record])
    assert "price_max_key_absent" in products[0].defects
    assert products[0].price_max is None and products[0].price_is_range is False
