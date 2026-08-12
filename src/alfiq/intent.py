"""Intent parsing: deterministic first, LLM only for genuine ambiguity (§6.2).

The deterministic parser always runs and owns everything mechanical -- amounts,
currency, counts, stock phrasing, comparatives, language. The bilingual concept
layer (§6.3) resolves the semantic part against the *actual catalog vocabulary*.

Three kinds of condition come out of here and are never mixed:

A. per-product hard constraints  (stock, mandatory category, per-item cap)
B. basket-level hard constraints (total budget; uniqueness is a system invariant)
C. the set-level fulfillment target (how many products were asked for)

Only conditions stated explicitly by the user may be hard. Everything inferred
stays a soft preference and is recorded with provenance ``inferred``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import CATALOG_CURRENCY, MAX_QUERY_CHARS
from .lexicon import Lexicon, TextAnalysis, get_lexicon
from .models import (
    BasketConstraints,
    BudgetInterpretation,
    HardConstraints,
    ParsedIntent,
    PerProductConstraints,
    SoftPreferences,
    UserIntent,
)
from .textutils import ascii_fold, normalize_whitespace, surface_matches, tokenize

# --------------------------------------------------------------------- money
_MONEY_RE = re.compile(
    r"(?P<sym>[$€₺£])?\s*"
    r"(?P<num>\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d+)?)"
    r"\s*(?P<code>dolar\w*|dollars?|usd|euro\w*|avro\w*|eur|tl|lira\w*|try)?",
    re.IGNORECASE,
)

_SYMBOL_CURRENCY = {"$": "USD", "€": "EUR", "₺": "TRY", "£": "GBP"}
_CODE_CURRENCY = {
    "dolar": "USD", "dollar": "USD", "dollars": "USD", "usd": "USD",
    "euro": "EUR", "avro": "EUR", "eur": "EUR",
    "tl": "TRY", "lira": "TRY", "try": "TRY",
}

#: How far after an amount we look for the phrasing that classifies it.
_MARKER_WINDOW = 40

#: Turkish syntactic markers introducing a recipient / beneficiary clause.
#: A concept sitting inside such a clause describes WHO the purchase is for,
#: never a mandatory product category -- this is the §10.1 worked example.
_RECIPIENT_MARKERS = {
    "icin", "seven", "sevene", "sevenler", "sevenlere", "birine", "biri",
    "kisiye", "kisi", "meraklisi", "duskun", "arkadasima", "anneme", "babama",
}

_NUMERALS = {
    "bir": 1, "iki": 2, "uc": 3, "dort": 4, "bes": 5, "alti": 6, "yedi": 7,
    "sekiz": 8, "dokuz": 9, "on": 10,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
}

_ITEM_NOUNS = {
    "urun", "adet", "tane", "parca", "sey", "item", "items", "product",
    "products", "piece", "pieces", "thing", "things",
}

_TR_HINTS = {
    "oner", "onerir", "ariyorum", "istiyorum", "icin", "olsun", "bir", "urun",
    "hediye", "hediyelik", "stokta", "butce", "butceyle", "altinda", "dolar",
    "puanli", "seven", "birine", "tane", "adet",
}


@dataclass
class MoneyMention:
    amount: float
    currency: str | None
    currency_explicit: bool
    start: int
    end: int
    trailing: str


def _parse_amount(text: str) -> float:
    """Reuse the catalog price grammar so ``1.234,56`` behaves the same here."""
    from .normalize import parse_decimal

    return parse_decimal(text)


def find_money(text: str) -> list[MoneyMention]:
    """All monetary amounts in ``text``, with the phrasing that follows them."""
    folded = ascii_fold(text)
    out: list[MoneyMention] = []
    for m in _MONEY_RE.finditer(folded):
        num = m.group("num")
        if not num:
            continue
        try:
            amount = _parse_amount(num)
        except Exception:
            continue
        currency = None
        explicit = False
        if m.group("sym"):
            currency = _SYMBOL_CURRENCY.get(m.group("sym"))
            explicit = True
        code = (m.group("code") or "").lower()
        if code:
            for prefix, ccy in _CODE_CURRENCY.items():
                if code.startswith(prefix):
                    currency, explicit = ccy, True
                    break
        out.append(
            MoneyMention(
                amount=amount,
                currency=currency,
                currency_explicit=explicit,
                start=m.start(),
                end=m.end(),
                trailing=folded[m.end() : m.end() + _MARKER_WINDOW],
            )
        )
    return out


class IntentParser:
    """Deterministic parser over the auditable concept map."""

    def __init__(self, lexicon: Lexicon | None = None) -> None:
        self.lex = lexicon or get_lexicon()

    # ------------------------------------------------------------------ main
    def parse(self, raw_query: str) -> UserIntent:
        text = normalize_whitespace(raw_query)[:MAX_QUERY_CHARS]
        folded = ascii_fold(text)
        tokens = tokenize(text)
        analysis = self.lex.analyze(text)

        assumptions: list[str] = []
        provenance: dict[str, str] = {}

        language = self._detect_language(tokens, analysis)
        count = self._item_count(tokens, analysis)
        if count is not None:
            provenance["requested_item_count"] = "explicit_in_text"

        requires_stock = bool(analysis.by_kind("stock"))
        if requires_stock:
            provenance["requires_in_stock"] = "explicit_in_text"

        rating_pref = bool(analysis.by_kind("quality"))
        if rating_pref:
            provenance["rating_preference"] = "explicit_in_text"

        per_item_cap, basket = self._budget(folded, count, assumptions, provenance)

        mandatory_category, cat_hints, low_conf_cat = self._categories(text, tokens, analysis)
        if mandatory_category:
            provenance["mandatory_category"] = "explicit_in_text"
            assumptions.append(
                f"'{mandatory_category}' is read as a required product category because the "
                "request names it directly rather than inside a recipient phrase."
            )
        elif cat_hints:
            provenance["category_hints"] = "inferred"
            assumptions.append(
                "Category signals ("
                + ", ".join(cat_hints)
                + ") describe the recipient or occasion, so they rank results but never "
                "exclude a product."
            )

        occasion = self._first_concept(analysis, "occasion")
        buyer_context = self._first_concept(analysis, "recipient")
        if occasion:
            provenance["occasion"] = "explicit_in_text"
        if buyer_context:
            provenance["buyer_context"] = "explicit_in_text"

        unresolved = [t for t in analysis.unresolved_tokens]
        low_confidence = bool(unresolved) or low_conf_cat

        intent = UserIntent(
            raw=raw_query,
            language=language,
            parsed=ParsedIntent(
                hard_constraints=HardConstraints(
                    per_product=PerProductConstraints(
                        max_price_per_item_usd=per_item_cap,
                        requires_in_stock=requires_stock,
                        mandatory_category=mandatory_category,
                    ),
                    basket=basket,
                ),
                soft_preferences=SoftPreferences(
                    buyer_context=buyer_context,
                    occasion=occasion,
                    category_hints=cat_hints,
                    rating_preference=rating_pref,
                ),
                provenance=provenance,  # type: ignore[arg-type]
            ),
            requested_item_count=count,
            resolved_assumptions=assumptions,
            intent_source="deterministic",
            unsupported_currency=self._unsupported_currency(basket),
            concepts={
                kind: sorted({h.id for h in analysis.by_kind(kind)})
                for kind in sorted({h.kind for h in analysis.hits})
            },
            unresolved_tokens=unresolved,
            low_confidence=low_confidence,
        )
        return intent

    # -------------------------------------------------------------- helpers
    def _detect_language(self, tokens: list[str], analysis: TextAnalysis) -> str:
        tr_hits = sum(1 for t in tokens if t in _TR_HINTS)
        tr_hits += sum(1 for h in analysis.hits if h.matched_surface in {ascii_fold(s) for s in h.concept.tr})
        return "tr" if tr_hits else "en"

    def _item_count(self, tokens: list[str], analysis: TextAnalysis) -> int | None:
        """A numeral or digit standing next to an item noun ("2 ürün", "bir ürün").

        Numerals are matched by exact equality, not by the agglutinative prefix
        rule, so "altı" (six) can never be confused with "altında" (under).
        """
        item_nouns = {
            s for h in analysis.by_kind("generic", "count") for s in h.concept.surfaces
        } | _ITEM_NOUNS
        for idx, tok in enumerate(tokens):
            value: int | None = None
            if tok in _NUMERALS:
                value = _NUMERALS[tok]
            elif tok.isdigit():
                value = int(tok)
            if value is None or not (1 <= value <= 20):
                continue
            window = tokens[idx + 1 : idx + 3]
            if any(w in item_nouns for w in window):
                return value
        return None

    def _budget(
        self,
        folded: str,
        count: int | None,
        assumptions: list[str],
        provenance: dict[str, str],
    ) -> tuple[float | None, BasketConstraints]:
        """Split a stated amount into a per-item cap and/or a total budget (§9.2)."""
        mentions = find_money(folded)
        if not mentions:
            return None, BasketConstraints(budget_interpretation="not_applicable")

        cap_surfaces = self._surfaces_of("budget_under")
        total_surfaces = self._surfaces_of("budget_total")

        # A number is only money if it carries monetary evidence. "2 ürün öner"
        # states a COUNT; reading it as a $2 budget would silently make every
        # multi-item request unsatisfiable.
        mentions = [m for m in mentions if self._is_monetary(folded, m, cap_surfaces, total_surfaces)]
        if not mentions:
            return None, BasketConstraints(budget_interpretation="not_applicable")

        # Classify every amount by its NEAREST budget marker, looking both ways.
        # "her biri 100 dolar altında, toplam 180 dolar bütçeyle" states two
        # different constraints and must produce two independent checks.
        capped = [m for m in mentions if self._classify(folded, m, cap_surfaces, total_surfaces) == "per_item"]
        totalled = [m for m in mentions if self._classify(folded, m, cap_surfaces, total_surfaces) == "total"]

        if capped and totalled:
            cap_m, total_m = capped[0], totalled[0]
            for m, kind in ((cap_m, "per-product maximum"), (total_m, "total budget")):
                if m.currency is None:
                    m.currency = CATALOG_CURRENCY
            assumptions.append(
                f"Two separate limits were stated: {cap_m.amount:g} is a MAXIMUM PRICE PER "
                f"PRODUCT and {total_m.amount:g} is a TOTAL budget for the whole result. "
                "They are validated independently."
            )
            provenance["budget_amount_raw"] = "explicit_in_text"
            provenance["budget_currency_raw"] = "explicit_in_text"
            provenance["max_price_per_item_usd"] = "explicit_in_text"
            provenance["total_budget_usd"] = "explicit_in_text"
            currency = total_m.currency or CATALOG_CURRENCY
            usable = currency == CATALOG_CURRENCY
            return (
                cap_m.amount if usable else None,
                BasketConstraints(
                    budget_amount_raw=total_m.amount,
                    budget_currency_raw=currency,
                    total_budget_usd=total_m.amount if usable else None,
                    budget_interpretation="both",
                ),
            )

        money = mentions[0]
        window = money.trailing
        has_cap = bool(capped) or self._contains_surface(window, cap_surfaces) or self._contains_surface(
            folded, cap_surfaces
        )
        has_total = bool(totalled) or self._contains_surface(window, total_surfaces) or self._contains_surface(
            folded, total_surfaces
        )

        interpretation: BudgetInterpretation
        if has_total and has_cap:
            interpretation = "total_for_all_items"
            assumptions.append(
                "The request contains both budget wording and a comparative; the amount is "
                "read as a TOTAL budget for the whole result. Alternative reading: a per-item cap."
            )
        elif has_total:
            interpretation = "total_for_all_items"
            assumptions.append(
                f"'{money.amount:g}' is read as a TOTAL budget for the whole result because the "
                "request describes the buyer's budget rather than the individual product."
            )
        elif has_cap:
            interpretation = "per_item"
            assumptions.append(
                f"'{money.amount:g}' is read as a MAXIMUM PRICE PER PRODUCT because the request "
                "describes the product ('under X'), not the buyer's overall budget."
            )
        elif count is not None and count > 1:
            interpretation = "total_for_all_items"
            assumptions.append(
                "No budget or comparative wording was found; with more than one product "
                "requested the amount is read as a TOTAL. Alternative reading: a per-item cap."
            )
        else:
            interpretation = "per_item"
            assumptions.append(
                "No budget or comparative wording was found; the amount is read as a "
                "MAXIMUM PRICE PER PRODUCT. Alternative reading: a total budget."
            )

        currency = money.currency
        if currency is None:
            currency = CATALOG_CURRENCY
            assumptions.append(
                f"No currency was stated; the amount is read as {CATALOG_CURRENCY}, the "
                "catalog currency. No conversion was performed."
            )
            provenance["budget_currency_raw"] = "inferred"
        else:
            provenance["budget_currency_raw"] = "explicit_in_text"
        provenance["budget_amount_raw"] = "explicit_in_text"

        usd_amount = money.amount if currency == CATALOG_CURRENCY else None
        basket = BasketConstraints(
            budget_amount_raw=money.amount,
            budget_currency_raw=currency,
            total_budget_usd=usd_amount if interpretation in ("total_for_all_items", "both") else None,
            budget_interpretation=interpretation,
        )
        per_item_cap = (
            usd_amount if interpretation in ("per_item", "both") else None
        )
        if per_item_cap is not None:
            provenance["max_price_per_item_usd"] = "explicit_in_text"
        if basket.total_budget_usd is not None:
            provenance["total_budget_usd"] = "explicit_in_text"
        return per_item_cap, basket

    def _categories(
        self, text: str, tokens: list[str], analysis: TextAnalysis
    ) -> tuple[str | None, list[str], bool]:
        """Decide which category signals may be hard and which stay soft."""
        marker_positions = [i for i, t in enumerate(tokens) if t in _RECIPIENT_MARKERS]
        hints: set[str] = set()
        direct: set[str] = set()

        for hit in analysis.by_kind("category"):
            hints.update(hit.concept.categories)
            span_tokens = hit.source_span.split()
            start = self._span_start(tokens, span_tokens)
            if start is None:
                continue
            end = start + len(span_tokens)
            in_recipient_clause = any(
                start < pos and (pos - end) <= 3 for pos in marker_positions
            )
            if not in_recipient_clause:
                direct.update(hit.concept.categories)

        mandatory: str | None = None
        low_confidence = False
        if len(direct) == 1:
            mandatory = next(iter(direct))
        elif len(direct) > 1:
            # Conflicting explicit categories: never guess a hard filter.
            low_confidence = True
        return mandatory, sorted(hints), low_confidence

    @staticmethod
    def _span_start(tokens: list[str], span_tokens: list[str]) -> int | None:
        n = len(span_tokens)
        for i in range(len(tokens) - n + 1):
            if tokens[i : i + n] == span_tokens:
                return i
        return None

    def _first_concept(self, analysis: TextAnalysis, kind: str) -> str | None:
        hits = analysis.by_kind(kind)
        return sorted(h.id for h in hits)[0] if hits else None

    def _surfaces_of(self, concept_id: str) -> tuple[str, ...]:
        concept = self.lex.concept(concept_id)
        return concept.surfaces if concept else ()

    def _is_monetary(
        self,
        folded: str,
        money: MoneyMention,
        cap_surfaces: tuple[str, ...],
        total_surfaces: tuple[str, ...],
    ) -> bool:
        """Does this number actually denote money?"""
        first_word = money.trailing.strip().split(" ")[0] if money.trailing.strip() else ""
        if first_word and any(surface_matches(n, first_word) for n in _ITEM_NOUNS):
            return False  # "2 ürün" -> a count, never a budget
        if money.currency_explicit:
            return True
        return self._classify(folded, money, cap_surfaces, total_surfaces) is not None

    def _classify(
        self,
        folded: str,
        money: MoneyMention,
        cap_surfaces: tuple[str, ...],
        total_surfaces: tuple[str, ...],
    ) -> str | None:
        """Which marker sits closest to this amount, on either side?

        Turkish puts the marker after the amount ("100 dolar altında") but also
        before it ("toplam 500 dolar"), so both directions are searched and the
        nearest match wins. Distance, not presence, is the discriminator.
        """
        lead_start = max(0, money.start - 24)
        leading = folded[lead_start : money.start]
        trailing = money.trailing

        def nearest(surfaces: tuple[str, ...]) -> int | None:
            best: int | None = None
            for s in surfaces:
                if not s:
                    continue
                pattern = rf"(?<![a-z0-9]){re.escape(s)}"
                for match in re.finditer(pattern, trailing):
                    best = match.start() if best is None else min(best, match.start())
                    break
                for match in re.finditer(pattern, leading):
                    distance = len(leading) - match.end()
                    best = distance if best is None else min(best, distance)
            return best

        cap_at, total_at = nearest(cap_surfaces), nearest(total_surfaces)
        if cap_at is None and total_at is None:
            return None
        if total_at is None:
            return "per_item"
        if cap_at is None:
            return "total"
        return "per_item" if cap_at <= total_at else "total"

    @staticmethod
    def _contains_surface(haystack: str, surfaces: tuple[str, ...]) -> bool:
        for s in surfaces:
            if not s:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(s)}", haystack):
                return True
        return False

    @staticmethod
    def _unsupported_currency(basket: BasketConstraints) -> str | None:
        ccy = basket.budget_currency_raw
        if ccy and ccy != CATALOG_CURRENCY:
            return ccy
        return None


def parse_intent(raw_query: str, lexicon: Lexicon | None = None) -> UserIntent:
    return IntentParser(lexicon).parse(raw_query)
