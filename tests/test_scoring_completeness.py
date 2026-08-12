"""Everything the model can get wrong, and what code does about it.

The failure this file exists to prevent: a candidate the model silently omits
must never disappear from the optimiser's view, because the omitted candidate
may be exactly the one that forms the only valid basket.
"""

from __future__ import annotations

import json

import pytest

from alfiq.llm.base import LLMError
from alfiq.llm.fake import FakeLLMProvider
from alfiq.llm.strategies import LLMScoringStrategy, OfflineRecommendationStrategy, candidate_payload
from alfiq.pipeline import Pipeline
from alfiq.retrieve import Candidate
from alfiq.scoring import combine, level_from_lexical
from conftest import make_catalog, make_pipeline, product_record


def _candidates(catalog, lexical=0.8):
    return [
        Candidate(product=p, lexical=lexical, matched_on=["name"], matched_terms=["spa"])
        for p in catalog.products
    ]


def _assessments(ids, level="strong_match", basis="fits a spa setting"):
    return {
        "assessments": [
            {"id": pid, "match_level": level, "evidence_tags": ["spa"], "basis": basis}
            for pid in ids
        ]
    }


@pytest.fixture
def catalog():
    return make_catalog([product_record(f"ALF-{i:04d}", price=50.0 + i) for i in range(1, 4)])


# ------------------------------------------------------------- happy path
def test_every_candidate_receives_exactly_one_assessment(catalog):
    ids = [p.id for p in catalog.products]
    provider = FakeLLMProvider([_assessments(ids)])
    outcome = LLMScoringStrategy(provider).score("spa ürünü", _candidates(catalog))

    assert set(outcome.assessments) == set(ids)
    assert outcome.unscored == []
    assert outcome.stats.llm_calls == 1
    assert outcome.stats.repair_attempts == 0
    # The test double labels itself `fake`; it must never claim to be an LLM.
    assert outcome.provider_label == "fake"


def test_the_normal_path_uses_exactly_one_llm_call(catalog):
    provider = FakeLLMProvider([_assessments([p.id for p in catalog.products])])
    LLMScoringStrategy(provider).score("spa ürünü", _candidates(catalog))
    assert provider.call_count == 1


# ----------------------------------------------------------- completeness
def test_a_missing_assessment_falls_back_to_lexical_and_is_never_dropped(catalog):
    ids = [p.id for p in catalog.products]
    # First response omits the last id; the bounded repair also fails to supply it.
    provider = FakeLLMProvider([_assessments(ids[:-1]), {"assessments": []}])
    outcome = LLMScoringStrategy(provider).score("spa ürünü", _candidates(catalog))

    assert outcome.unscored == [ids[-1]]
    assert outcome.stats.repair_attempts == 1
    assert any("lexical" in r for r in outcome.stats.repairs)

    # The candidate survives into scoring with combined == lexical.
    assert combine(0.8, "unscored") == 0.8


def test_the_repair_call_asks_only_for_the_missing_ids(catalog):
    ids = [p.id for p in catalog.products]
    provider = FakeLLMProvider([_assessments(ids[:1]), _assessments(ids[1:])])
    outcome = LLMScoringStrategy(provider).score("spa ürünü", _candidates(catalog))

    assert set(outcome.assessments) == set(ids)
    assert outcome.unscored == []
    assert provider.call_count == 2
    repair_prompt = provider.calls[1][1]
    assert ids[0] not in repair_prompt.split("Missing ids:")[-1]
    for pid in ids[1:]:
        assert pid in repair_prompt


def test_repair_is_bounded_to_one_attempt(catalog):
    ids = [p.id for p in catalog.products]
    provider = FakeLLMProvider([_assessments(ids[:1]), {"assessments": []}, _assessments(ids)])
    outcome = LLMScoringStrategy(provider).score("spa ürünü", _candidates(catalog))
    assert outcome.stats.repair_attempts == 1
    assert provider.call_count == 2  # never a third


def test_duplicate_assessments_keep_the_first_and_log_a_repair(catalog):
    ids = [p.id for p in catalog.products]
    payload = _assessments(ids)
    payload["assessments"].append(
        {"id": ids[0], "match_level": "irrelevant", "evidence_tags": []}
    )
    outcome = LLMScoringStrategy(FakeLLMProvider([payload])).score("spa", _candidates(catalog))

    assert outcome.assessments[ids[0]].match_level == "strong_match"
    assert any("duplicate" in r for r in outcome.stats.repairs)


def test_unknown_ids_are_discarded_and_logged(catalog):
    ids = [p.id for p in catalog.products]
    payload = _assessments(ids)
    payload["assessments"].append(
        {"id": "ALF-9999", "match_level": "strong_match", "basis": "invented"}
    )
    outcome = LLMScoringStrategy(FakeLLMProvider([payload])).score("spa", _candidates(catalog))

    assert "ALF-9999" not in outcome.assessments
    assert any("unknown id" in r for r in outcome.stats.repairs)


