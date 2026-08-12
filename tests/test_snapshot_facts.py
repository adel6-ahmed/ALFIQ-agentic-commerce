"""Every §3 claim about the frozen snapshot, asserted against the real file.

If the snapshot is ever swapped, these fail loudly rather than silently changing
what the README claims.
"""

from __future__ import annotations

import json
from collections import Counter

import pytest

from alfiq.config import EXPECTED_SNAPSHOT_SHA256, SNAPSHOT_PATH
from alfiq.ingest import SnapshotLoader
from alfiq.pipeline import Catalog

VARIANT_IDS = {
    "ALF-0006", "ALF-0007", "ALF-0008", "ALF-0009", "ALF-0010", "ALF-0011",
    "ALF-0027", "ALF-0033", "ALF-0034", "ALF-0035", "ALF-0036", "ALF-0037",
    "ALF-0038",
}


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return Catalog.load()


def test_checksum_matches_and_loader_is_clean(catalog: Catalog):
    assert catalog.snapshot.sha256 == EXPECTED_SNAPSHOT_SHA256
    assert catalog.snapshot.warnings == []


def test_envelope_is_an_object_with_the_documented_keys():
    payload = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    assert set(payload) == {
        "source", "snapshot_date", "currency", "product_count", "note", "products"
    }
    assert payload["product_count"] == len(payload["products"]) == 40


def test_declared_count_is_cross_checked(catalog: Catalog):
    assert catalog.snapshot.declared_product_count == catalog.snapshot.actual_product_count


def test_product_count_mismatch_is_warned_not_raised(tmp_path):
    payload = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    payload["product_count"] = 41
    path = tmp_path / "snap.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    snapshot = SnapshotLoader(path, expected_sha256=None).load()
    assert any("product_count_mismatch" in w for w in snapshot.warnings)
    assert snapshot.actual_product_count == 40


def test_checksum_mismatch_is_reported(tmp_path):
    path = tmp_path / "snap.json"
    path.write_text(SNAPSHOT_PATH.read_text(encoding="utf-8") + " ", encoding="utf-8")
    snapshot = SnapshotLoader(path).load()
    assert any("snapshot_checksum_mismatch" in w for w in snapshot.warnings)


# ------------------------------------------------------------- §3 defects
def test_three_string_prices_parse_to_numbers(catalog: Catalog):
    by_id = {p.id: p for p in catalog.products}
    assert by_id["ALF-0004"].price_min == 456.0
    assert by_id["ALF-0019"].price_min == 189.0
    assert by_id["ALF-0037"].price_min == 302.0
    for pid in ("ALF-0004", "ALF-0019", "ALF-0037"):
        assert "price_parsed_from_string" in by_id[pid].defects


def test_price_max_has_exactly_three_states(catalog: Catalog):
    records = catalog.snapshot.records
    absent = [r["id"] for r in records if "price_max" not in r]
    null = [r["id"] for r in records if "price_max" in r and r["price_max"] is None]
    valued = {r["id"] for r in records if r.get("price_max") is not None}
    assert absent == ["ALF-0028"]
    assert len(null) == 26
    assert valued == VARIANT_IDS


def test_variant_products_are_ranges(catalog: Catalog):
    ranged = {p.id for p in catalog.products if p.price_is_range}
    assert ranged == VARIANT_IDS


def test_alf_0037_combines_string_price_and_a_range(catalog: Catalog):
    p = next(x for x in catalog.products if x.id == "ALF-0037")
    assert p.price_min == 302.0 and p.price_max == 723.71 and p.price_is_range
    assert {"price_parsed_from_string", "price_range"} <= set(p.defects)


def test_four_stock_spellings_collapse_to_two_states(catalog: Catalog):
    raw = Counter(str(r["stock_status"]) for r in catalog.snapshot.records)
    assert raw == {"in_stock": 37, "IN STOCK": 1, "out_of_stock": 1, "Out Of Stock": 1}
    normalized = Counter(p.stock for p in catalog.products)
    assert normalized == {"IN_STOCK": 38, "OUT_OF_STOCK": 2}


def test_category_variants_canonicalise_without_overwriting_the_source(catalog: Catalog):
    by_id = {p.id: p for p in catalog.products}
    spa = by_id["ALF-0007"]
    assert spa.category_raw == "  spa & wellness  "
    assert spa.category_canonical == "Spa & Wellness"
    design = by_id["ALF-0040"]
    assert design.category_raw == "design collection"
    assert design.category_canonical == "ALFIQ x Copper Design Collection"


def test_null_category_is_inferred_into_a_separate_field(catalog: Catalog):
    p = next(x for x in catalog.products if x.id == "ALF-0016")
    assert p.category_raw is None
    assert p.category_canonical is None          # source value is never invented
    assert p.category_inferred == "Copper Drinkware"
    assert {"category_missing", "category_inferred"} <= set(p.defects)


def test_twelve_null_ratings_each_paired_with_zero_reviews(catalog: Catalog):
    unrated = [p for p in catalog.products if p.rating is None]
    assert len(unrated) == 12
    assert all(p.review_count == 0 and p.review_count_state == "zero" for p in unrated)


def test_string_rating_with_decimal_comma_is_parsed(catalog: Catalog):
    p = next(x for x in catalog.products if x.id == "ALF-0013")
    assert p.rating == 5.0 and p.rating_raw == "5,0"
    assert "rating_parsed_from_string" in p.defects


def test_only_alf_0025_has_unknown_review_support(catalog: Catalog):
    unknown = [p.id for p in catalog.products if p.review_count_state == "unknown"]
    assert unknown == ["ALF-0025"]
    p = next(x for x in catalog.products if x.id == "ALF-0025")
    assert p.rating == 4.9 and p.review_count is None


def test_name_whitespace_is_normalised(catalog: Catalog):
    p = next(x for x in catalog.products if x.id == "ALF-0034")
    assert p.name_raw != p.name and p.name == p.name.strip()
    assert "name_whitespace" in p.defects


def test_rating_is_a_near_degenerate_ranking_signal(catalog: Catalog):
    ratings = [p.rating for p in catalog.products if p.rating is not None]
    assert min(ratings) == 4.9 and max(ratings) == 5.0
    counts = [p.review_count for p in catalog.products if p.review_count]
    assert min(counts) == 1 and max(counts) == 50


def test_catalog_is_entirely_usd_and_has_no_duplicates(catalog: Catalog):
    assert {p.currency for p in catalog.products} == {"USD"}
    assert len({p.id for p in catalog.products}) == 40
    assert len({p.url for p in catalog.products}) == 40
