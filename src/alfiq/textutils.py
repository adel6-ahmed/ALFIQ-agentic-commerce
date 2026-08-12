"""Turkish-aware text normalisation.

Python's ``str.lower()`` and ``str.casefold()`` both mishandle the Turkish
dotted/dotless i pair:

    "İ".lower()      -> "i\\u0307"   (i + COMBINING DOT ABOVE, not "i")
    "I".lower()      -> "i"          (should be "ı" in Turkish)
    "IYI".casefold() -> "iyi"        (should be "ıyı")

Every comparison in this project therefore goes through :func:`tr_casefold`,
and :func:`ascii_fold` additionally strips diacritics so that a user typing
"cezve" without Turkish characters still matches "çezve"-style vocabulary.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from .config import FUZZY_THRESHOLD, MIN_PREFIX_LEN

_COMBINING_DOT_ABOVE = "\u0307"

# Applied BEFORE str.lower() so the Turkish pair resolves correctly.
_TR_UPPER_MAP = str.maketrans({"İ": "i", "I": "ı", "Ş": "ş", "Ğ": "ğ", "Ü": "ü", "Ö": "ö", "Ç": "ç"})

_ASCII_MAP = str.maketrans(
    {"ı": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c", "â": "a", "î": "i", "û": "u"}
)

_TOKEN_RE = re.compile(r"[0-9]+(?:[.,][0-9]+)?|[^\W\d_]+", re.UNICODE)


def tr_casefold(text: str) -> str:
    """Casefold ``text`` with correct Turkish dotted/dotless i handling."""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    text = text.translate(_TR_UPPER_MAP)
    text = text.lower()
    # Any combining dot above that survived decomposition is dropped.
    text = unicodedata.normalize("NFD", text).replace(_COMBINING_DOT_ABOVE, "")
    return unicodedata.normalize("NFC", text)


def ascii_fold(text: str) -> str:
    """Turkish casefold plus diacritic removal, for tolerant matching."""
    folded = tr_casefold(text).translate(_ASCII_MAP)
    decomposed = unicodedata.normalize("NFD", folded)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def neutral_casefold(text: str) -> str:
    """Locale-NEUTRAL casefold, for English catalog enum values.

    ``tr_casefold`` is correct for user text and wrong for catalog data: the
    stock value ``"IN STOCK"`` is English, and Turkish casefolding turns its
    dotted I into "ı", so ``"IN STOCK"`` would stop matching ``in_stock``.
    Catalog-side canonicalisation therefore uses this function, user-side
    matching uses :func:`tr_casefold`, and the distinction is tested.
    """
    if not text:
        return ""
    folded = unicodedata.normalize("NFC", text).casefold()
    folded = unicodedata.normalize("NFD", folded).replace(_COMBINING_DOT_ABOVE, "")
    return unicodedata.normalize("NFC", folded).replace("\u0131", "i")


def normalize_whitespace(text: str) -> str:
    """Collapse internal runs of whitespace and strip the ends."""
    return re.sub(r"\s+", " ", text).strip()


def tokenize(text: str) -> list[str]:
    """Split ``text`` into folded word/number tokens."""
    return [ascii_fold(tok) for tok in _TOKEN_RE.findall(text or "")]


def ngrams(tokens: list[str], max_n: int = 3) -> list[tuple[int, int, str]]:
    """Return ``(start, end, phrase)`` for every n-gram up to ``max_n``.

    Longer phrases come first so that "turkish coffee" is preferred over the
    bare token "coffee" when both would match.
    """
    out: list[tuple[int, int, str]] = []
    for n in range(min(max_n, len(tokens)), 0, -1):
        for i in range(len(tokens) - n + 1):
            out.append((i, i + n, " ".join(tokens[i : i + n])))
    return out


def similar(a: str, b: str) -> float:
    """Similarity ratio of two already-folded strings."""
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def surface_matches(surface: str, candidate: str) -> bool:
    """Does agglutinated ``candidate`` express lexicon surface form ``surface``?

    Turkish is agglutinative, so equality is the wrong test: ``stokta`` carries
    ``stok``, ``kahvesi`` carries ``kahve``, ``hediyelik`` carries ``hediye``.
    We accept an exact match, a long-enough prefix relationship in either
    direction, or a close fuzzy match.
    """
    if not surface or not candidate:
        return False
    if surface == candidate:
        return True
    # The prefix rule models Turkish suffixes *inside* one word. Without this
    # guard "handmade" would match the phrase "handmade pure solid", which is a
    # different claim entirely.
    if surface.count(" ") != candidate.count(" "):
        return False
    if len(surface) >= MIN_PREFIX_LEN and candidate.startswith(surface):
        return True
    if len(candidate) >= MIN_PREFIX_LEN and surface.startswith(candidate):
        # Allow at most a short inflectional gap ("kahve" vs "kahvesi").
        return len(surface) - len(candidate) <= 3
    if min(len(surface), len(candidate)) >= MIN_PREFIX_LEN:
        return similar(surface, candidate) >= FUZZY_THRESHOLD
    return False


def is_turkish_infinitive(token: str) -> bool:
    """True for Turkish verb infinitives (``-mak`` / ``-mek``).

    A morphological rule, not a word list: "demlemek", "yakmak" and "harcamak"
    are grammar, not commerce vocabulary, and must not be mistaken for a product
    the catalog fails to carry. Applied only to tokens that resolved to no
    concept, so a noun like "yemek" that IS a concept is never affected.
    """
    return len(token) >= 5 and token.endswith(("mak", "mek"))


def truncate(text: str, limit: int) -> str:
    """Bound untrusted text before it is placed in a prompt."""
    text = normalize_whitespace(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