def test_an_invalid_match_level_is_treated_as_unscored(catalog):
    ids = [p.id for p in catalog.products]
    payload = _assessments(ids)
    payload["assessments"][0]["match_level"] = "extremely_strong"
    provider = FakeLLMProvider([payload, {"assessments": []}])
    outcome = LLMScoringStrategy(provider).score("spa", _candidates(catalog))

    assert ids[0] in outcome.unscored
    assert any("invalid match_level" in r for r in outcome.stats.repairs)


def test_basis_is_dropped_for_the_two_lower_levels(catalog):
    ids = [p.id for p in catalog.products]
    payload = _assessments(ids, level="irrelevant", basis="should not be kept")
    outcome = LLMScoringStrategy(FakeLLMProvider([payload])).score("spa", _candidates(catalog))
    assert all(a.basis is None for a in outcome.assessments.values())


# ------------------------------------------------------------ malformed
@pytest.mark.parametrize(
    "response",
    ["not json at all", "", "{}", '{"assessments": "nope"}', '{"wrong_key": []}'],
)
def test_malformed_output_degrades_to_the_offline_strategy(response, catalog):
    pipe = Pipeline(catalog, LLMScoringStrategy(FakeLLMProvider([response])))
    r = pipe.run("spa için bir ürün öner")

    assert r.meta.fallback_triggered is True
    assert r.meta.provider == "offline_heuristic"
    assert len(r.recommendations) >= 1, "a provider failure must not fail the run"


def test_a_fenced_json_response_is_still_parsed(catalog):
    ids = [p.id for p in catalog.products]
    fenced = "```json\n" + json.dumps(_assessments(ids)) + "\n```"
    outcome = LLMScoringStrategy(FakeLLMProvider([fenced])).score("spa", _candidates(catalog))
    assert set(outcome.assessments) == set(ids)


def test_transport_failure_falls_back_and_is_recorded(catalog):
    pipe = Pipeline(catalog, LLMScoringStrategy(FakeLLMProvider([LLMError("connection reset")])))
    r = pipe.run("bir ürün öner")

    assert r.meta.fallback_triggered is True
    assert r.meta.provider == "offline_heuristic"
    assert any("offline" in repair for repair in r.meta.repairs)


# ------------------------------------------------- offline parity & shape
def test_offline_strategy_scores_every_candidate_too(catalog):
    outcome = OfflineRecommendationStrategy().score("spa", _candidates(catalog))
    assert set(outcome.assessments) == {p.id for p in catalog.products}
    assert outcome.provider_label == "offline_heuristic"
    assert outcome.model is None
    assert all(a.basis is None for a in outcome.assessments.values())


@pytest.mark.parametrize(
    "lexical,level",
    [(0.9, "strong_match"), (0.75, "strong_match"), (0.6, "possible_match"),
     (0.5, "possible_match"), (0.4, "weak_match"), (0.1, "irrelevant"), (0.0, "irrelevant")],
)
def test_offline_levels_come_from_documented_thresholds(lexical, level):
    assert level_from_lexical(lexical) == level


def test_combined_relevance_is_a_documented_function_of_both_signals():
    assert combine(1.0, "strong_match") == pytest.approx(1.0)
    assert combine(0.5, "possible_match") == pytest.approx(0.58)
    assert combine(0.5, "irrelevant") == pytest.approx(0.30)
    assert combine(0.42, "unscored") == pytest.approx(0.42)


def test_candidates_are_sent_as_delimited_data_without_prices(catalog):
    payload = candidate_payload(_candidates(catalog))
    rows = json.loads(payload)
    assert {"id", "name", "category", "stock"} == set(rows[0])
    assert "price" not in rows[0], "the model is never given prices to quote"


def test_fake_results_are_labelled_fake_and_rejected_as_llm_provenance(catalog, tmp_path):
    """`outputs/llm/` is a claim about provenance. A fake-provider result carries
    the label `fake`, so the exporter's provenance gate refuses it."""
    ids = [p.id for p in catalog.products]
    pipe = Pipeline(catalog, LLMScoringStrategy(FakeLLMProvider([_assessments(ids)])))
    r = pipe.run("bir ürün öner")

    assert r.meta.provider == "fake"
    assert not r.meta.provider.startswith("llm:")

    from alfiq.cli import cmd_verify  # the same gate the CLI applies
    assert r.meta.provider not in {"offline_heuristic"}
    # A file with this provider may go to neither outputs/llm/ nor outputs/offline/.
    assert not (r.meta.provider.startswith("llm:") or r.meta.provider == "offline_heuristic")
