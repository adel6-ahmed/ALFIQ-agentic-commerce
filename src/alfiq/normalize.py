"""Normalisation and validation of the deliberately flawed snapshot.

Every defect found in the source data is fixed **here**, in the normalisation
layer, and recorded on the product as a machine-readable defect code. The
snapshot file itself is never modified -- fixing the input instead of the
pipeline would defeat the point of the exercise.

Defect codes emitted (each is asserted by a test):

===========================  ===================================================
``price_parsed_from_string`` ``price`` arrived as text and was parsed
``price_missing``            ``price`` was absent / unparseable
``price_max_key_absent``     the ``price_max`` key itself was missing
``price_range``              a variant product: price is a range
``price_range_inverted``     ``price_max < price_min`` (synthetic fixture)
``price_non_positive``       price <= 0 (synthetic fixture)
``stock_spelling_normalized``the stock value needed casefolding/separator work
``stock_unknown``            the stock value matched no known state
``name_whitespace``          leading/trailing whitespace in ``name``
``category_missing``         ``category`` was null/absent
``category_inferred``        a category was inferred from the product name
``category_whitespace_case`` the category needed whitespace/case canonicalisation
``category_alias_mapped``    the category was an alias of a canonical name
``rating_parsed_from_string````rating`` arrived as text (decimal comma)
``rating_missing``           ``rating`` was null
``rating_out_of_range``      rating outside 1.0-5.0 (synthetic fixture)
``review_count_unknown``     ``review_count`` was null -- NOT the same as zero
``currency_unexpected``      per-product currency differs from the envelope
``url_malformed``            the URL is not a well-formed http(s) URL
===========================  ===================================================
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from .config import CATALOG_CURRENCY, RATING_SHRINKAGE_M
from .lexicon import get_lexicon
from .models import Product, ReviewCountState, StockState
from .textutils import ascii_fold, neutral_casefold, normalize_whitespace

# --------------------------------------------------------------------- price
_CURRENCY_SYMBOLS = "$€£₺"
_CURRENCY_CODES = ("USD", "EUR", "GBP", "TRY", "TL")
_NUM_RE = re.compile(r"[-+]?[\d.,]*\d")


class PriceParseError(ValueError):
    """Raised when a price string cannot be resolved to a number."""


def parse_decimal(text: str) -> float:
    """Parse a human-written number, disambiguating ``,`` and ``.``.

    Rules (documented, deterministic, unit-tested):

    * If both separators appear, the **right-most** one is the decimal mark
      (``1.234,56`` -> 1234.56 and ``1,234.56`` -> 1234.56).
    * If only one separator kind appears more than once, it is a thousands
      separator (``1.234.567`` -> 1234567).
    * A lone comma followed by exactly three digits is a thousands separator
      (``1,234`` -> 1234); otherwise it is a decimal comma (``189,00`` -> 189.0).
    * A lone dot is always the decimal mark (``302.5`` -> 302.5), matching the
      catalog's own JSON numbers.
    """
    s = normalize_whitespace(text).replace(" ", "")
    if not s:
        raise PriceParseError("empty numeric string")
    neg = s.startswith("-")
    s = s.lstrip("+-")
    if not re.fullmatch(r"[\d.,]+", s):
        raise PriceParseError(f"not numeric: {text!r}")

    n_dot, n_comma = s.count("."), s.count(",")
    if n_dot and n_comma:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        thou = "," if dec == "." else "."
        s = s.replace(thou, "").replace(dec, ".")
    elif n_comma > 1:
        s = s.replace(",", "")
    elif n_dot > 1:
        s = s.replace(".", "")
    elif n_comma == 1:
        head, tail = s.split(",")
        s = head + tail if len(tail) == 3 and head else head + "." + tail
    # a lone dot needs no work: it is already the decimal mark

    try:
        value = float(s)
    except ValueError as exc:  # pragma: no cover - guarded by the regex above
        raise PriceParseError(f"not numeric: {text!r}") from exc
    return -value if neg else value


def parse_price(value: Any) -> tuple[float | None, bool, str | None]:
    """Normalise a ``price`` field.

    Returns ``(amount, transformed, detected_currency)``. ``transformed`` is
    True when the source needed work, so the caller can record a defect.
    """
    if value is None:
        return None, False, None
    if isinstance(value, bool):  # bool is an int subclass; never a price
        return None, True, None
    if isinstance(value, (int, float)):
        return float(value), False, None

    raw = str(value)
    detected = None
    upper = raw.upper()
    for code in _CURRENCY_CODES:
        if re.search(rf"\b{code}\b", upper):
            detected = "TRY" if code == "TL" else code
            break
    for sym, code in (("$", "USD"), ("€", "EUR"), ("£", "GBP"), ("₺", "TRY")):
        if sym in raw:
            detected = detected or code
            break

    stripped = raw
    for sym in _CURRENCY_SYMBOLS:
        stripped = stripped.replace(sym, "")
    stripped = re.sub(r"(?i)\b(usd|eur|gbp|try|tl)\b", "", stripped)
    match = _NUM_RE.search(stripped)
    if not match:
        return None, True, detected
    try:
        return parse_decimal(match.group()), True, detected
    except PriceParseError:
        return None, True, detected


def parse_rating(value: Any) -> tuple[float | None, bool]:
    """Normalise a ``rating`` field. Handles the decimal-comma string ``"5,0"``."""
    if value is None:
        return None, False
    if isinstance(value, bool):
        return None, True
    if isinstance(value, (int, float)):
        return float(value), False
    try:
        return parse_decimal(str(value)), True
    except PriceParseError:
        return None, True


# --------------------------------------------------------------------- stock
_STOCK_MAP = {
    "in_stock": "IN_STOCK",
    "instock": "IN_STOCK",
    "available": "IN_STOCK",
    "out_of_stock": "OUT_OF_STOCK",
    "outofstock": "OUT_OF_STOCK",
    "unavailable": "OUT_OF_STOCK",
    "sold_out": "OUT_OF_STOCK",
}


def normalize_stock(value: Any) -> tuple[StockState, bool]:
    """Casefold + strip + unify separators, then map to a canonical state."""
    if value is None:
        return "UNKNOWN", True
    raw = str(value)
    # ascii_fold, not tr_casefold: these are ENGLISH catalog values, and Turkish
    # casefolding maps "I" -> "ı", which silently turned the real snapshot value
    # "IN STOCK" into UNKNOWN. Folding ı back to i is what makes both alphabets
    # land on the same key. Regression test: test_normalize.py::test_in_stock_caps.
    key = re.sub(r"[\s\-]+", "_", ascii_fold(raw).strip())
    key = re.sub(r"_+", "_", key).strip("_")
    state = _STOCK_MAP.get(key) or _STOCK_MAP.get(key.replace("_", ""))
    if state is None:
        return "UNKNOWN", True
    return state, raw != state.lower()


# ------------------------------------------------------------------ category
#: Aliases that whitespace/case canonicalisation alone cannot resolve, because
#: the two spellings are genuinely different strings for the same catalog
#: category. Kept tiny and explicit rather than fuzzy-guessed.
CATEGORY_ALIASES: dict[str, str] = {
    "design collection": "ALFIQ x Copper Design Collection",
    "copper design collection": "ALFIQ x Copper Design Collection",
    "spa": "Spa & Wellness",
    "wellness": "Spa & Wellness",
    "drinkware": "Copper Drinkware",
}


def category_key(value: str) -> str:
    """Comparison key: casefolded, whitespace-collapsed, separators unified."""
    return re.sub(r"[\s]+", " ", neutral_casefold(value)).strip().replace(" & ", " and ")


def build_category_map(raw_categories: list[str]) -> dict[str, str]:
    """Pick one canonical display spelling per category key.

    Deterministic: most frequent spelling wins; ties break on the better-cased
    spelling (more uppercase characters), then lexicographically.
    """
    groups: dict[str, dict[str, int]] = {}
    for raw in raw_categories:
        if raw is None:
            continue
        cleaned = normalize_whitespace(raw)
        if not cleaned:
            continue
        groups.setdefault(category_key(cleaned), {}).setdefault(cleaned, 0)
        groups[category_key(cleaned)][cleaned] += 1

    canonical: dict[str, str] = {}
    for key, variants in groups.items():
        best = sorted(
            variants.items(),
            key=lambda kv: (-kv[1], -sum(c.isupper() for c in kv[0]), kv[0]),
        )[0][0]
        canonical[key] = best

    # Fold explicit aliases onto their canonical target when it exists.
    for alias, target in CATEGORY_ALIASES.items():
        akey, tkey = category_key(alias), category_key(target)
        if tkey in canonical:
            canonical[akey] = canonical[tkey]
    return canonical


def infer_category(name: str, known_categories: set[str]) -> str | None:
    """Infer a category from the product name via the concept map.

    Written to a **separate** field; the source value is never overwritten.
    """
    lex = get_lexicon()
    analysis = lex.analyze(name)
    scores: dict[str, int] = {}
    for hit in analysis.by_kind("category"):
        for cat in hit.concept.categories:
            if cat in known_categories or not known_categories:
                scores[cat] = scores.get(cat, 0) + 1
    if not scores:
        return None
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


# ------------------------------------------------------------------- ratings
def rating_confidence(
    rating: float | None, review_count: int | None, catalog_mean: float
) -> float | None:
    """Bayesian shrinkage toward the catalog mean: ``(v*R + m*C) / (v + m)``.

    ``m`` is small (10) and documented. Unknown review support is treated as
    ``v = 0`` -- a rating with unknown support shrinks all the way back to the
    catalog mean, which is exactly the "we don't know" answer. Zero reviews and
    unknown reviews therefore land in different places and are never merged.
    """
    if rating is None:
        return None
    v = float(review_count) if isinstance(review_count, int) and review_count > 0 else 0.0
    m = RATING_SHRINKAGE_M
    return round((v * rating + m * catalog_mean) / (v + m), 4)


# ------------------------------------------------------------------ url check
def url_is_valid(url: Any) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


# ==================================================================== driver
def normalize_catalog(
    records: list[dict[str, Any]], envelope_currency: str = CATALOG_CURRENCY
) -> tuple[list[Product], list[dict[str, Any]]]:
    """Normalise raw snapshot records into :class:`Product` objects.

    Returns ``(products, per_record_defect_details)``.
    """
    category_map = build_category_map([r.get("category") for r in records])
    known_categories = set(category_map.values())

    known_ratings: list[float] = []
    for rec in records:
        value, _ = parse_rating(rec.get("rating"))
        if value is not None:
            known_ratings.append(value)
    catalog_mean = sum(known_ratings) / len(known_ratings) if known_ratings else 0.0

    products: list[Product] = []
    details: list[dict[str, Any]] = []

    for rec in records:
        defects: list[str] = []
        pid = str(rec.get("id", "")).strip()

        name_raw = rec.get("name") or ""
        name = normalize_whitespace(str(name_raw))
        if str(name_raw) != name:
            defects.append("name_whitespace")

        # ---- price ------------------------------------------------------
        price_raw = rec.get("price")
        price_min, transformed, detected_ccy = parse_price(price_raw)
        if transformed and price_min is not None:
            defects.append("price_parsed_from_string")
        if price_min is None:
            defects.append("price_missing")
        elif price_min <= 0:
            defects.append("price_non_positive")

        # ---- price_max: three states that must never be conflated --------
        has_key = "price_max" in rec
        if not has_key:
            defects.append("price_max_key_absent")
        price_max_raw = rec.get("price_max")  # .get(), never rec["price_max"]
        price_max, pm_transformed, _ = parse_price(price_max_raw)
        if pm_transformed and price_max is not None:
            defects.append("price_max_parsed_from_string")
        is_range = price_max is not None and price_min is not None and price_max != price_min
        if price_max is not None and price_min is not None:
            if price_max < price_min:
                defects.append("price_range_inverted")
                is_range = False
                price_max = None
            elif is_range:
                defects.append("price_range")

        # ---- currency ---------------------------------------------------
        currency = str(rec.get("currency") or envelope_currency).strip().upper()
        if currency != envelope_currency:
            defects.append("currency_unexpected")
        if detected_ccy and detected_ccy != currency:
            defects.append("currency_unexpected")

        # ---- stock ------------------------------------------------------
        stock, stock_transformed = normalize_stock(rec.get("stock_status"))
        if stock == "UNKNOWN":
            defects.append("stock_unknown")
        elif stock_transformed:
            defects.append("stock_spelling_normalized")

        # ---- category ---------------------------------------------------
        cat_raw = rec.get("category")
        category_canonical: str | None = None
        category_inferred: str | None = None
        if cat_raw is None or not str(cat_raw).strip():
            defects.append("category_missing")
        else:
            cleaned = normalize_whitespace(str(cat_raw))
            key = category_key(cleaned)
            category_canonical = category_map.get(key, cleaned)
            if cleaned != str(cat_raw):
                defects.append("category_whitespace_case")
            elif category_canonical != cleaned:
                defects.append(
                    "category_alias_mapped"
                    if category_key(category_canonical) != key
                    else "category_whitespace_case"
                )
        if category_canonical is None:
            category_inferred = infer_category(name, known_categories)
            if category_inferred:
                defects.append("category_inferred")

        # ---- rating / reviews -------------------------------------------
        rating_raw = rec.get("rating")
        rating, rating_transformed = parse_rating(rating_raw)
        if rating_transformed and rating is not None:
            defects.append("rating_parsed_from_string")
        if rating is None:
            defects.append("rating_missing")
        elif not (1.0 <= rating <= 5.0):
            defects.append("rating_out_of_range")

        rc_raw = rec.get("review_count")
        review_count: int | None
        rc_state: ReviewCountState
        if rc_raw is None:
            review_count, rc_state = None, "unknown"
            defects.append("review_count_unknown")
        else:
            try:
                review_count = int(rc_raw)
            except (TypeError, ValueError):
                review_count, rc_state = None, "unknown"
                defects.append("review_count_unparseable")
            else:
                rc_state = "zero" if review_count == 0 else "known"

        url = str(rec.get("url") or "").strip()
        if not url_is_valid(url):
            defects.append("url_malformed")

        # A record may declare its own provenance and extra defect flags. The
        # snapshot loader tags every record `source: "snapshot"`; the optional
        # live loader tags its records `"live"` and adds the flags that describe
        # what live data cannot supply. Defaulting to "snapshot" keeps every
        # existing caller unchanged.
        source = str(rec.get("source") or "snapshot")
        for extra in rec.get("extra_defects") or []:
            defects.append(str(extra))

        product = Product(
            id=pid,
            name=name,
            name_raw=str(name_raw),
            url=url,
            price_raw=price_raw if isinstance(price_raw, (str, int, float)) else None,
            price_min=price_min,
            price_max=price_max,
            price_is_range=bool(is_range),
            currency=currency,
            stock=stock,
            stock_raw=None if rec.get("stock_status") is None else str(rec.get("stock_status")),
            category_raw=None if cat_raw is None else str(cat_raw),
            category_canonical=category_canonical,
            category_inferred=category_inferred,
            rating=rating,
            rating_raw=rating_raw if isinstance(rating_raw, (str, int, float)) else None,
            review_count=review_count,
            review_count_state=rc_state,
            rating_confidence=rating_confidence(rating, review_count, catalog_mean),
            source=source,
            defects=sorted(set(defects)),
        )
        products.append(product)
        details.append({"id": pid, "defects": product.defects})

    return products, details
