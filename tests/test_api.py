"""Phase 3 — the HTTP surface, exercised with FastAPI's TestClient (no network)."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from alfiq.api.app import app  # noqa: E402

client = TestClient(app)


def test_health_reports_catalog_provenance():
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["catalog_products"] == 40
    assert body["catalog_currency"] == "USD"
    assert len(body["snapshot_sha256"]) == 64
    assert body["default_provider"] == "offline"


def test_recommend_returns_the_same_contract_the_cli_writes():
    body = client.post(
        "/recommend",
        json={"query": "Bir spa işletmesi için 300 dolar bütçeyle 2 ürün öner"},
    ).json()
    assert body["match_status"] == "exact_match"
    assert len(body["recommendations"]) == 2
    assert body["budget_check"]["basket_total_check"]["within_total_budget"] is True
    assert body["budget_check"]["per_item_check"]["applicable"] is False
    assert body["meta"]["provider"] == "offline_heuristic"


def test_recommend_surfaces_clarification_rather_than_inventing_a_rate():
    body = client.post("/recommend", json={"query": "250 TL altında bir ürün öner"}).json()
    assert body["match_status"] == "clarification_required"
    assert body["clarification"]["reason_code"] == "unsupported_currency"
    assert body["recommendations"] == []
    assert body["meta"]["fx"]["rate"] is None


def test_recommend_says_no_when_the_catalog_cannot_serve_the_request():
    body = client.post("/recommend", json={"query": "bana bir laptop öner"}).json()
    assert body["match_status"] == "no_match"
    assert body["recommendations"] == []


def test_recommend_rejects_an_overlong_query():
    assert client.post("/recommend", json={"query": "x" * 5000}).status_code == 422


def test_products_paginates_and_filters():
    body = client.get("/products", params={"in_stock_only": True, "max_price_usd": 100}).json()
    assert body["total"] >= 1
    for row in body["products"]:
        assert row["stock"] == "IN_STOCK"
        assert row["price"]["min"] <= 100

    page = client.get("/products", params={"limit": 5, "offset": 0}).json()
    assert page["total"] == 40
    assert len(page["products"]) == 5


def test_products_exposes_ranges_honestly():
    body = client.get("/products", params={"limit": 40}).json()
    variant = next(p for p in body["products"] if p["id"] == "ALF-0027")
    assert variant["price"]["is_range"] is True
    assert "–" in variant["price"]["display"]


def test_products_never_hides_a_missing_rating():
    body = client.get("/products", params={"limit": 40}).json()
    unrated = next(p for p in body["products"] if p["id"] == "ALF-0026")
    assert unrated["rating"] is None
    assert unrated["review_count_state"] == "zero"
    unknown = next(p for p in body["products"] if p["id"] == "ALF-0025")
    assert unknown["review_count_state"] == "unknown"


def test_llm_provider_without_credentials_is_a_clear_503(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    response = client.post("/recommend", json={"query": "hediye", "provider": "llm"})
    assert response.status_code == 503
    assert "offline" in response.json()["detail"]
