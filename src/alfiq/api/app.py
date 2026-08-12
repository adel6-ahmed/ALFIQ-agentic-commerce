"""Phase 3 — a thin HTTP surface over the same pipeline.

No business logic lives here. The API is a transport: it parses a request,
delegates to :class:`alfiq.pipeline.Pipeline`, and returns the *same* validated
contract the CLI writes to disk, so an HTTP consumer and a file consumer can
never diverge.

Offline by default: with no credentials the service answers every request using
``OfflineRecommendationStrategy`` and says so in ``meta.provider``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from ..config import DEFAULT_BUDGET_POLICY, MAX_QUERY_CHARS
from ..llm.anthropic_provider import RealLLMProvider
from ..llm.strategies import LLMScoringStrategy, OfflineRecommendationStrategy
from ..models import RecommendationResponse
from ..pipeline import Catalog, Pipeline
from ..pricing import format_price_display
from ..quality import build_report

app = FastAPI(
    title="ALFIQ Agentic Commerce API",
    version="1.0.0",
    description=(
        "Product discovery over the frozen ALFIQ Copper catalog snapshot. "
        "Deterministic code holds final authority over every product fact."
    ),
)


@lru_cache(maxsize=1)
def get_catalog() -> Catalog:
    return Catalog.load()


def _strategy(provider: str):
    if provider == "llm":
        real = RealLLMProvider()
        if not real.available:
            raise HTTPException(
                status_code=503,
                detail=(
                    "No LLM credentials are configured on this service. "
                    "Use provider=offline for the credential-free path."
                ),
            )
        return LLMScoringStrategy(real)
    return OfflineRecommendationStrategy()


class RecommendRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=MAX_QUERY_CHARS,
                       description="Free-text request, Turkish or English")
    provider: Literal["offline", "llm"] = "offline"
    budget_policy: Literal["optimistic_disclosed", "conservative"] = DEFAULT_BUDGET_POLICY
    max_results: int = Field(3, ge=1, le=10,
                             description="Ceiling when the request states no count")


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    catalog_products: int
    snapshot_date: str | None
    snapshot_sha256: str
    catalog_currency: str
    llm_configured: bool
    default_provider: Literal["offline", "llm"]


@app.get("/health", response_model=HealthResponse, summary="Liveness and catalog provenance")
def health() -> HealthResponse:
    catalog = get_catalog()
    return HealthResponse(
        status="ok",
        version=app.version,
        catalog_products=len(catalog.products),
        snapshot_date=catalog.snapshot.snapshot_date,
        snapshot_sha256=catalog.snapshot.sha256,
        catalog_currency=catalog.snapshot.currency,
        llm_configured=bool(os.environ.get("ANTHROPIC_API_KEY")),
        default_provider="offline",
    )


@app.post("/recommend", response_model=RecommendationResponse,
          summary="Free-text request -> validated structured recommendations")
def recommend(request: RecommendRequest) -> RecommendationResponse:
    pipeline = Pipeline(
        get_catalog(),
        _strategy(request.provider),
        policy=request.budget_policy,
        max_results=request.max_results,
    )
    return pipeline.run(request.query)


@app.get("/products", summary="The normalised catalog an agent or a WMS can consume")
def products(
    category: str | None = Query(None, description="Filter by canonical category"),
    in_stock_only: bool = Query(False),
    max_price_usd: float | None = Query(None, ge=0),
    limit: int = Query(40, ge=1, le=40),
    offset: int = Query(0, ge=0),
) -> dict:
    rows = get_catalog().products
    if category:
        rows = [p for p in rows if (p.category_canonical or p.category_inferred) == category]
    if in_stock_only:
        rows = [p for p in rows if p.stock == "IN_STOCK"]
    if max_price_usd is not None:
        rows = [p for p in rows if p.price_min is not None and p.price_min <= max_price_usd]
    total = len(rows)
    page = sorted(rows, key=lambda p: p.id)[offset : offset + limit]
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "catalog_currency": get_catalog().snapshot.currency,
        "snapshot_sha256": get_catalog().snapshot.sha256,
        "products": [
            {
                "id": p.id,
                "name": p.name,
                "url": p.url,
                "price": {
                    "min": p.price_min,
                    "max": p.price_max,
                    "is_range": p.price_is_range,
                    "currency": p.currency,
                    "display": format_price_display(p.price_min, p.price_max, p.currency),
                },
                "stock": p.stock,
                "category_canonical": p.category_canonical,
                "category_inferred": p.category_inferred,
                "rating": p.rating,
                "review_count": p.review_count,
                "review_count_state": p.review_count_state,
                "rating_confidence": p.rating_confidence,
                "defects": p.defects,
            }
            for p in page
        ],
    }


@app.get("/data-quality", summary="The normalisation and anomaly report")
def data_quality() -> dict:
    catalog = get_catalog()
    return build_report(catalog.snapshot, catalog.products)
