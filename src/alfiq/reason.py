"""Reason composition and grounding (§6.6).

The human-readable ``reason`` is **composed by code** from validated catalog
facts, plus the model's ``basis`` only when that basis survives a grounding
check. The check is mechanical and cheap:

    every number appearing in a reason must match one of that product's actual
    catalog values (price_min, price_max, rating, review_count, or a figure that
    is part of the product name such as "750ml").

A reason containing any other number is rejected and rebuilt from catalog fields
alone. That is a testable guard against a plausible-sounding invented price,
which is the single most damaging thing a shopping agent can emit.

Reasons are composed in the language of the request. That is possible precisely
*because* they are templated from structured facts rather than generated.
"""

from __future__ import annotations

import re

from .models import BudgetPolicy, Product, ScoredCandidate, UserIntent
from .normalize import PriceParseError, parse_decimal
from .pricing import format_price_display

_NUMBER_RE = re.compile(r"\d[\d.,]*")
_TOLERANCE = 0.005


def numeric_values(text: str) -> list[float]:
    """Every number in ``text``, parsed with the catalog's own number grammar."""
    out: list[float] = []
    for token in _NUMBER_RE.findall(text or ""):
        try:
            out.append(parse_decimal(token.rstrip(".,")))
        except (PriceParseError, ValueError):
            continue
    return out


def allowed_numbers(product: Product) -> list[float]:
    """The only numbers a reason about this product may contain."""
    values: list[float] = []
    for candidate in (product.price_min, product.price_max, product.rating):
        if candidate is not None:
            values.append(float(candidate))
    if product.review_count is not None:
        values.append(float(product.review_count))
    values.extend(numeric_values(product.name))
    return values


def is_grounded(text: str, product: Product) -> bool:
    allowed = allowed_numbers(product)
    for value in numeric_values(text):
        if not any(abs(value - a) <= _TOLERANCE for a in allowed):
            return False
    return True


# --------------------------------------------------------------- composition
_TEMPLATES = {
    "tr": {
        "stock_in": "stokta",
        "stock_out": "stokta değil",
        "stock_unknown": "stok durumu bilinmiyor",
        "rating": "{rating} puan ({count} değerlendirme)",
        "rating_unknown_support": "{rating} puan (değerlendirme sayısı bilinmiyor)",
        "rating_none": "henüz puanlanmamış",
        "price": "fiyat {display}",
        "matched": "talep eşleşmesi: {terms}",
        "category": "{category} kategorisi",
        "note": "Model notu: {basis}",
        "join": "; ",
    },
    "en": {
        "stock_in": "in stock",
        "stock_out": "out of stock",
        "stock_unknown": "stock state unknown",
        "rating": "rated {rating} from {count} reviews",
        "rating_unknown_support": "rated {rating}, review count unknown",
        "rating_none": "no rating yet",
        "price": "priced {display}",
        "matched": "matched on: {terms}",
        "category": "{category}",
        "note": "Model note: {basis}",
        "join": "; ",
    },
}

_CAVEATS = {
    "tr": {
        "variant": "Bu ürün varyantlıdır; bütçeye yalnızca en düşük varyant fiyatıyla uyuyor.",
        "rating_missing": "Katalogda puan bilgisi yok; ürün 'iyi puanlı' olarak sunulmuyor.",
        "review_unknown": "Değerlendirme sayısı bilinmiyor (sıfır değil, bilinmiyor).",
        "category_inferred": "Kategori kaynak veride boştu; ürün adından çıkarıldı.",
        "stock_normalized": "Stok değeri kaynak veride farklı yazımdaydı; normalize edildi.",
        "price_parsed": "Fiyat kaynak veride metin biçimindeydi; sayıya dönüştürüldü.",
    },
    "en": {
        "variant": "Variant product: it fits the budget only at its lowest-priced variant.",
        "rating_missing": "No rating in the catalog; not presented as well-rated.",
        "review_unknown": "Review count is unknown (not zero, unknown).",
        "category_inferred": "Category was null in the source; inferred from the product name.",
        "stock_normalized": "Stock value used a different spelling in the source; normalized.",
        "price_parsed": "Price was a string in the source; parsed to a number.",
    },
}


def _lang(intent: UserIntent) -> str:
    return "tr" if intent.language == "tr" else "en"


def compose_caveats(product: Product, intent: UserIntent, policy: BudgetPolicy) -> list[str]:
    lang = _lang(intent)
    t = _CAVEATS[lang]
    out: list[str] = []
    budget_stated = (
        intent.per_product.max_price_per_item_usd is not None
        or intent.basket.total_budget_usd is not None
    )
    if product.price_is_range and budget_stated and policy == "optimistic_disclosed":
        out.append(t["variant"])
    if product.rating is None:
        out.append(t["rating_missing"])
    if product.review_count_state == "unknown":
        out.append(t["review_unknown"])
    if "category_inferred" in product.defects:
        out.append(t["category_inferred"])
    if "stock_spelling_normalized" in product.defects:
        out.append(t["stock_normalized"])
    if "price_parsed_from_string" in product.defects:
        out.append(t["price_parsed"])
    return out


def compose_reason(
    candidate: ScoredCandidate, intent: UserIntent
) -> tuple[str, list[str]]:
    """Return ``(reason, repairs)``. Repairs record any rejected model text."""
    lang = _lang(intent)
    t = _TEMPLATES[lang]
    p = candidate.product
    repairs: list[str] = []

    parts: list[str] = []
    category = p.category_canonical or p.category_inferred
    if category:
        parts.append(t["category"].format(category=category))

    parts.append(
        {"IN_STOCK": t["stock_in"], "OUT_OF_STOCK": t["stock_out"]}.get(p.stock, t["stock_unknown"])
    )
    parts.append(
        t["price"].format(display=format_price_display(p.price_min, p.price_max, p.currency))
    )

    if p.rating is None:
        parts.append(t["rating_none"])
    elif p.review_count_state == "unknown":
        parts.append(t["rating_unknown_support"].format(rating=_fmt(p.rating)))
    else:
        parts.append(
            t["rating"].format(rating=_fmt(p.rating), count=p.review_count or 0)
        )

    terms = [x for x in candidate.matched_terms if x][:4] or [
        x for x in candidate.evidence_tags if x
    ][:4]
    if terms:
        parts.append(t["matched"].format(terms=", ".join(terms)))

    base = t["join"].join(parts)
    base = base[0].upper() + base[1:] + "."

    if candidate.basis:
        with_basis = f"{base} {t['note'].format(basis=candidate.basis.strip().rstrip('.'))}."
        if is_grounded(with_basis, p):
            return with_basis, repairs
        repairs.append(
            f"rejected an ungrounded model basis for {p.id}: it contained a number the "
            "catalog does not support"
        )

    if not is_grounded(base, p):  # pragma: no cover - defensive; base is catalog-only
        repairs.append(f"recomposed the reason for {p.id} from catalog fields only")
        base = t["join"].join(parts[:2]) + "."
    return base, repairs


def _fmt(value: float) -> str:
    return f"{value:.1f}" if value == round(value, 1) else f"{value:.2f}"
