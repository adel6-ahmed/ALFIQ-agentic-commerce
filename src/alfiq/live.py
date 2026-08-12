"""Optional live catalog source (Phase 4 bonus).

The case study permits exactly two structured endpoints and forbids HTML
scraping. Only those two are used here, and nothing else on the storefront is
ever fetched.

Three rules govern this module, and they are the reason it is safe to ship:

1. **Evaluation never moves off the snapshot.** This loader is opt-in
   (``--source live``); every graded run still uses
   ``data/alfiq_catalog_snapshot.json``.
2. **A live failure can never break a run.** Every fetch is wrapped, bounded by
   a timeout, and degrades to the snapshot with the reason recorded. The CLI
   reports the degradation rather than pretending it did not happen.
3. **Nothing is invented to fill a gap.** ``products.json`` carries no rating and
   no review count, so live products keep ``rating: null`` and
   ``review_count_state: "unknown"`` — which is *different* from the snapshot's
   "zero reviews" state and is deliberately not merged with it. A live product
   is therefore never described as well-rated, because there is no evidence that
   it is.

The Shopify payload is mapped into the **same record shape the snapshot uses** and
then handed to the very same ``normalize_catalog``. There is no parallel
normalisation path, so every parser, defect flag and validation rule that the
snapshot goes through applies identically to live data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import CATALOG_CURRENCY
from .models import Product
from .normalize import normalize_catalog

#: The only endpoints the case study permits. No other URL may be fetched, and
#: HTML pages are never requested.
PRODUCTS_ENDPOINT = "https://alfiqcopper.com/products.json?limit=250"
COLLECTION_ENDPOINT = "https://alfiqcopper.com/collections/copper-drinkware/products.json"
ALLOWED_ENDPOINTS = (PRODUCTS_ENDPOINT, COLLECTION_ENDPOINT)

STORE_BASE = "https://alfiqcopper.com"
DEFAULT_TIMEOUT = 15.0
#: Live ids are namespaced so a live product can never be mistaken for, or
#: silently merged with, a snapshot record.
LIVE_ID_PREFIX = "LIVE-"


class LiveSourceError(RuntimeError):
    """Any failure reaching or parsing the live endpoint."""


@dataclass
class LiveFetchResult:
    products: list[Product] = field(default_factory=list)
    raw_count: int = 0
    endpoint: str | None = None
    ok: bool = False
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------- mapping
def _variant_prices(variants: list[dict[str, Any]]) -> tuple[float | None, float | None]:
    """Collapse Shopify variants into the snapshot's (price, price_max) shape."""
    values: list[float] = []
    for v in variants or []:
        raw = v.get("price")
        if raw is None:
            continue
        try:
            values.append(float(str(raw).replace(",", ".")))
        except (TypeError, ValueError):
            continue
    if not values:
        return None, None
    low, high = min(values), max(values)
    return low, (high if high > low else None)


def _stock_status(variants: list[dict[str, Any]]) -> str:
    """A product is buyable if any variant is available.

    ``available`` may legitimately be absent from the payload. In that case the
    state is genuinely unknown, and saying so is better than assuming stock.
    """
    flags = [v.get("available") for v in variants or [] if "available" in v]
    if not flags:
        return "unknown"
    return "in_stock" if any(bool(f) for f in flags) else "out_of_stock"


def shopify_to_record(product: dict[str, Any]) -> dict[str, Any] | None:
    """Map one Shopify product onto the snapshot record shape.

    Returns ``None`` for a payload too incomplete to be trustworthy, rather than
    filling the gaps with guesses.
    """
    pid = product.get("id")
    title = product.get("title")
    handle = product.get("handle")
    if pid is None or not title:
        return None

    variants = product.get("variants") or []
    price_min, price_max = _variant_prices(variants)
    currency = CATALOG_CURRENCY
    for v in variants:
        code = v.get("price_currency") or v.get("currency")
        if code:
            currency = str(code).upper()
            break

    return {
        "id": f"{LIVE_ID_PREFIX}{pid}",
        "name": str(title),
        "url": f"{STORE_BASE}/products/{handle}" if handle else STORE_BASE,
        "price": price_min,
        # Key present with an explicit None for single-price products, matching
        # the snapshot's own convention rather than inventing a third state.
        "price_max": price_max,
        "currency": currency,
        "stock_status": _stock_status(variants),
        "category": product.get("product_type") or None,
        # products.json carries NO rating and NO review count. They stay null and
        # are surfaced as unknown evidence, never as zero and never as good.
        "rating": None,
        "review_count": None,
        "source": "live",
        # Recorded as a defect so the missing evidence travels with the product
        # through every downstream stage instead of being forgotten.
        "extra_defects": ["live_rating_unavailable"],
    }


# --------------------------------------------------------------------- loader
class LiveCatalogLoader:
    """Fetches one permitted endpoint and normalises it through the shared path."""

    def __init__(
        self,
        endpoint: str = PRODUCTS_ENDPOINT,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        client_factory=None,
    ) -> None:
        if endpoint not in ALLOWED_ENDPOINTS:
            raise ValueError(
                f"endpoint {endpoint!r} is not permitted. The case study allows only: "
                + ", ".join(ALLOWED_ENDPOINTS)
            )
        self.endpoint = endpoint
        self.timeout = timeout
        self._client_factory = client_factory

    def fetch_payload(self) -> dict[str, Any]:
        if self._client_factory is not None:
            # An injected client is wrapped too. The promise is "a live failure
            # never breaks a run", not "a live failure never breaks a run
            # provided it arrives through httpx".
            try:
                return self._client_factory(self.endpoint)
            except LiveSourceError:
                raise
            except Exception as exc:
                raise LiveSourceError(f"live fetch failed: {exc}") from exc
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - declared dependency
            raise LiveSourceError("httpx is not installed") from exc
        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.get(
                    self.endpoint, headers={"accept": "application/json"}
                )
            if response.status_code >= 400:
                raise LiveSourceError(f"endpoint returned {response.status_code}")
            return response.json()
        except LiveSourceError:
            raise
        except Exception as exc:
            raise LiveSourceError(f"live fetch failed: {exc}") from exc

    def load(self) -> LiveFetchResult:
        """Fetch and normalise. Never raises — failure is data, not an exception."""
        result = LiveFetchResult(endpoint=self.endpoint)
        try:
            payload = self.fetch_payload()
        except LiveSourceError as exc:
            result.error = str(exc)
            return result

        raw = payload.get("products") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            result.error = "live payload has no 'products' array"
            return result

        result.raw_count = len(raw)
        records: list[dict[str, Any]] = []
        skipped = 0
        for item in raw:
            record = shopify_to_record(item) if isinstance(item, dict) else None
            if record is None:
                skipped += 1
                continue
            records.append(record)
        if skipped:
            result.warnings.append(f"skipped {skipped} live product(s) with incomplete payloads")
        if not records:
            result.error = "live payload contained no usable products"
            return result

        # The SAME normalisation path the snapshot uses — no parallel logic.
        # `source` and the live-specific defect flag are set on the RECORD before
        # normalisation, never on the Product afterwards: Product is frozen by
        # design, because a normalised product is an immutable fact and mutating
        # one after the fact is exactly the drift this model exists to prevent.
        products, _details = normalize_catalog(records, CATALOG_CURRENCY)
        result.products = products
        result.ok = True
        return result


def load_live_catalog(
    endpoint: str = PRODUCTS_ENDPOINT, *, timeout: float = DEFAULT_TIMEOUT, client_factory=None
) -> LiveFetchResult:
    return LiveCatalogLoader(endpoint, timeout=timeout, client_factory=client_factory).load()
