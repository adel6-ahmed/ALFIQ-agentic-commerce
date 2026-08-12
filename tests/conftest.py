"""Shared fixtures. No test in the default suite touches the network."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from alfiq.ingest import Snapshot  # noqa: E402
from alfiq.llm.strategies import OfflineRecommendationStrategy  # noqa: E402
from alfiq.normalize import normalize_catalog  # noqa: E402
from alfiq.pipeline import Catalog, Pipeline  # noqa: E402


@pytest.fixture(scope="session")
def real_catalog() -> Catalog:
    return Catalog.load()


@pytest.fixture(scope="session")
def offline_pipeline(real_catalog: Catalog) -> Pipeline:
    return Pipeline(real_catalog, OfflineRecommendationStrategy())


def product_record(pid: str, **overrides) -> dict:
    """A clean synthetic catalog row; override exactly the field under test."""
    record = {
        "id": pid,
        "name": f"Handmade Copper Bowl {pid}",
        "url": f"https://alfiqcopper.com/products/{pid.lower()}",
        "price": 100.0,
        "price_max": None,
        "currency": "USD",
        "stock_status": "in_stock",
        "category": "Home Accessories",
        "rating": 4.9,
        "review_count": 10,
    }
    record.update(overrides)
    return record


def make_catalog(records: list[dict]) -> Catalog:
    """Build a Catalog from synthetic records, bypassing the frozen snapshot."""
    products, details = normalize_catalog(records, "USD")
    snapshot = Snapshot(
        source="synthetic fixture",
        snapshot_date="2026-01-01",
        currency="USD",
        declared_product_count=len(records),
        note=None,
        records=records,
        sha256="synthetic",
        path=Path("synthetic"),
    )
    return Catalog(snapshot=snapshot, products=products, defect_details=details)


def make_pipeline(records: list[dict], **kwargs) -> Pipeline:
    return Pipeline(make_catalog(records), OfflineRecommendationStrategy(), **kwargs)


@pytest.fixture
def build_pipeline():
    return make_pipeline


@pytest.fixture
def build_catalog():
    return make_catalog
