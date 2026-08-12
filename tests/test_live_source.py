"""Phase 4 — the optional live catalog source.

Everything here runs **offline by default**. The Shopify payload is injected
through ``client_factory``, so the mapping, the failure paths and the fallback
guarantee are all tested without a network. The two tests that genuinely reach
``alfiqcopper.com`` are marked ``@pytest.mark.integration`` and are deselected by
default (see ``addopts`` in ``pyproject.toml``); run them with:

    python -m pytest -m integration

The case study is explicit that grading always happens on the frozen snapshot
because live data varies, so the central assertion in this file is not "live
data is correct" -- it is **"live data can never damage a run"**.
"""

from __future__ import annotations

import pytest

from alfiq.live import (
    ALLOWED_ENDPOINTS,
    COLLECTION_ENDPOINT,
    PRODUCTS_ENDPOINT,
    LiveCatalogLoader,
    load_live_catalog,
    shopify_to_record,
)
from alfiq.pipeline import Catalog, Pipeline


def payload(*products: dict) -> callable:
    return lambda url: {"products": list(products)}


def shopify_product(pid: int = 991, **overrides) -> dict:
    product = {
        "id": pid,
        "title": "Handmade Copper Sauna Bucket & Ladle Set",
        "handle": "copper-sauna-bucket",
        "product_type": "Spa & Wellness",
        "variants": [{"price": "148.00", "available": True}],
    }
    product.update(overrides)
    return product


# ------------------------------------------------------- permitted endpoints
def test_only_the_two_permitted_endpoints_are_accepted():
    """No HTML scraping, and no endpoint the case study did not authorise."""
    LiveCatalogLoader(PRODUCTS_ENDPOINT)
    LiveCatalogLoader(COLLECTION_ENDPOINT)
    for forbidden in (
        "https://alfiqcopper.com/",
        "https://alfiqcopper.com/collections/all",
        "https://example.com/products.json",
    ):
        with pytest.raises(ValueError, match="not permitted"):
            LiveCatalogLoader(forbidden)


def test_the_allowed_list_is_exactly_the_two_documented_urls():
    assert set(ALLOWED_ENDPOINTS) == {PRODUCTS_ENDPOINT, COLLECTION_ENDPOINT}
    assert all(u.endswith("products.json") or "products.json?" in u for u in ALLOWED_ENDPOINTS)


# -------------------------------------------------------------- the mapping
def test_variants_collapse_into_the_snapshot_price_shape():
    record = shopify_to_record(
        shopify_product(variants=[
            {"price": "88.00", "available": True},
            {"price": "118.00", "available": False},
        ])
    )
    assert record["price"] == 88.0
    assert record["price_max"] == 118.0


def test_a_single_variant_product_has_no_price_max():
    record = shopify_to_record(shopify_product())
    assert record["price"] == 148.0
    assert record["price_max"] is None


def test_a_product_is_in_stock_when_any_variant_is_available():
    available = shopify_to_record(shopify_product(variants=[
        {"price": "10.00", "available": False},
        {"price": "20.00", "available": True},
    ]))
    assert available["stock_status"] == "in_stock"
    sold_out = shopify_to_record(shopify_product(variants=[{"price": "10.00", "available": False}]))
    assert sold_out["stock_status"] == "out_of_stock"


def test_absent_availability_is_unknown_rather_than_assumed_in_stock():
    record = shopify_to_record(shopify_product(variants=[{"price": "10.00"}]))
    assert record["stock_status"] == "unknown"


def test_live_ids_are_namespaced_so_they_cannot_collide_with_snapshot_ids(real_catalog):
    record = shopify_to_record(shopify_product(pid=1))
    assert record["id"].startswith("LIVE-")
    assert record["id"] not in {p.id for p in real_catalog.products}


def test_an_incomplete_payload_is_skipped_not_guessed():
    assert shopify_to_record({"id": 5}) is None          # no title
    assert shopify_to_record({"title": "Mug"}) is None    # no id


# ------------------------------------------ no fabricated ratings, ever
def test_live_products_never_receive_an_invented_rating():
    """products.json carries no rating. Missing must stay missing."""
    result = load_live_catalog(client_factory=payload(shopify_product()))
    assert result.ok
    product = result.products[0]
    assert product.rating is None
    assert product.review_count is None
    assert product.rating_confidence is None


def test_live_review_state_is_unknown_and_not_merged_with_zero():
    """'No reviews recorded' and 'we cannot see reviews' are different facts."""
    result = load_live_catalog(client_factory=payload(shopify_product()))
    product = result.products[0]
    assert product.review_count_state == "unknown"
    assert product.review_count_state != "zero"
    assert "live_rating_unavailable" in product.defects


