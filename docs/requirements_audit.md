# Requirement-to-evidence audit

Every mandatory item from the case study PDF, and every hard constraint from the build spec, mapped
to the file, test or artifact that satisfies it. Anything not implemented is listed at the bottom
rather than quietly omitted.

Regenerate the artifact side of this with `make demo-offline && make verify`.

---

## A. PDF "Zorunlu" (mandatory) items

| # | Requirement (Turkish original) | Evidence | Status |
|---|---|---|---|
| 1 | Katalog kaynağından ürün verilerinin çekilmesi | `src/alfiq/ingest.py`; `tests/test_snapshot_facts.py::test_envelope_is_an_object_with_the_documented_keys`, `::test_checksum_matches_and_loader_is_clean` | ✅ automatically tested |
| 2 | Ürün verisinin normalize bir yapıya dönüştürülmesi (alan eşleme ve doğrulama) | `src/alfiq/normalize.py`, `models.Product`; `tests/test_normalize.py` (37 tests); artifact `outputs/catalog_normalized.csv` | ✅ automatically tested |
| 3 | Serbest metinle gelen bir kullanıcı talebinin alınması | `src/alfiq/intent.py`, `cli.recommend`, `POST /recommend` | ✅ automatically tested |
| 4 | Talebi yorumlayıp katalogdan uygun ürünleri seçen LLM tabanlı akış | `src/alfiq/llm/` (`anthropic_provider.py`, `strategies.py`), `prompts/shortlist_scoring.v1.md`; `tests/test_scoring_completeness.py` (27 tests) | ⚠️ implemented, **not externally verified** — no real API call made |
| 5 | Seçilen ürünlerin gerekçesiyle yapılandırılmış (JSON) çıktı olarak üretilmesi | `outputs/offline/query_{1,2,3}.json`; `tests/test_official_queries.py::test_required_pdf_fields_are_present`; `make verify` | ✅ automatically tested |
| 6 | Kısa README ile yapının ve çalıştırma adımlarının aktarılması | `README.md` | ✅ manually verified |

### PDF output-field requirements

| Required field | Where in the contract |
|---|---|
| Kullanıcı talebi (ham metin) | `query.raw` — echoed unmodified, asserted by `test_the_query_is_echoed_unmodified` |
| Önerilen ürünler (id, ad, fiyat, url) | `recommendations[].id/name/price/url` — every value re-checked against the catalog in `validate.py` |
| Her ürün için seçim gerekçesi | `recommendations[].reason` — composed by code, numerically grounded |
| Çalışma zamanı (timestamp) | `timestamp` (ISO-8601 UTC) |

---

## B. PDF "Bonus" items

| Requirement | Evidence | Status |
|---|---|---|
| Google Sheets aktarımı (CSV çıktı da kabul edilir) | `outputs/catalog_normalized.csv`, `src/alfiq/export.py`; import steps in README | ✅ CSV delivered; Sheets API deliberately not built |
| Hata yönetimi, retry ve loglama | `logging_utils.py`, backoff+jitter in `anthropic_provider.py`, separate `transport_retries` / `repair_attempts` counters; real log at `logs/demo_offline.jsonl` | ✅ automatically tested |
| Akışın tekrar çalıştırılabilir olması | `test_identical_inputs_produce_identical_business_results`, `test_shuffled_input_order_produces_an_identical_result`, `export.strip_volatile()` | ✅ automatically tested |
| Canlı kaynaktan veri çekilmesi | `src/alfiq/live.py`; `tests/test_live_source.py` — 18 offline tests plus 2 opt-in `@pytest.mark.integration`. Only the two permitted endpoints; every failure mode degrades to the snapshot. | ✅ automatically tested |
| Agent workflow yaklaşımları (ör. MCP) | `src/alfiq/mcp_server/server.py`, 5 tools; `tests/test_mcp_server.py` (13 tests via in-process SDK client session) | ✅ automatically tested |

---

## C. Build-spec hard constraints (§5) and anti-goals

