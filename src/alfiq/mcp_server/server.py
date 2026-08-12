"""Phase 2 — a small, working MCP server over the normalised catalog.

Why MCP suits agentic commerce, in one paragraph for the README: a storefront
that wants to be *discoverable and evaluable by AI assistants* otherwise needs a
bespoke integration per assistant. MCP inverts that — the shop publishes one
server, any compliant agent discovers the tools, negotiates capabilities, and
calls them. The same normalised `Product` contract that this pipeline consumes
internally becomes the public surface, so third-party agents get the cleaned,
validated data rather than scraping a product page.

Deliberately narrow. Five read-mostly tools, no elaborate architecture:

    search_products            filter/rank the catalog the way the agent does
    get_product                one normalised record, defects included
    list_categories            the canonical category vocabulary
    get_data_quality_report    the anomaly report as structured data
    validate_recommendations   re-check a set of ids against the catalog

``validate_recommendations`` is the interesting one: it lets a *foreign* agent
submit its own picks and have this system's deterministic guarantees applied to
them — existence, stock, per-item cap, total budget, uniqueness — which is the
part an LLM cannot be trusted to do for itself.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from ..config import RELEVANCE_FLOOR, SHORTLIST_SIZE
from ..intent import parse_intent
from ..lexicon import get_lexicon
from ..pipeline import Catalog
from ..pricing import basket_totals, format_price_display, qualifying_price
from ..quality import build_report
from ..retrieve import retrieve

SERVER_NAME = "alfiq-catalog"
SERVER_VERSION = "1.0.0"


def _product_view(p) -> dict[str, Any]:
    """The agent-facing projection: cleaned values, plus what needed cleaning."""
    return {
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
        "defects": list(p.defects),
        "source": p.source,
    }


def build_server(catalog: Catalog | None = None) -> MCPServer:
    """Construct the server. Injectable catalog so tests need no file system."""
    catalog = catalog or Catalog.load()
    products = catalog.products
    by_id = {p.id: p for p in products}
    lex = get_lexicon()

    server = MCPServer(
        name=SERVER_NAME,
        version=SERVER_VERSION,
        instructions=(
            "Read-only access to the ALFIQ Copper catalog snapshot, already "
            "normalised and validated. Prices are USD. Never assume an exchange "
            "rate; a non-USD budget is a clarification, not a conversion."
        ),
    )

    @server.tool(
        name="search_products",
        description=(
            "Search the catalog with the same deterministic filter and lexical "
            "scoring the agent uses. Turkish or English. Returns ranked products "
            "with their relevance score."
        ),
    )
    def search_products(
        query: str,
        limit: int = SHORTLIST_SIZE,
        in_stock_only: bool = False,
        max_price_usd: float | None = None,
    ) -> dict[str, Any]:
        intent = parse_intent(query, lex)
        if in_stock_only:
            intent.parsed.hard_constraints.per_product.requires_in_stock = True
        if max_price_usd is not None:
            intent.parsed.hard_constraints.per_product.max_price_per_item_usd = max_price_usd
        result = retrieve(
            products, intent, lex.analyze(query), "optimistic_disclosed",
            shortlist_size=max(1, min(int(limit), 40)), lexicon=lex,
        )
        return {
            "query": query,
            "language": intent.language,
            "considered": result.considered,
            "eligible": result.eligible,
            "unsatisfiable_terms": result.unsatisfiable,
            "results": [
                {
                    **_product_view(c.product),
                    "lexical_relevance": c.lexical,
                    "matched_on": c.matched_on,
                    "matched_terms": c.matched_terms,
                }
                for c in result.shortlist
            ],
        }

    @server.tool(
        name="get_product",
        description="One normalised catalog record by id, including its defect list.",
    )
    def get_product(product_id: str) -> dict[str, Any]:
        product = by_id.get(product_id.strip())
        if product is None:
            return {"found": False, "id": product_id, "error": "no such product in the catalog"}
        return {"found": True, **_product_view(product)}

    @server.tool(
        name="list_categories",
        description="The canonical category vocabulary, with product counts.",
    )
    def list_categories() -> dict[str, Any]:
        counts: dict[str, int] = {}
        inferred: dict[str, int] = {}
        for p in products:
            if p.category_canonical:
                counts[p.category_canonical] = counts.get(p.category_canonical, 0) + 1
            elif p.category_inferred:
                inferred[p.category_inferred] = inferred.get(p.category_inferred, 0) + 1
        return {
            "catalog_currency": catalog.snapshot.currency,
            "categories": [
                {"name": name, "product_count": count}
                for name, count in sorted(counts.items())
            ],
            "inferred_only": [
                {"name": name, "product_count": count}
                for name, count in sorted(inferred.items())
            ],
        }

    @server.tool(
        name="get_data_quality_report",
        description=(
            "The anomaly and normalisation report for the snapshot: defect counts, "
            "category and stock inconsistencies, and category-relative price outliers."
        ),
    )
    def get_data_quality_report(section: str | None = None) -> dict[str, Any]:
        report = build_report(catalog.snapshot, products)
        if section:
            if section not in report:
                return {"error": f"unknown section {section!r}", "sections": sorted(report)}
            return {section: report[section]}
        return report

    @server.tool(
        name="validate_recommendations",
        description=(
            "Apply this system's deterministic guarantees to a set of product ids "
            "chosen elsewhere: existence, stock, per-item cap, total budget, "
            "uniqueness and recomputed totals. Returns a per-check verdict."
        ),
    )
    def validate_recommendations(
        product_ids: list[str],
        requires_in_stock: bool = False,
        max_price_per_item_usd: float | None = None,
        total_budget_usd: float | None = None,
        budget_policy: str = "optimistic_disclosed",
    ) -> dict[str, Any]:
        policy = "conservative" if budget_policy == "conservative" else "optimistic_disclosed"
        ids = [str(i).strip() for i in product_ids]
        unknown = [i for i in ids if i not in by_id]
        known = [by_id[i] for i in ids if i in by_id]
        violations: list[str] = []

        if unknown:
            violations.append(f"unknown product ids: {', '.join(unknown)}")
        if len(set(ids)) != len(ids):
            violations.append("the same product appears more than once")
        # System invariant: an out-of-stock product is never recommendable,
        # whether or not the caller asked for a stock check.
        out_of_stock = [p.id for p in known if p.stock == "OUT_OF_STOCK"]
        if out_of_stock:
            violations.append(f"out of stock, never recommendable: {', '.join(out_of_stock)}")
        if requires_in_stock:
            bad = [p.id for p in known if p.stock == "UNKNOWN"]
            if bad:
                violations.append(f"stock state not confirmed: {', '.join(bad)}")
        if max_price_per_item_usd is not None:
            bad = [
                p.id for p in known
                if (qualifying_price(p, policy) or 0.0) > max_price_per_item_usd + 1e-9
            ]
            if bad:
                violations.append(
                    f"over the {max_price_per_item_usd:g} USD per-item cap under {policy}: "
                    + ", ".join(bad)
                )

        totals = basket_totals(known)
        within_total = None
        if total_budget_usd is not None:
            within_total = totals.under(total_budget_usd, policy)
            if not within_total:
                violations.append(
                    f"the set exceeds the {total_budget_usd:g} USD total budget under {policy}"
                )

        return {
            "valid": not violations,
            "violations": violations,
            "checked": [p.id for p in known],
            "unknown_ids": unknown,
            "budget_policy": policy,
            "per_item_check": {
                "applicable": max_price_per_item_usd is not None,
                "cap_usd": max_price_per_item_usd,
                "all_items_within_cap": (
                    None if max_price_per_item_usd is None or not known
                    else all(
                        (qualifying_price(p, policy) or 0.0) <= max_price_per_item_usd + 1e-9
                        for p in known
                    )
                ),
            },
            "basket_total_check": {
                "applicable": total_budget_usd is not None,
                "limit_usd": total_budget_usd,
                "within_total_budget": within_total,
            },
            "sum_basis": totals.sum_basis,
            "min_possible_total": totals.min_possible_total,
            "max_possible_total": totals.max_possible_total,
            "relevance_floor": RELEVANCE_FLOOR,
        }

    return server


def main() -> None:  # pragma: no cover - process entry point
    import anyio

    anyio.run(build_server().run_stdio_async)


if __name__ == "__main__":  # pragma: no cover
    main()
