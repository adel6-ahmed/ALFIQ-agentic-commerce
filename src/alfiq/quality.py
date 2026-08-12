"""Data-quality and anomaly reporting (§12.1) -> ``outputs/data_quality_report.json``.

Standard library only. Forty records do not justify a statistics or ML
dependency, and no claim of statistical significance is made from a sample this
small: a category with fewer than ``OUTLIER_MIN_CATEGORY_SIZE`` records is
reported as ``insufficient_sample``, never as clean.

Outlier rule (documented): modified z-score built on the median absolute
deviation, ``0.6745 * (x - median) / MAD``, flagged above
``OUTLIER_MODIFIED_Z``. MAD is used rather than the standard deviation because a
single extreme price in a five-row category would otherwise hide itself by
inflating the very dispersion measure it is being tested against.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Any

from .config import OUTLIER_MIN_CATEGORY_SIZE, OUTLIER_MODIFIED_Z
from .ingest import Snapshot
from .models import Product
from .normalize import url_is_valid

_MAD_SCALE = 0.6745


def _modified_z_scores(values: list[float]) -> list[float]:
    median = statistics.median(values)
    deviations = [abs(v - median) for v in values]
    mad = statistics.median(deviations)
    if mad == 0:
        return [0.0 for _ in values]
    return [_MAD_SCALE * (v - median) / mad for v in values]


def build_report(snapshot: Snapshot, products: list[Product]) -> dict[str, Any]:
    records = snapshot.records
    n = len(records)

    # ---------------------------------------------------------- envelope
    envelope: dict[str, Any] = {
        "source": snapshot.source,
        "snapshot_date": snapshot.snapshot_date,
        "currency": snapshot.currency,
        "sha256": snapshot.sha256,
        "declared_product_count": snapshot.declared_product_count,
        "actual_product_count": n,
        "product_count_matches": snapshot.declared_product_count == n,
        "loader_warnings": snapshot.warnings,
    }

    # ---------------------------------------------- schema / missing values
    fields = ["id", "name", "url", "price", "price_max", "currency", "stock_status", "category", "rating", "review_count"]
    presence: dict[str, dict[str, Any]] = {}
    for field in fields:
        present = sum(1 for r in records if field in r)
        null = sum(1 for r in records if field in r and r[field] is None)
        presence[field] = {
            "key_present": present,
            "key_absent": n - present,
            "present_but_null": null,
            "usable": present - null,
        }
    key_absent_detail = {
        field: sorted(r["id"] for r in records if field not in r)
        for field in fields
        if any(field not in r for r in records)
    }

    # ---------------------------------------------------------- defects
    defect_counts: Counter[str] = Counter()
    per_product: list[dict[str, Any]] = []
    for p in products:
        defect_counts.update(p.defects)
        if p.defects:
            per_product.append({"id": p.id, "defects": p.defects})

    # ------------------------------------------------------ price formats
    string_prices = [
        {"id": r["id"], "raw": r["price"], "parsed": next(x.price_min for x in products if x.id == r["id"])}
        for r in records
        if isinstance(r.get("price"), str)
    ]
    price_max_states = {
        "key_absent": sorted(r["id"] for r in records if "price_max" not in r),
        "present_null_single_price": sum(
            1 for r in records if "price_max" in r and r["price_max"] is None
        ),
        "present_valued_variant_range": sorted(
            r["id"] for r in records if r.get("price_max") is not None
        ),
    }

    # ------------------------------------------------------------- stock
    stock_raw = Counter(str(r.get("stock_status")) for r in records)
    stock_norm = Counter(p.stock for p in products)

    # ---------------------------------------------------------- category
    cat_raw = Counter(repr(r.get("category")) for r in records)
    canonical_map: dict[str, list[str]] = defaultdict(list)
    for p in products:
        if p.category_raw is not None:
            canonical_map[p.category_canonical or "<unmapped>"].append(p.category_raw)
    category_section = {
        "raw_value_counts": dict(sorted(cat_raw.items())),
        "canonical_mapping": {
            canon: sorted(set(raws)) for canon, raws in sorted(canonical_map.items())
        },
        "missing_category": sorted(p.id for p in products if p.category_raw is None),
        "inferred": {
            p.id: p.category_inferred for p in products if p.category_inferred
        },
    }

    # ------------------------------------------------------------ ratings
    rated = [p for p in products if p.rating is not None]
    rating_values = [p.rating for p in rated if p.rating is not None]
    review_values = [p.review_count for p in products if p.review_count]
    ratings_section = {
        "null_rating_with_zero_reviews": sorted(
            p.id for p in products if p.rating is None and p.review_count_state == "zero"
        ),
        "string_rating": {
            p.id: p.rating_raw for p in products if "rating_parsed_from_string" in p.defects
        },
        "rating_present_review_count_unknown": sorted(
            p.id for p in products if p.rating is not None and p.review_count_state == "unknown"
        ),
        "review_count_state_counts": dict(Counter(p.review_count_state for p in products)),
        "observed_rating_range": [min(rating_values), max(rating_values)] if rating_values else None,
        "observed_review_count_range": [min(review_values), max(review_values)] if review_values else None,
        "degeneracy_note": (
            "Every non-null rating falls in a 0.1-wide band, so sorting by rating alone "
            "separates almost nothing. Relevance and constraint satisfaction dominate ranking; "
            "rating confidence is used only as a documented tie-break."
        ),
    }

    # --------------------------------------------------------- duplicates
    id_counts = Counter(p.id for p in products)
    url_counts = Counter(p.url for p in products)
    duplicates = {
        "duplicate_ids": {k: v for k, v in id_counts.items() if v > 1},
        "duplicate_urls": {k: v for k, v in url_counts.items() if v > 1},
    }

    # ------------------------------------------------------------ invalid
    invalid = {
        "non_positive_price": sorted(
            p.id for p in products if p.price_min is not None and p.price_min <= 0
        ),
        "inverted_price_range": sorted(
            p.id for p in products if "price_range_inverted" in p.defects
        ),
        "malformed_url": sorted(p.id for p in products if not url_is_valid(p.url)),
        "unexpected_currency": sorted(
            p.id for p in products if p.currency != snapshot.currency
        ),
        "missing_price": sorted(p.id for p in products if p.price_min is None),
    }

    # ----------------------------------------------------------- outliers
    by_category: dict[str, list[Product]] = defaultdict(list)
    for p in products:
        key = p.category_canonical or p.category_inferred or "<uncategorized>"
        if p.price_min is not None:
            by_category[key].append(p)
    outliers: dict[str, Any] = {}
    for category, items in sorted(by_category.items()):
        if len(items) < OUTLIER_MIN_CATEGORY_SIZE:
            outliers[category] = {
                "status": "insufficient_sample",
                "n": len(items),
                "min_required": OUTLIER_MIN_CATEGORY_SIZE,
            }
            continue
        prices = [p.price_min or 0.0 for p in items]
        scores = _modified_z_scores(prices)
        flagged = [
            {"id": p.id, "price_min": p.price_min, "modified_z": round(z, 3)}
            for p, z in zip(items, scores)
            if abs(z) > OUTLIER_MODIFIED_Z
        ]
        outliers[category] = {
            "status": "evaluated",
            "n": len(items),
            "median_price": round(statistics.median(prices), 2),
            "threshold_modified_z": OUTLIER_MODIFIED_Z,
            "outliers": flagged,
        }

    flags: list[str] = []
    if not envelope["product_count_matches"]:
        flags.append("product_count_mismatch")
    for code, count in sorted(defect_counts.items()):
        flags.append(f"{code}:{count}")

    return {
        "envelope": envelope,
        "schema_and_missing_values": {
            "field_presence": presence,
            "keys_absent_from_some_records": key_absent_detail,
        },
        "price": {
            "numeric_count": sum(1 for r in records if isinstance(r.get("price"), (int, float))),
            "string_count": len(string_prices),
            "string_examples": string_prices,
            "price_max_states": price_max_states,
        },
        "stock": {
            "raw_value_counts": dict(sorted(stock_raw.items())),
            "normalized_counts": dict(sorted(stock_norm.items())),
        },
        "category": category_section,
        "ratings_and_reviews": ratings_section,
        "duplicates": duplicates,
        "invalid_values": invalid,
        "price_outliers_by_category": outliers,
        "normalization_defects": {
            "counts": dict(sorted(defect_counts.items())),
            "per_product": per_product,
        },
        "summary_flags": flags,
    }