| Constraint | How it is enforced | Test |
|---|---|---|
| Evaluation runs on the attached snapshot | `SnapshotLoader` is the only mandatory source | `test_checksum_matches_and_loader_is_clean` |
| No HTML scraping | The live loader reaches only the two permitted `products.json` endpoints and requests `application/json`; no HTML page is ever fetched and no scraping library is installed | `test_only_the_two_permitted_endpoints_are_accepted` |
| A live failure must never break a run | Every failure mode degrades to the full snapshot with the reason reported | `test_every_live_failure_mode_degrades_to_the_snapshot`, `test_a_live_failure_still_answers_the_official_query_correctly` |
| No hallucinated products or fields | Every recommended id/name/price/url re-verified against the catalog | `test_the_recommendations_invariant_holds`, `test_an_injected_id_returned_by_a_model_is_discarded` |
| No fabricated ratings, stock, review counts, exchange rates | Missing stays missing and is surfaced; no FX without explicit config | `test_missing_rating_stays_missing`, `test_no_exchange_rate_appears_anywhere_in_an_unsupported_currency_response` |
| Three official queries run unmodified, in Turkish | `config.OFFICIAL_QUERIES`, used verbatim by `cli demo` | `test_the_query_is_echoed_unmodified` |
| Never fabricate evidence | No screenshot, transcript, log excerpt or spreadsheet link is claimed anywhere | — |
| Snapshot file is immutable | Copied verbatim, checksummed, opened read-only | `test_checksum_mismatch_is_reported` |
| LLM never picks the basket / does arithmetic | Model returns categorical levels only; prices are withheld from the prompt entirely | `test_candidates_are_sent_as_delimited_data_without_prices` |
| No model-generated decimal scores | Weight table lives in `config.MATCH_LEVEL_WEIGHTS` | `test_combined_relevance_is_a_documented_function_of_both_signals` |
| Optimiser sees the full scored shortlist | `assemble()` receives every scored candidate | `test_optimizer_finds_a_lower_ranked_valid_pair` |
| A model-unscored candidate is never dropped | Falls back to lexical with `llm_level: "unscored"` | `test_a_missing_assessment_falls_back_to_lexical_and_is_never_dropped` |
| Basket total never compared to a per-item cap | Two independent sub-checks, no shared verdict field | `test_per_item_cap_never_compares_the_basket_total` |
| No basket exceeds its total budget under any status | Combination validity checked before selection **and** recomputed in validation | `test_basket_never_exceeds_its_total_under_any_status`, `test_two_individually_eligible_products_can_still_break_the_basket` |
| No out-of-stock product in `recommendations` | System invariant in `assemble()` + `validate()`, independent of what the user said | `test_query_3_returns_only_in_stock_products` |
| No duplicate products in one result | Unconditional invariant, not an intent toggle | `test_the_same_product_is_never_recommended_twice` |
| Never pad to a count or a default maximum | `max_results` is a ceiling; explicit counts are never exceeded | `test_max_results_is_a_ceiling_not_a_target`, `test_results_are_never_padded_with_invalid_products` |
| No budget claim when no budget was stated | `applicable:false` + `not_applicable_reason` | `test_no_budget_claims_nothing` |
| Unevaluable request ≠ `no_match` | `clarification_required` with preserved raw currency | `test_unsupported_currency_asks_for_clarification_and_invents_no_rate` |
| No reason contains an unsupported number | Grounding guard rejects and rebuilds | `test_a_fabricated_price_in_a_model_basis_is_rejected` |
| Range price never shown as a single number | One deterministic formatter | `test_a_range_is_never_shown_as_a_single_number` |
| No duplicated price fields that can drift | Flat fields internal/CSV only; one `price` object in public JSON | schema in `models.py` |
| Lexicon earns its keep beyond official queries | Structural + coverage assertions | `test_every_entry_earns_its_place`, `test_lexicon_contains_no_official_query_string` |
| Relevance floor is one global constant | `config.RELEVANCE_FLOOR`, echoed as `relevance_threshold` | `test_the_relevance_floor_is_one_global_constant_not_a_per_query_value` |
| No hard-coded answers in any provider | Source scan over all provider/strategy files | `test_no_provider_or_strategy_branches_on_an_official_query`, `test_no_source_file_contains_a_catalog_product_id` |
| Offline never presented as an LLM result | `meta.provider` label + `make verify` gate on `outputs/llm/` | `test_offline_runs_are_labelled_as_offline`, `test_fake_results_are_labelled_fake_and_rejected_as_llm_provenance` |
| System can say `no_match` | Relevance floor via `resolution_ratio` | `test_out_of_scope_requests_return_no_match` |

---

## D. §3 dataset defects — each covered individually

