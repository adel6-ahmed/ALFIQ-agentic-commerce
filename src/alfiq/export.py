"""Export targets: JSON (required) and CSV (required).

The CSV is the flat, agent- and WMS/ERP-consumable projection of the normalised
catalog: one row per product, raw value and cleaned value side by side for every
field that needed work, plus a machine-readable defect list. It is also the
deliverable that satisfies the case study's spreadsheet requirement, which
states explicitly that a CSV output is accepted in place of a Sheets export.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .config import VOLATILE_OUTPUT_FIELDS
from .models import Product, RecommendationResponse

CSV_COLUMNS = [
    "id",
    "name",
    "name_raw",
    "url",
    "price_raw",
    "price_min",
    "price_max",
    "price_is_range",
    "price_display",
    "currency",
    "stock",
    "stock_raw",
    "category_raw",
    "category_canonical",
    "category_inferred",
    "rating",
    "rating_raw",
    "review_count",
    "review_count_state",
    "rating_confidence",
    "defects",
    "source",
]


def write_json(payload: Any, path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def write_response(response: RecommendationResponse, path: Path | str) -> Path:
    return write_json(response.model_dump(mode="json"), path)


def write_catalog_csv(products: list[Product], path: Path | str) -> Path:
    from .pricing import format_price_display

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for p in sorted(products, key=lambda x: x.id):
            writer.writerow(
                {
                    "id": p.id,
                    "name": p.name,
                    "name_raw": p.name_raw,
                    "url": p.url,
                    "price_raw": p.price_raw,
                    "price_min": p.price_min,
                    "price_max": p.price_max,
                    "price_is_range": p.price_is_range,
                    "price_display": format_price_display(p.price_min, p.price_max, p.currency),
                    "currency": p.currency,
                    "stock": p.stock,
                    "stock_raw": p.stock_raw,
                    "category_raw": p.category_raw,
                    "category_canonical": p.category_canonical,
                    "category_inferred": p.category_inferred,
                    "rating": p.rating,
                    "rating_raw": p.rating_raw,
                    "review_count": p.review_count,
                    "review_count_state": p.review_count_state,
                    "rating_confidence": p.rating_confidence,
                    "defects": "|".join(p.defects),
                    "source": p.source,
                }
            )
    return path


# ------------------------------------------------------- determinism helper
def strip_volatile(payload: dict, fields: tuple[str, ...] = VOLATILE_OUTPUT_FIELDS) -> dict:
    """Remove the documented volatile fields so two runs can be compared.

    The excluded list is published in the README and in
    :data:`alfiq.config.VOLATILE_OUTPUT_FIELDS`; nothing is quietly ignored.
    """
    out = json.loads(json.dumps(payload))
    for path in fields:
        _remove(out, path.split("."))
    return out


def _remove(node: Any, parts: list[str]) -> None:
    if not parts or node is None:
        return
    head, rest = parts[0], parts[1:]
    if head.endswith("[]"):
        key = head[:-2]
        items = node.get(key) if isinstance(node, dict) else None
        if isinstance(items, list):
            for item in items:
                _remove(item, rest)
        return
    if not isinstance(node, dict):
        return
    if not rest:
        node.pop(head, None)
        return
    _remove(node.get(head), rest)


def responses_match(a: dict, b: dict) -> bool:
    """True when two runs agree on every non-volatile field."""
    return strip_volatile(a) == strip_volatile(b)
