"""The bilingual layer: Turkish casefolding, and the structural guarantees that
keep the lexicon honest (§6.3).

The point of the structural and coverage tests is that a claim about *when* the
lexicon was written would be unverifiable. These assert properties of the file
instead: no product ids, no official-query strings, no concept that maps to a
product, and no entry that only ever earns its keep on an official query.
"""

from __future__ import annotations

import re

import pytest
import yaml

from alfiq.config import LEXICON_PATH, OFFICIAL_QUERIES
from alfiq.lexicon import get_lexicon
from alfiq.pipeline import Catalog
from alfiq.retrieve import catalog_vocabulary
from alfiq.textutils import ascii_fold, surface_matches, tr_casefold

from queries import GENERALIZATION_QUERIES, NON_OFFICIAL_CORPUS


# --------------------------------------------------------- Turkish casefold
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("İYİ", "iyi"),      # dotted capital I -> dotted i
        ("IYI", "ıyı"),      # dotless capital I -> dotless ı
        ("Işık", "ışık"),
        ("İstanbul", "istanbul"),
        ("STOKTA", "stokta"),
    ],
)
def test_tr_casefold_handles_the_dotted_dotless_pair(raw, expected):
    assert tr_casefold(raw) == expected


def test_python_builtins_get_this_wrong():
    """The reason this module exists at all."""
    assert "IYI".casefold() == "iyi"          # wrong for Turkish
    assert tr_casefold("IYI") == "ıyı"        # correct
    assert "İ".lower() != "i"                 # i + combining dot above
    assert tr_casefold("İ") == "i"


def test_ascii_fold_bridges_the_two_alphabets():
    assert ascii_fold("İYİ") == "iyi"
    assert ascii_fold("IYI") == "iyi"
    assert ascii_fold("çaydanlık") == "caydanlik"


@pytest.mark.parametrize(
    "surface,inflected",
    [
        ("stok", "stokta"),
        ("kahve", "kahvesi"),
        ("hediye", "hediyelik"),
        ("butce", "butceyle"),
        ("puanli", "puanli"),
    ],
)
def test_agglutinative_matching(surface, inflected):
    assert surface_matches(surface, inflected)


def test_prefix_matching_never_crosses_a_word_boundary():
    """Regression: "handmade" must not match the phrase "handmade pure solid"."""
    assert not surface_matches("handmade", "handmade pure solid")
    assert not surface_matches("spa", "spa wellness basin")


def test_short_tokens_do_not_fuzzy_match():
    assert not surface_matches("bir", "bar")


# ------------------------------------------------------ structural honesty
@pytest.fixture(scope="module")
def raw_lexicon() -> dict:
    return yaml.safe_load(LEXICON_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def lexicon_text() -> str:
    return LEXICON_PATH.read_text(encoding="utf-8")


def test_lexicon_contains_no_product_ids(lexicon_text: str):
    assert re.search(r"ALF-\d{4}", lexicon_text) is None


def test_lexicon_contains_no_official_query_string(lexicon_text: str):
    folded = ascii_fold(lexicon_text)
    for query in OFFICIAL_QUERIES:
        assert ascii_fold(query) not in folded


def test_no_concept_maps_to_a_specific_product(raw_lexicon: dict):
    catalog = Catalog.load()
    names = {ascii_fold(p.name) for p in catalog.products}
    for concept in raw_lexicon["concepts"]:
        for surface in list(concept.get("tr", [])) + list(concept.get("en", [])):
            folded = ascii_fold(str(surface))
            assert folded not in names, f"{concept['id']} maps to a product name"
            # A surface long enough to be a product title is a smell in itself.
            assert len(folded.split()) <= 3


def test_every_concept_target_is_a_real_catalog_category(raw_lexicon: dict):
    catalog = Catalog.load()
    real = {p.category_canonical for p in catalog.products if p.category_canonical}
    for concept in raw_lexicon["concepts"]:
        for category in concept.get("categories", []):
            assert category in real, f"{concept['id']} targets an unknown category {category}"


def test_every_entry_earns_its_place(raw_lexicon: dict):
    """Each concept must be attested in catalog vocabulary OR fire on a
    non-official query. An entry that only ever helps on an official query is
    memorisation dressed as vocabulary and must be deleted."""
    lex = get_lexicon()
    catalog = Catalog.load()
    vocabulary = catalog_vocabulary(catalog.products)

    fired: set[str] = set()
    for query in NON_OFFICIAL_CORPUS:
        fired.update(h.id for h in lex.analyze(query).hits)

    attested: set[str] = set()
    for concept in lex.concepts:
        for surface in concept.en:
            if all(word in vocabulary for word in surface.split()):
                attested.add(concept.id)
                break

    orphans = [c.id for c in lex.concepts if c.id not in fired and c.id not in attested]
    assert not orphans, f"lexicon entries that earn their place only on official queries: {orphans}"


def test_generalization_queries_are_materially_different_from_official_ones():
    official = {ascii_fold(q) for q in OFFICIAL_QUERIES}
    for query in GENERALIZATION_QUERIES:
        folded = ascii_fold(query)
        assert folded not in official
        for other in official:
            shared = set(folded.split()) & set(other.split())
            assert len(shared) <= 3, f"{query!r} is too close to an official query"
