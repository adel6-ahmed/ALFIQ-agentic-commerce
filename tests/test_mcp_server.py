"""Phase 2 — MCP server tested at the tool level.

These tests drive the server through a real **in-process SDK client session**
(``mcp.Client``), not by calling the Python functions directly: the tools are
exercised over the protocol, including tool discovery and JSON result parsing.
That is what earns the `Implemented — automatically tested` label for MCP; a
desktop-client screenshot is not required and is not claimed anywhere.
"""

from __future__ import annotations

import json

import anyio
import pytest

from alfiq.mcp_server.server import build_server

EXPECTED_TOOLS = {
    "search_products",
    "get_product",
    "list_categories",
    "get_data_quality_report",
    "validate_recommendations",
}


def call(tool: str, arguments: dict | None = None) -> dict:
    """Open an in-process client session, call one tool, return parsed JSON."""

    async def _run() -> dict:
        from mcp import Client

        async with Client(build_server(), raise_exceptions=True) as client:
            result = await client.call_tool(tool, arguments or {})
            for block in result.content:
                if getattr(block, "type", None) == "text":
                    return json.loads(block.text)
            raise AssertionError(f"tool {tool} returned no text content")

    return anyio.run(_run)


def list_tools() -> set[str]:
    async def _run() -> set[str]:
        from mcp import Client

        async with Client(build_server(), raise_exceptions=True) as client:
            listing = await client.list_tools()
            return {t.name for t in listing.tools}

    return anyio.run(_run)


# ----------------------------------------------------------------- discovery
def test_the_server_advertises_exactly_the_documented_tools():
    assert list_tools() == EXPECTED_TOOLS


# ------------------------------------------------------------------- lookups
def test_get_product_returns_a_normalised_record():
    product = call("get_product", {"product_id": "ALF-0037"})
    assert product["found"] is True
    # ALF-0037 combines a string price with a non-null price_max.
    assert product["price"]["min"] == 302.0
    assert product["price"]["max"] == 723.71
    assert product["price"]["is_range"] is True
    assert "–" in product["price"]["display"]
    assert product["rating"] is None
    assert "price_parsed_from_string" in product["defects"]


def test_get_product_never_invents_a_missing_product():
    payload = call("get_product", {"product_id": "ALF-9999"})
    assert payload["found"] is False
    assert payload["id"] == "ALF-9999"
    assert "error" in payload


def test_list_categories_separates_inferred_categories():
    payload = call("list_categories")
    names = {c["name"] for c in payload["categories"]}
    assert "Spa & Wellness" in names
    assert "Copper Drinkware" in names
    # ALF-0016 had a null category; its inferred value must not be silently
    # merged into the real category counts.
    inferred = {c["name"] for c in payload["inferred_only"]}
    assert inferred == {"Copper Drinkware"}
    assert payload["catalog_currency"] == "USD"


def test_search_products_accepts_turkish_and_ranks_deterministically():
    payload = call("search_products", {"query": "türk kahvesi", "limit": 5})
    assert payload["language"] in {"tr", "en"}
    ids = [r["id"] for r in payload["results"]]
    assert ids[0] == "ALF-0027"
    assert payload["results"][0]["lexical_relevance"] >= payload["results"][-1]["lexical_relevance"]


def test_search_products_honours_stock_and_price_filters():
    payload = call(
        "search_products",
        {"query": "bakır", "limit": 40, "in_stock_only": True, "max_price_usd": 100.0},
    )
    assert payload["results"]
    for row in payload["results"]:
        assert row["stock"] == "IN_STOCK"
        assert row["price"]["min"] <= 100.0


def test_data_quality_report_is_served_whole():
    payload = call("get_data_quality_report")
    assert payload["envelope"]["actual_product_count"] == 40
    assert payload["normalization_defects"]["counts"]["price_range"] == 13


# ------------------------------------------------------- authoritative check
def test_validate_recommendations_accepts_a_valid_basket():
    payload = call(
        "validate_recommendations",
        {"product_ids": ["ALF-0013", "ALF-0014"], "total_budget_usd": 300.0},
    )
    assert payload["valid"] is True
    assert payload["violations"] == []
    assert payload["min_possible_total"] == 276.0
    assert payload["basket_total_check"]["within_total_budget"] is True
    assert payload["per_item_check"]["applicable"] is False


def test_validate_recommendations_rejects_an_unknown_id():
    payload = call("validate_recommendations", {"product_ids": ["ALF-0001", "ALF-4242"]})
    assert payload["valid"] is False
    assert payload["unknown_ids"] == ["ALF-4242"]
    assert any("unknown product ids" in v for v in payload["violations"])


def test_validate_recommendations_rejects_a_duplicate():
    payload = call("validate_recommendations", {"product_ids": ["ALF-0001", "ALF-0001"]})
    assert payload["valid"] is False
    assert any("more than once" in v for v in payload["violations"])


def test_validate_recommendations_rejects_an_out_of_stock_product():
    payload = call("validate_recommendations", {"product_ids": ["ALF-0022"]})
    assert payload["valid"] is False
    assert any("out of stock" in v for v in payload["violations"])


def test_validate_recommendations_never_compares_a_total_to_a_per_item_cap():
    """Three products at $70/$80/$90 pass a $100 cap; $240 is not the test."""
    payload = call(
        "validate_recommendations",
        {"product_ids": ["ALF-0021", "ALF-0029", "ALF-0032"], "max_price_per_item_usd": 100.0},
    )
    assert payload["per_item_check"]["all_items_within_cap"] is True
    assert payload["basket_total_check"]["applicable"] is False
    assert payload["basket_total_check"]["within_total_budget"] is None
    assert payload["min_possible_total"] > 100.0  # $246 total, never compared to the $100 cap
    assert payload["valid"] is True


def test_the_budget_policy_changes_the_qualifying_price_for_a_variant():
    """ALF-0027 is $88–$118: it fits a $100 cap optimistically, not conservatively."""
    optimistic = call(
        "validate_recommendations",
        {"product_ids": ["ALF-0027"], "max_price_per_item_usd": 100.0,
         "budget_policy": "optimistic_disclosed"},
    )
    conservative = call(
        "validate_recommendations",
        {"product_ids": ["ALF-0027"], "max_price_per_item_usd": 100.0,
         "budget_policy": "conservative"},
    )
    assert optimistic["valid"] is True
    assert conservative["valid"] is False
    assert any("per-item cap" in v for v in conservative["violations"])
