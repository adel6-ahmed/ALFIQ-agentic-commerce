"""Guards that the artefacts themselves stay honest.

Three separate claims are asserted here:

* no component contains a hard-coded product id, a query-specific branch, or a
  prewritten answer for the official queries (§6.7);
* the data-quality report actually reports every documented defect class, and
  refuses to make an outlier claim about a category that is too small (§12.1);
* the CSV carries the raw value beside the cleaned value for every field that
  needed work, which is what makes it WMS/ERP-usable rather than merely tidy.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pytest

from alfiq.config import OFFICIAL_QUERIES, OUTLIER_MIN_CATEGORY_SIZE, PROJECT_ROOT
from alfiq.export import CSV_COLUMNS, responses_match, write_catalog_csv, write_json
from alfiq.quality import build_report

SRC = PROJECT_ROOT / "src" / "alfiq"
PRODUCT_ID_RE = re.compile(r"ALF-\d{4}")


def _source_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def _prompt_files() -> list[Path]:
    return sorted((PROJECT_ROOT / "prompts").glob("*.md"))


# =========================================================== no hard-coding
def test_no_source_file_contains_a_catalog_product_id():
    offenders = {}
    for path in _source_files():
        found = PRODUCT_ID_RE.findall(path.read_text(encoding="utf-8"))
        if found:
            offenders[path.name] = sorted(set(found))
    assert offenders == {}, f"product ids hard-coded in source: {offenders}"


def test_no_prompt_contains_a_catalog_product_id_or_an_official_query():
    for path in _prompt_files():
        text = path.read_text(encoding="utf-8")
        assert not PRODUCT_ID_RE.search(text), f"{path.name} names a product id"
        for query in OFFICIAL_QUERIES:
            assert query not in text, f"{path.name} embeds an official query"


def test_no_provider_or_strategy_branches_on_an_official_query():
    """The three official strings may appear only in config, as the run list."""
    for path in _source_files():
        if path.name == "config.py":
            continue
        text = path.read_text(encoding="utf-8")
        for query in OFFICIAL_QUERIES:
            assert query not in text, f"{path.name} contains an official query string"


def test_providers_contain_no_query_specific_branching():
    for name in ("fake.py", "offline strategies", "strategies.py", "anthropic_provider.py"):
        path = SRC / "llm" / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8").lower()
        for banned in ("hediyelik", "spa işletmesi", "türk kahvesi", "turkish coffee"):
            assert banned not in text, f"{name} branches on query content: {banned!r}"


# ======================================================== data quality report
@pytest.fixture(scope="module")
def report(real_catalog):
    return build_report(real_catalog.snapshot, real_catalog.products)


def test_report_confirms_the_envelope_and_the_checksum(report, real_catalog):
    env = report["envelope"]
    assert env["actual_product_count"] == 40
    assert env["product_count_matches"] is True
    assert env["sha256"] == real_catalog.snapshot.sha256
    assert env["currency"] == "USD"


def test_report_records_the_absent_price_max_key_by_id(report):
    absent = report["price"]["price_max_states"]["key_absent"]
    assert absent == ["ALF-0028"]
    assert report["schema_and_missing_values"]["keys_absent_from_some_records"]["price_max"] == absent


def test_report_separates_the_three_price_max_states(report):
    states = report["price"]["price_max_states"]
    assert states["present_null_single_price"] == 26
    assert len(states["present_valued_variant_range"]) == 13
    assert len(states["key_absent"]) == 1


def test_report_lists_every_string_price_with_its_parsed_value(report):
    examples = {e["id"]: (e["raw"], e["parsed"]) for e in report["price"]["string_examples"]}
    assert examples["ALF-0004"] == ("$456.00", 456.0)
    assert examples["ALF-0019"] == ("189,00 USD", 189.0)
    assert examples["ALF-0037"] == ("302", 302.0)


def test_report_shows_four_stock_spellings_collapsing_to_two_states(report):
    assert len(report["stock"]["raw_value_counts"]) == 4
    assert set(report["stock"]["normalized_counts"]) <= {"IN_STOCK", "OUT_OF_STOCK", "UNKNOWN"}


def test_report_distinguishes_zero_reviews_from_unknown_reviews(report):
    ratings = report["ratings_and_reviews"]
    assert len(ratings["null_rating_with_zero_reviews"]) == 12
    assert ratings["rating_present_review_count_unknown"] == ["ALF-0025"]
    assert ratings["review_count_state_counts"]["unknown"] == 1


def test_report_states_the_rating_degeneracy_rather_than_hiding_it(report):
    low, high = report["ratings_and_reviews"]["observed_rating_range"]
    assert high - low <= 0.1
    assert "separates almost nothing" in report["ratings_and_reviews"]["degeneracy_note"]


def test_report_finds_no_duplicates_and_no_malformed_urls(report):
    assert report["duplicates"] == {"duplicate_ids": {}, "duplicate_urls": {}}
    assert report["invalid_values"]["malformed_url"] == []
    assert report["invalid_values"]["unexpected_currency"] == []


def test_small_categories_are_reported_as_insufficient_sample_not_as_clean(report):
    outliers = report["price_outliers_by_category"]
    assert outliers, "no categories were evaluated"
    for category, section in outliers.items():
        if section["status"] == "insufficient_sample":
            assert section["n"] < OUTLIER_MIN_CATEGORY_SIZE
        else:
            assert section["n"] >= OUTLIER_MIN_CATEGORY_SIZE
            assert "threshold_modified_z" in section
    assert any(s["status"] == "insufficient_sample" for s in outliers.values())


def test_report_is_json_serialisable(report, tmp_path):
    path = write_json(report, tmp_path / "q.json")
    assert json.loads(path.read_text(encoding="utf-8"))["envelope"]["actual_product_count"] == 40


# ==================================================================== CSV
def test_csv_carries_raw_and_cleaned_values_side_by_side(real_catalog, tmp_path):
    products = real_catalog.products
    path = write_catalog_csv(products, tmp_path / "catalog.csv")
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 40
    assert list(rows[0]) == CSV_COLUMNS

    by_id = {r["id"]: r for r in rows}
    # the string price keeps its source form next to the parsed number
    assert by_id["ALF-0004"]["price_raw"] == "$456.00"
    assert by_id["ALF-0004"]["price_min"] == "456.0"
    # the whitespace name keeps its source form
    assert by_id["ALF-0034"]["name_raw"].startswith("  ")
    assert not by_id["ALF-0034"]["name"].startswith(" ")
    # the normalised stock value sits beside the odd spelling
    assert by_id["ALF-0010"]["stock_raw"] == "IN STOCK"
    assert by_id["ALF-0010"]["stock"] == "IN_STOCK"
    # inferred category never overwrites the (null) source category
    assert by_id["ALF-0016"]["category_raw"] == ""
    assert by_id["ALF-0016"]["category_inferred"] == "Copper Drinkware"
    # defects travel with the row
    assert "price_range" in by_id["ALF-0037"]["defects"]


def test_csv_price_display_never_shows_a_range_as_one_number(real_catalog, tmp_path):
    products = real_catalog.products
    path = write_catalog_csv(products, tmp_path / "catalog.csv")
    for row in csv.DictReader(path.open(encoding="utf-8")):
        if row["price_is_range"] == "True":
            assert "–" in row["price_display"], row


# =========================================================== volatile fields
def test_volatile_fields_are_excluded_from_the_comparison_helper(offline_pipeline):
    a = offline_pipeline.run(OFFICIAL_QUERIES[0]).model_dump(mode="json")
    b = offline_pipeline.run(OFFICIAL_QUERIES[0]).model_dump(mode="json")
    assert a["run_id"] != b["run_id"], "run_id should differ between runs"
    assert responses_match(a, b), "business result changed between two identical runs"
