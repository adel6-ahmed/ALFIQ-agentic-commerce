"""Every price string and every total in the system is produced here.

Two rules this module exists to enforce:

* a range price is never displayed as a single number (``"$245.70 – $395.70"``,
  not ``"$245.70"``);
* the LLM never performs price arithmetic. All of it is here, in code, unit
  tested, and re-computed during validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .models import BudgetPolicy, Product, SumBasis

_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "TRY": "₺"}
#: U+2013 EN DASH, with hair spaces, matching standard "from $X" storefront style.
RANGE_SEPARATOR = " – "


def format_amount(amount: float, currency: str = "USD") -> str:
    """``456.0, "USD" -> "$456.00"``. Unknown currencies fall back to a suffix."""
    symbol = _SYMBOLS.get(currency.upper())
    if symbol:
        return f"{symbol}{amount:,.2f}"
    return f"{amount:,.2f} {currency.upper()}"


def format_price_display(
    price_min: float | None, price_max: float | None, currency: str = "USD"
) -> str:
    """The single deterministic price formatter used everywhere in the output."""
    if price_min is None:
        return "price unavailable"
    if price_max is None or price_max <= price_min:
        return format_amount(price_min, currency)
    return f"{format_amount(price_min, currency)}{RANGE_SEPARATOR}{format_amount(price_max, currency)}"


def qualifying_price(product: Product, policy: BudgetPolicy) -> float | None:
    """The price a per-item cap is compared against under ``policy``."""
    if product.price_min is None:
        return None
    if policy == "conservative":
        return product.price_max if product.price_max is not None else product.price_min
    return product.price_min


@dataclass(frozen=True)
class BasketTotals:
    min_possible_total: float
    max_possible_total: float
    sum_basis: SumBasis

    def under(self, limit: float, policy: BudgetPolicy) -> bool:
        value = self.max_possible_total if policy == "conservative" else self.min_possible_total
        return value <= limit + 1e-9

    def needs_range_caveat(self, limit: float) -> bool:
        """True when the basket fits at its low end but not at its high end."""
        return self.min_possible_total <= limit + 1e-9 < self.max_possible_total


def basket_totals(products: Iterable[Product]) -> BasketTotals:
    """Totals for a mixed set of fixed and range-priced products (§9.3)."""
    items = [p for p in products]
    min_total = 0.0
    max_total = 0.0
    any_range = False
    for p in items:
        low = p.price_min or 0.0
        high = p.price_max if p.price_max is not None else low
        min_total += low
        max_total += high
        if p.price_is_range:
            any_range = True
    return BasketTotals(
        min_possible_total=round(min_total, 2),
        max_possible_total=round(max_total, 2),
        sum_basis="range_total" if any_range else "exact_total",
    )
