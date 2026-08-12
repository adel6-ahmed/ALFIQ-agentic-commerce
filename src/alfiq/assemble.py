"""Deterministic basket assembly (§9.3).

Ranking individually and taking the first N silently breaks total budgets: two
individually top-ranked products can exceed the budget together while the second
and fourth form the best valid pair. So the optimiser searches *combinations*
over the complete scored shortlist and code — never the model — chooses.

With ~12 candidates, C(n, k) is trivial to enumerate. A documented cap keeps
that honest at larger sizes: above ``MAX_COMBINATIONS_EXHAUSTIVE`` the optimiser
falls back to a greedy pass and records ``assembly_strategy: "greedy"``.

Every ranking and selection step uses one explicit tie-break chain, otherwise
"deterministic" would be unverifiable across dict and set iteration order:

    highest total combined relevance
    -> highest aggregate rating confidence
    -> lowest basket total
    -> lexicographic product ids
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from math import comb

from .config import (
    DEFAULT_MAX_RESULTS,
    MAX_COMBINATIONS_EXHAUSTIVE,
    RELEVANCE_FLOOR,
)
from .models import BudgetPolicy, ScoredCandidate, UserIntent
from .pricing import basket_totals


@dataclass
class Excluded:
    candidate: ScoredCandidate
    reason: str


@dataclass
class AssemblyResult:
    selected: list[ScoredCandidate] = field(default_factory=list)
    excluded: list[Excluded] = field(default_factory=list)
    runners_up: list[ScoredCandidate] = field(default_factory=list)
    strategy: str = "none"
    combinations_evaluated: int = 0
    requested_count: int | None = None
    effective_max_results: int = DEFAULT_MAX_RESULTS
    notes: list[str] = field(default_factory=list)


def _sort_key(c: ScoredCandidate) -> tuple:
    return (
        -c.combined,
        -(c.product.rating_confidence or 0.0),
        c.product.price_min or 0.0,
        c.product.id,
    )


def _combo_key(combo: tuple[ScoredCandidate, ...]) -> tuple:
    """Tie-break key for a whole basket.

    The final `product ids` element is **defensive redundancy, not a live
    tie-break**: `pool.sort(key=_sort_key)` already ends with `product.id`, so
    the pool carries a total order and `combinations()` enumerates
    deterministically -- meaning two combos can never reach this last element
    with everything else equal. An independent audit confirmed that removing it
    changes no observable result. It is kept so that a future change to
    `_sort_key` cannot silently make basket selection order-dependent, and
    `test_combination_selection_is_stable_under_a_genuine_tie` pins the
    behaviour it protects.
    """
    totals = basket_totals([c.product for c in combo])
    return (
        -round(sum(c.combined for c in combo), 6),
        -round(sum(c.product.rating_confidence or 0.0 for c in combo), 6),
        totals.min_possible_total,
        tuple(sorted(c.product.id for c in combo)),
    )


def _basket_is_valid(
    combo: tuple[ScoredCandidate, ...], intent: UserIntent, policy: BudgetPolicy
) -> bool:
    """Basket-level hard constraints (§10.1 layer B)."""
    ids = [c.product.id for c in combo]
    if len(set(ids)) != len(ids):  # uniqueness: an unconditional system invariant
        return False
    limit = intent.basket.total_budget_usd
    if limit is not None:
        return basket_totals([c.product for c in combo]).under(limit, policy)
    return True


def assemble(
    candidates: list[ScoredCandidate],
    intent: UserIntent,
    policy: BudgetPolicy,
    *,
    relevance_floor: float = RELEVANCE_FLOOR,
    max_results: int = DEFAULT_MAX_RESULTS,
) -> AssemblyResult:
    result = AssemblyResult(
        requested_count=intent.requested_item_count,
        effective_max_results=max_results,
    )

    pool: list[ScoredCandidate] = []
    for c in candidates:
        # System invariant, not a user-derived constraint: an out-of-stock product
        # is never recommended, whether or not the request mentioned stock. A
        # discovery agent that recommends something unbuyable is simply wrong.
        if c.product.stock == "OUT_OF_STOCK":
            result.excluded.append(
                Excluded(c, "out of stock; never returned in recommendations")
            )
        elif c.combined < relevance_floor:
            result.excluded.append(
                Excluded(c, f"combined relevance {c.combined:.2f} is below the {relevance_floor:.2f} floor")
            )
        else:
            pool.append(c)

    # §11: when the request expresses a rating preference, a product with no
    # rating must not be recommended while rated options that satisfy the hard
    # constraints exist. It may still appear as a labelled alternative.
    if intent.parsed.soft_preferences.rating_preference:
        rated = [c for c in pool if c.product.rating is not None]
        if rated:
            for c in pool:
                if c.product.rating is None:
                    result.excluded.append(
                        Excluded(c, "no rating in the catalog while the request asks for a well-rated product")
                    )
            pool = rated

    pool.sort(key=_sort_key)
    if not pool:
        return result

    target = intent.requested_item_count if intent.requested_item_count is not None else min(
        max_results, len(pool)
    )
    target = max(1, min(target, len(pool)))

    for k in range(target, 0, -1):
        best, evaluated, strategy = _best_combination(pool, k, intent, policy)
        result.combinations_evaluated += evaluated
        if best is not None:
            result.selected = sorted(best, key=_sort_key)
            result.strategy = strategy
            chosen = {c.product.id for c in result.selected}
            result.runners_up = [c for c in pool if c.product.id not in chosen]
            if k < target:
                result.notes.append(
                    f"only {k} of {target} requested products could be delivered without "
                    "violating a hard constraint"
                )
            return result

    result.runners_up = list(pool)
    result.notes.append("no combination satisfied every basket-level hard constraint")
    return result


def _best_combination(
    pool: list[ScoredCandidate], k: int, intent: UserIntent, policy: BudgetPolicy
) -> tuple[tuple[ScoredCandidate, ...] | None, int, str]:
    n = len(pool)
    if k > n:
        return None, 0, "none"
    total = comb(n, k)
    if total <= MAX_COMBINATIONS_EXHAUSTIVE:
        best: tuple[ScoredCandidate, ...] | None = None
        best_key: tuple | None = None
        evaluated = 0
        for combo in combinations(pool, k):
            evaluated += 1
            if not _basket_is_valid(combo, intent, policy):
                continue
            key = _combo_key(combo)
            if best_key is None or key < best_key:
                best, best_key = combo, key
        return best, evaluated, "exhaustive"

    # Documented greedy fallback: take candidates in tie-broken order, keeping
    # any that still leave a valid basket. Recorded as `greedy` in metadata.
    chosen: list[ScoredCandidate] = []
    evaluated = 0
    for c in pool:
        trial = tuple(chosen + [c])
        evaluated += 1
        if _basket_is_valid(trial, intent, policy):
            chosen.append(c)
        if len(chosen) == k:
            break
    if len(chosen) == k:
        return tuple(chosen), evaluated, "greedy"
    return None, evaluated, "greedy"