def test_live_products_go_through_the_same_normalisation_as_the_snapshot():
    """Same parsers, same defect vocabulary -- no parallel code path."""
    result = load_live_catalog(client_factory=payload(
        shopify_product(title="   Padded Name   ", variants=[
            {"price": "88.00", "available": True},
            {"price": "118.00", "available": False},
        ])
    ))
    product = result.products[0]
    assert product.name == "Padded Name"
    assert "name_whitespace" in product.defects
    assert "price_range" in product.defects
    assert product.price_is_range is True
    assert product.source == "live"


# ------------------------------------------------- failure never breaks a run
@pytest.mark.parametrize(
    "factory,expected",
    [
        (lambda url: (_ for _ in ()).throw(RuntimeError("connection reset")), "live fetch failed"),
        (lambda url: {"no_products_key": []}, "no 'products' array"),
        (lambda url: {"products": []}, "no usable products"),
        (lambda url: {"products": [{"broken": True}, "junk", None]}, "no usable products"),
    ],
)
def test_every_live_failure_mode_degrades_to_the_snapshot(factory, expected):
    catalog = Catalog.load_live(client_factory=factory)
    assert catalog.origin == "snapshot"
    assert len(catalog.products) == 40, "a live failure must leave a fully working run"
    assert expected in catalog.live_status
    assert all(p.source == "snapshot" for p in catalog.products)


def test_a_live_failure_still_answers_the_official_query_correctly():
    """The end-to-end guarantee: degradation is invisible in the result quality."""
    catalog = Catalog.load_live(client_factory=lambda url: (_ for _ in ()).throw(OSError("down")))
    response = Pipeline(catalog).run("Bir spa işletmesi için 300 dolar bütçeyle 2 ürün öner")
    assert response.match_status == "exact_match"
    assert [r.id for r in response.recommendations] == ["ALF-0013", "ALF-0014"]
    assert response.meta.catalog_source == "snapshot"


def test_a_successful_live_load_is_labelled_live_and_never_claims_snapshot():
    catalog = Catalog.load_live(client_factory=payload(shopify_product(), shopify_product(992)))
    assert catalog.origin == "live"
    assert "live source ok" in catalog.live_status
    assert all(p.source == "live" for p in catalog.products)


def test_the_snapshot_remains_the_graded_source_even_when_live_succeeds():
    """Evaluation provenance is never silently reassigned to live data."""
    catalog = Catalog.load_live(client_factory=payload(shopify_product()))
    assert catalog.snapshot.sha256  # the frozen snapshot is still loaded and checksummed
    assert catalog.snapshot.actual_product_count == 40


# ----------------------------------------------------- opt-in network tests
@pytest.mark.integration
def test_live_products_endpoint_is_reachable_and_parses():
    """Opt-in: `python -m pytest -m integration`. Requires network."""
    result = load_live_catalog(PRODUCTS_ENDPOINT)
    if not result.ok:
        pytest.skip(f"live endpoint unavailable: {result.error}")
    assert result.raw_count > 0
    assert result.products
    for product in result.products:
        assert product.price_min is None or product.price_min > 0
        assert product.rating is None, "products.json has no ratings; none may be invented"
        assert product.url.startswith("https://alfiqcopper.com/")


@pytest.mark.integration
def test_live_collection_endpoint_is_reachable_and_parses():
    """Opt-in: the second permitted endpoint."""
    result = load_live_catalog(COLLECTION_ENDPOINT)
    if not result.ok:
        pytest.skip(f"live endpoint unavailable: {result.error}")
    assert result.products
    assert all(p.source == "live" for p in result.products)


# --------------------------------------------------- provenance never lies
def test_a_live_run_never_claims_snapshot_provenance():
    """`catalog_source` must describe what was actually searched.

    Found by inspecting a real `--source live` run: the output reported
    `catalog_source: "snapshot"` alongside 250 LIVE- products and the frozen
    file's checksum. That is the same false-provenance claim the `outputs/llm/`
    rule exists to prevent, so it is now asserted here.
    """
    catalog = Catalog.load_live(client_factory=payload(shopify_product()))
    response = Pipeline(catalog).run("spa için ürün")
    assert response.meta.catalog_source == "live"
    # A checksum of the frozen file says nothing about live rows.
    assert response.meta.snapshot_sha256 is None
    assert "live source ok" in (response.meta.live_status or "")


def test_a_snapshot_run_still_reports_its_checksum():
    response = Pipeline(Catalog.load()).run("spa için ürün")
    assert response.meta.catalog_source == "snapshot"
    assert response.meta.snapshot_sha256
    assert response.meta.live_status is None


def test_a_degraded_run_reports_snapshot_provenance_and_says_why():
    """Degradation is honest in both directions: it IS a snapshot run now."""
    catalog = Catalog.load_live(client_factory=lambda url: (_ for _ in ()).throw(OSError("down")))
    response = Pipeline(catalog).run("spa için ürün")
    assert response.meta.catalog_source == "snapshot"
    assert response.meta.snapshot_sha256
    assert "unavailable" in (response.meta.live_status or "")
