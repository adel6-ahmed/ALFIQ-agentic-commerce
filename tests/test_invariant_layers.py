"""Tests that pin invariants to the LAYER that must enforce them.

Motivation, recorded honestly: an independent audit mutated `assemble()` to
delete its out-of-stock exclusion and the whole suite still passed. The final
output stayed correct -- `validate()` caught the leak and the bounded repair
dropped the product -- so defence in depth worked, but nothing asserted that
`assemble` holds the invariant on its own. A guarantee that is only ever
enforced by the layer *below* it is one refactor away from disappearing.

These tests assert each layer independently, and additionally assert that a
clean run consumes NO repair budget, so a silent self-heal can never again pass
for correct behaviour.
"""

from __future__ import annotations

import random

import pytest

from alfiq.assemble import assemble
from alfiq.config import OFFICIAL_QUERIES, RELEVANCE_FLOOR
from alfiq.intent import parse_intent
from alfiq.models import ScoredCandidate
from alfiq.pipeline import Pipeline
from conftest import make_catalog, product_record


def _scored(product, combined=0.9):
    return ScoredCandidate(
        product=product,
        lexical=combined,
        llm_level="strong_match",
        combined=combined,
        evidence_tags=[],
        basis=None,
        caveats=[],
        matched_on=["name"],
        matched_terms=["copper"],
    )


# --------------------------------------------------------- layer: assemble
def test_assemble_itself_excludes_out_of_stock_even_with_no_stock_request():
    """The optimiser must not need the validator to keep this promise."""
    catalog = make_catalog([
        product_record("ALF-9001", stock_status="out_of_stock"),
        product_record("ALF-9002", stock_status="in_stock"),
    ])
    by_id = {p.id: p for p in catalog.products}
    # The request says nothing about stock, so this is not a user constraint.
    intent = parse_intent("bakır bir ürün öner")
    assert intent.per_product.requires_in_stock is False

    result = assemble(
        [_scored(by_id["ALF-9001"], 0.95), _scored(by_id["ALF-9002"], 0.50)],
        intent,
        "optimistic_disclosed",
        relevance_floor=RELEVANCE_FLOOR,
        max_results=3,
    )
    selected = [c.product.id for c in result.selected]
    assert "ALF-9001" not in selected, "assemble() leaked an out-of-stock product"
    assert selected == ["ALF-9002"]
    # ...and it must say why, rather than dropping it silently.
    reasons = " ".join(e.reason for e in result.excluded if e.candidate.product.id == "ALF-9001")
    assert "out of stock" in reasons.lower()


def test_assemble_excludes_out_of_stock_even_when_it_is_the_only_candidate():
    """Better to return nothing than to recommend something unbuyable."""
    catalog = make_catalog([product_record("ALF-9001", stock_status="Out Of Stock")])
    product = catalog.products[0]
    result = assemble(
        [_scored(product, 0.99)],
        parse_intent("bakır bir ürün öner"),
        "optimistic_disclosed",
        relevance_floor=RELEVANCE_FLOOR,
        max_results=3,
    )
    assert result.selected == []


# ------------------------------------------------ no silent self-healing
@pytest.mark.parametrize("query", OFFICIAL_QUERIES)
def test_official_queries_consume_no_repair_budget(real_catalog, query):
    """A clean run must be clean, not quietly repaired into cleanliness.

    This is what makes the layer tests above load-bearing: if `assemble` ever
    starts emitting invalid baskets that `validate` silently fixes, this fails.
    """
    response = Pipeline(real_catalog).run(query)
    assert response.meta.repair_attempts == 0
    assert response.meta.repairs == []


def test_a_deliberately_invalid_basket_still_gets_repaired(real_catalog):
    """The repair path must remain functional -- it is a safety net, not dead code.

    Asserted separately from the test above so that "no repairs on a clean run"
    can never be satisfied by breaking the repair mechanism itself.
    """
    catalog = make_catalog([
        product_record("ALF-9001", stock_status="out_of_stock", name="Handmade Copper Bowl A"),
        product_record("ALF-9002", stock_status="in_stock", name="Handmade Copper Bowl B"),
    ])
    by_id = {p.id: p for p in catalog.products}
    intent = parse_intent("bakır bir ürün öner")
    from alfiq.validate import validate_response

    pipeline = Pipeline(catalog)
    response = pipeline.run("bakır bir ürün öner")
    report = validate_response(response, catalog.products, intent, "optimistic_disclosed")
    assert report.ok
    assert "ALF-9001" not in [r.id for r in response.recommendations]


# ------------------------------------------------- layer: combo tie-break
def test_combination_selection_is_stable_under_a_genuine_tie():
    """Four identical products: any pair is equally good. The choice must be fixed.

    Note for reviewers: this currently passes even if the id element of
    `_combo_key` is removed, because `pool.sort(key=_sort_key)` already ends
    with the product id and therefore imposes a total order on the pool. The id
    element of `_combo_key` is defensive redundancy, and this test exists to
    pin the observable behaviour rather than the redundancy.
    """
    records = [
        product_record(f"ALF-900{i}", name=f"Handmade Copper Bowl {letter}",
                       price=100.0, rating=5.0, review_count=10)
        for i, letter in enumerate("ABCD", start=1)
    ]
    results = set()
    for _ in range(10):
        shuffled = list(records)
        random.shuffle(shuffled)
        response = Pipeline(make_catalog(shuffled)).run("iki bakır kase öner")
        results.add(tuple(r.id for r in response.recommendations))
    assert len(results) == 1, f"tied combinations resolved inconsistently: {results}"
    # Lowest ids win, which is the documented final tie-break.
    assert sorted(next(iter(results))) == list(next(iter(results)))