| Defect | Test |
|---|---|
| 3 string prices, three distinct formats | `test_three_string_prices_parse_to_numbers`, `test_parse_decimal_disambiguates_separators` |
| `price_max` three states (null / valued / key absent) | `test_price_max_has_exactly_three_states`, `test_absent_price_max_key_uses_get_not_indexing` |
| `ALF-0037` string price **and** non-null `price_max` | `test_alf_0037_combines_string_price_and_a_range` |
| Four stock spellings → two states | `test_four_stock_spellings_collapse_to_two_states` |
| Category whitespace/case + alias + null | `test_category_variants_canonicalise_without_overwriting_the_source`, `test_null_category_is_inferred_into_a_separate_field` |
| 12 null ratings paired with 0 reviews | `test_twelve_null_ratings_each_paired_with_zero_reviews` |
| `ALF-0013` string rating `"5,0"` | `test_string_rating_with_decimal_comma_is_parsed` |
| `ALF-0025` rating with null review_count | `test_only_alf_0025_has_unknown_review_support`, `test_zero_reviews_and_unknown_reviews_are_different_states` |
| Rating degeneracy (4.9–5.0) | `test_rating_is_a_near_degenerate_ranking_signal` |
| `ALF-0034` name whitespace | `test_name_whitespace_is_normalised` |
| Turkish `İ/ı` casefolding | `test_tr_casefold_handles_the_dotted_dotless_pair`, `test_python_builtins_get_this_wrong` |
| **Synthetic** (absent from the snapshot): duplicate id/url, inverted range, non-positive price, malformed URL, unexpected currency | `test_inverted_price_range_is_flagged_and_neutralised`, `test_non_positive_price_is_flagged`, `test_malformed_url_is_flagged`, `test_unexpected_currency_is_flagged`, `test_report_finds_no_duplicates_and_no_malformed_urls` |

---

## D-bis. Independent mutation audit (external reviewer, Windows/Python 3.11)

A separate reviewer re-ran the suite on a different machine and mutated seven invariants.
Result: **238 passed** reproduced independently; five mutations were caught immediately.
Two were not, and both were investigated rather than dismissed:

| Mutation | Original result | Investigation | Action |
|---|---|---|---|
| Remove the out-of-stock exclusion from `assemble()` | not caught | Real test gap. The product **did** leak into basket assembly; `validate()` caught it and the bounded repair dropped it, so the final output stayed correct and nothing failed. The invariant held — but only at the layer below the one that should own it. | Added `tests/test_invariant_layers.py`: `assemble()` is now asserted directly, and every official query must consume **zero** repair budget so a silent self-heal can never again read as correct. Mutation now fails 2 tests. |
| Drop the id element of the basket tie-break key | not caught | **Not a defect.** `pool.sort(key=_sort_key)` already ends with `product.id`, so the pool is totally ordered and `combinations()` is deterministic; the element is unreachable. Confirmed by constructing a genuine four-way tie and observing identical output with and without it. | Kept as protection against a future change to pool ordering, and documented as redundant in both `assemble.py` and the README rather than presented as a live tie-break. |

Current mutation coverage: **6 of 7 caught**; the seventh is unreachable code, documented as such.

---

## E. Not implemented — stated plainly

| Item | Why |
|---|---|
| **A real LLM provider run / `outputs/llm/`** | No valid API key in the build environment. The provider is fully implemented and every path is tested with `FakeLLMProvider`, but **requirement 4 is not fully satisfied until one real run is made** (`make demo-llm`). Offline results were deliberately not relabelled as LLM results. |
| **Screen recording (2–3 min)** | No graphical environment. A literal, timed shot-by-shot script is provided at `docs/recording_script.md`; every command in it has been run and produces the stated output. |
| **Google Sheets API export** | The case study accepts CSV in its place. CSV is delivered; import instructions are in the README. No spreadsheet was created and no shareable link is claimed. |
| **n8n / Make / Zapier workflow export** | Phase 4; not reached. `POST /recommend` is the integration point and needs no new code. |
| **LLM critic** | Explicitly optional and advisory only; every check it could make is performed more reliably in code, so it was not built. |
| **Optional LLM intent-enrichment call** | Prompt written (`prompts/intent_enrichment.v1.md`) and the `low_confidence` flag is computed, but the call is **not wired in** — the deterministic parser resolved every official and generalisation query without it, and adding a call to look more "agentic" is an anti-goal. |
