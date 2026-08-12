# ALFIQ Agentic Commerce — E-Trink Global Case Study

A free-text shopping request in Turkish or English becomes a **normalised catalog → deterministic
constraint filtering → semantic scoring → deterministic basket assembly → validated JSON** with a
grounded justification per product. It runs end to end from a clean clone **with no credentials at
all**, and identically with a real LLM provider configured.

The single design idea behind everything here: **the model judges meaning, code decides facts.**
The LLM never selects the basket, never does price arithmetic, and never emits a number that
reaches a user.

---

## Türkçe özet

Serbest metinle gelen bir kullanıcı talebi (Türkçe veya İngilizce) alınır; katalog normalize edilir;
zorunlu kısıtlar **deterministik kodla** uygulanır; anlamsal uygunluk bir LLM tarafından *puanlanır*
ama **seçim kod tarafından yapılır**; sonuç, her ürün için gerekçesiyle birlikte doğrulanmış JSON
olarak üretilir.

- Kredensiyel gerekmeden çalışır: `make demo-offline` → `outputs/offline/query_{1,2,3}.json`
- Katalog kusurları kaynak dosyada değil, **normalizasyon katmanında** düzeltilir. Snapshot dosyası
  hiçbir zaman değiştirilmez (SHA-256 ile doğrulanır).
- Fiyat aritmetiği, stok, bütçe, tekillik ve şema uyumu tamamen deterministiktir.
- Model asla ürün, fiyat veya puan uyduramaz: her sayı katalog değerleriyle karşılaştırılarak
  doğrulanır, uymayan gerekçe reddedilir.
- Para birimi USD dışında ise **kur uydurulmaz**; `clarification_required` döner.

---

## Run it in three commands

```bash
make install        # dependencies (editable install)
make test           # 266 tests, no network
make demo-offline   # the three official queries, zero credentials
```

Everything else is optional: `make verify` (schema-validates outputs + prints the audit),
`make api` (HTTP service), `make mcp` (MCP server), `make demo-llm` (needs `ANTHROPIC_API_KEY`),
`make test-integration` (opt-in live-endpoint tests, needs network).

The optional live source is one flag, and it degrades safely:

```bash
python -m alfiq.cli recommend --query "spa için ürün" --source live
# [live] live source unavailable, using snapshot: endpoint returned 403
# ...run completes normally on the snapshot
```

Real output of `make demo-offline`:

```
query 1: exact_match  1 product(s)  provider=offline_heuristic  -> outputs/offline/query_1.json
query 2: exact_match  2 product(s)  provider=offline_heuristic  -> outputs/offline/query_2.json
query 3: exact_match  3 product(s)  provider=offline_heuristic  -> outputs/offline/query_3.json

data quality report -> outputs/data_quality_report.json
normalized catalog  -> outputs/catalog_normalized.csv
```

---

## Architecture

```
                    data/alfiq_catalog_snapshot.json   (frozen, verbatim, SHA-256 verified)
                                   │
              ┌────────────────────▼─────────────────────┐
              │ ingest      SnapshotLoader                │  envelope + product_count cross-check
              ├──────────────────────────────────────────┤
              │ normalize   Product (Pydantic v2)         │  price/rating parsers, stock + category
              │             raw value AND cleaned value   │  canonicalisation, defect[] per record
              └────────────────────┬─────────────────────┘
                                   │                     └──► outputs/catalog_normalized.csv
                                   │                     └──► outputs/data_quality_report.json
   free text ──► intent (deterministic first) ──┐
                 + lexicon_tr_en.yaml           │
                                   ┌────────────▼─────────────┐
                                   │ retrieve                  │  HARD per-product filter, then
                                   │  filter + lexical score   │  lexical relevance → ~12 shortlist
                                   └────────────┬─────────────┘
                                   ┌────────────▼─────────────┐
                                   │ semantic scoring          │  ONE structured call over the
                                   │  LLM │ offline │ fake     │  COMPLETE shortlist; categorical
                                   └────────────┬─────────────┘  match_level, never a decimal
                                   ┌────────────▼─────────────┐
                                   │ assemble                  │  combination search over the whole
                                   │  exhaustive C(n,k)        │  scored shortlist; documented
                                   └────────────┬─────────────┘  tie-break chain
                                   ┌────────────▼─────────────┐
                                   │ validate                  │  ids, stock, caps, recomputed
                                   │  + ONE bounded repair     │  totals, uniqueness, floor,
                                   └────────────┬─────────────┘  numeric grounding of reasons
                                   ┌────────────▼─────────────┐
                                   │ export  JSON + CSV        │
                                   └───────────────────────────┘
   surfaces: CLI · FastAPI (/health, /recommend, /products) · MCP server (5 tools)
```

**Stack:** Python 3.11+, Pydantic v2 as the contract between stages, PyYAML for the auditable
lexicon, httpx for the provider, FastAPI (Phase 3), the official MCP Python SDK (Phase 2).
No vector database, no embedding model, no ML dependency.

---

## The three official queries

Run **unmodified, in Turkish**. Raw outputs are committed under `outputs/offline/`.

### 1. `"100 dolar altında, iyi puanlı, hediyelik bir ürün öner"`

`exact_match` · 1 product · **ALF-0039** Infinity Twist Copper Open Cuff Bracelet · `$49.00`

Exercises four things at once. *"100 dolar altında"* describes the **product**, so it is a
**per-item cap**, not a total: `per_item_check.all_items_within_cap = true` while
`basket_total_check.applicable = false`. *"bir ürün"* is an explicit count of **one**, so exactly one
product is returned and the runners-up go to `fallback_alternatives` rather than padding the result.
*"iyi puanlı"* means the twelve unrated products are excluded from `recommendations` while rated
candidates exist (§11) — they stay available as labelled alternatives. And because every rating in
this catalog sits between 4.9 and 5.0, the rating signal barely separates anything; the winner is
decided by the documented tie-break chain, not by a meaningless rating sort.

### 2. `"Bir spa işletmesi için 300 dolar bütçeyle 2 ürün öner"`

`exact_match` · 2 products · **ALF-0013** ($128.00) + **ALF-0014** ($148.00) · total **$276.00**

*"bütçeyle"* describes the **buyer's budget**, so $300 is a **total for the whole basket** — recorded
explicitly in `resolved_assumptions`, never silently reinterpreted as per-item. This is the case that
justifies combination search: the two individually highest-scoring spa products (ALF-0013 at 0.9089
and ALF-0006 at 0.9089) come to **$376 together** and break the budget. Taking the top two would have
produced an over-budget basket; the optimiser evaluated 66 combinations and found the best *valid*
pair instead. `fallback_alternatives` names exactly why each near-miss lost, distinguishing
*"its own price alone exceeds the stated total budget"* from *"cannot be substituted into the
selected set without exceeding the total"*.

### 3. `"Türk kahvesi seven birine hediye arıyorum, stokta olsun"`

`exact_match` · 3 products · ALF-0027, ALF-0025, ALF-0026

The hard-versus-soft trap. **Only `stokta` is a hard constraint.** *"Türk kahvesi seven birine"*
describes the **recipient**, not a mandatory category — the parser detects the Turkish recipient
clause (`… seven birine`) and keeps the coffee concept **soft**, so it ranks results without
excluding anything. Treating it as a hard category filter would have produced a false
`partial_match`. No budget was stated, so `budget_check.applicable = false` with
`not_applicable_reason: "no_budget_stated"` and both sub-checks null — totals are still reported for
transparency. Two evidence states show up side by side here and are deliberately not merged:
ALF-0025 has a rating with **unknown** review support, ALF-0026 has **zero** reviews and no rating.

---

## Compliance table

Status labels: `Implemented — automatically tested` · `Implemented — manually verified` ·
`Implemented — not externally verified` · `Planned — not implemented`

| # | Requirement | Status | Evidence |
|---|---|---|---|
| **Zorunlu 1** | Catalog ingestion | Implemented — automatically tested | `src/alfiq/ingest.py` · `tests/test_snapshot_facts.py` |
| **Zorunlu 2** | Normalisation into an agent-ready structure (field mapping + validation) | Implemented — automatically tested | `src/alfiq/normalize.py` · `tests/test_normalize.py` (37 tests) · `outputs/catalog_normalized.csv` |
| **Zorunlu 3** | Free-text user request | Implemented — automatically tested | `src/alfiq/intent.py` · `tests/test_official_queries.py` |
| **Zorunlu 4** | LLM-based flow selecting products | Implemented — **not externally verified** | `src/alfiq/llm/anthropic_provider.py`, `llm/strategies.py`; exercised end to end via `FakeLLMProvider` in `tests/test_scoring_completeness.py` (27 tests). **No real API call was made — see "Honesty note".** |
| **Zorunlu 5** | Structured JSON output with per-product justification | Implemented — automatically tested | `outputs/offline/query_{1,2,3}.json` · `src/alfiq/models.py` · `make verify` |
| **Zorunlu 6** | README with structure and run steps | Implemented — manually verified | this file |
| **Bonus** | Spreadsheet output (CSV explicitly accepted) | Implemented — automatically tested | `outputs/catalog_normalized.csv` · `src/alfiq/export.py` · import steps below |
| Extra | Layer-level invariant tests (from an independent mutation audit) | Implemented — automatically tested | `tests/test_invariant_layers.py` |
| **Bonus** | Error handling, retry, logging | Implemented — automatically tested | `src/alfiq/logging_utils.py`, backoff+jitter in `anthropic_provider.py` · `logs/demo_offline.jsonl` (real run) |
| **Bonus** | Repeatable / re-runnable flow | Implemented — automatically tested | `test_identical_inputs_produce_identical_business_results`, `test_shuffled_input_order_produces_an_identical_result` |
| **Bonus** | Live source ingestion | Implemented — automatically tested | `src/alfiq/live.py`; `tests/test_live_source.py` (21 offline tests + 2 opt-in `@pytest.mark.integration`). Verified against the live storefront: 250 products fetched. Only the two permitted `products.json` endpoints; a live failure degrades to the snapshot and is reported. |
| **Bonus** | Model Context Protocol | Implemented — automatically tested | `src/alfiq/mcp_server/server.py` · `tests/test_mcp_server.py` (13 tests, in-process SDK client session) |
| Extra | HTTP service layer | Implemented — automatically tested | `src/alfiq/api/app.py` · `tests/test_api.py` (9 tests) |
| Extra | Data-quality / anomaly report | Implemented — automatically tested | `src/alfiq/quality.py` · `outputs/data_quality_report.json` |
| Extra | Prompt-injection resistance | Implemented — automatically tested | `tests/test_grounding_and_security.py` |
| Deliverable | 2–3 min screen recording | **Planned — not implemented** | No graphical environment available. Shot-by-shot script with timings: `docs/recording_script.md` |
| Deliverable | Google Sheets API export | **Planned — not implemented** | CSV is the accepted deliverable per the case study; API integration deliberately skipped |

---

## Job-posting traceability

| Responsibility in the posting | Status | Where |
|---|---|---|
| Agentic Commerce infrastructure | Directly implemented and evidenced | full pipeline + MCP server |
| APIs / data structures agents can consume | Directly implemented and evidenced | `Product` model, `/products`, `search_products` MCP tool, CSV |
| LLM-based agent workflows | Directly implemented and evidenced | `llm/strategies.py`, one structured call, bounded repair |
| Mapping/validation into WMS/ERP-suitable formats | Directly implemented and evidenced | `outputs/catalog_normalized.csv` — flat, one row per SKU, raw + cleaned side by side, defect list |
| Prompt design | Directly implemented and evidenced | `prompts/*.md`, versioned files with documented input/output/cost/failure behaviour |
| AI-assisted data cleaning, anomaly detection, automated checks | Directly implemented and evidenced | `normalize.py`, `quality.py`, `validate.py` |
| RPA-style automation of repetitive checking and reporting | Indirectly demonstrated by a project component | `make verify` re-validates every artifact; the quality report regenerates on every demo run |
| Error handling, retry, logging | Directly implemented and evidenced | separate transport-retry and repair counters, JSON logs with `run_id` |
| Documentation | Directly implemented and evidenced | this README, `docs/requirements_audit.md`, inline module docstrings |
| Automation tooling (n8n / Make / Zapier) | Recommended future extension | The HTTP API is the integration point; an n8n node calling `POST /recommend` needs no new code |
| Model Context Protocol | Directly implemented and evidenced | `src/alfiq/mcp_server/` |
| Basic SQL / data analysis | Deliberately out of scope | 40 rows in a JSON file; adding a database would be ceremony, not engineering |
| Live WMS/ERP integration | Deliberately out of scope | No system to integrate against; the CSV is the contract that would feed one |
| Competitor comparison | Deliberately out of scope | Not part of the case study |

---

## Design decisions and trade-offs

**Why deterministic code holds final authority and selects the basket.** A language model is good at
"is a copper sauna bucket suitable for a spa business?" and unreliable at "is $245.70 + $148.00 under
$300?". Splitting on that line means the failure modes that actually hurt a shopper — a hallucinated
product, an invented price, an over-budget basket, an out-of-stock recommendation — become
*structurally impossible* rather than *discouraged by a prompt*. Every one of them is asserted in
`validate.py` against the catalog after the fact.

**Why the model scores the whole shortlist instead of picking.** If the model returns only its own
top few, the optimiser cannot recover a better valid combination from candidates the model omitted.
Official query 2 is exactly this case: the two top-scored spa products exceed $300 together, and the
valid pair is found only because every candidate was scored and the optimiser could see all of them.
A candidate the model *fails* to score is never dropped — it falls back to its deterministic lexical
score with `llm_level: "unscored"`, because silently losing a candidate is the precise failure this
design exists to prevent.

**Why categorical match levels instead of model decimals.** Model-generated decimals are
uncalibrated and drift between runs; feeding them into an optimiser manufactures false precision.
The model returns one of four categories and the numeric weight lives in code, under version control,
published here and in every output under `meta.match_level_weights`:

| `match_level` | weight |
|---|---|
| `strong_match` | 1.0 |
| `possible_match` | 0.7 |
| `weak_match` | 0.4 |
| `irrelevant` | 0.0 |
| `unscored` | — (falls back to lexical alone) |

```
combined = 0.60 × lexical + 0.40 × weight(match_level)
lexical  = resolution_ratio × (0.50 + 0.50 × weighted_channels)
```

`lexical`, `llm_level` and `combined` are exposed **separately** in every recommendation, so nothing
hides inside one number. Channel weights: category 0.45, product_type 0.30, token_overlap 0.15,
occasion 0.10; channels the request does not exercise are dropped and the rest renormalised.

**Why the two budget checks are separate.** Three products at $70, $80 and $90 all satisfy a $100
per-item cap; comparing their $240 total against $100 is a false violation. A single ambiguous
`within_budget` flag is how that mistake gets made, so there is no such field. `per_item_check` and
`basket_total_check` are independent, either or both can apply, and totals are always reported
regardless. Asserted in both directions in `tests/test_budget_separation.py`.

**The per-item vs total disambiguation rule.** Phrasing that describes the *product* — *"100 dolar
altında ürün"*, *"items under $100"* — is a **per-item cap**. Phrasing that describes the *buyer's
budget* — *"300 dolar bütçeyle"*, *"with a budget of $300"* — is a **total**. A total phrasing with an
explicit multi-item count stays a total. The chosen reading and the alternative are both recorded in
`resolved_assumptions`, so a reviewer can see the decision rather than guess at it.

**Why no vector DB or multilingual model for 40 rows.** An embedding index would add hundreds of
megabytes and a second failure mode to a problem that a ~50-concept map plus prefix/fuzzy matching
solves exactly, and it would make "runs reliably from a clean clone" false. At 40 rows, exhaustive
combination search is also free — 66 combinations for the two-product query.

**Why a lexicon instead of translation.** The official queries are Turkish, the catalog is English.
A translation API would break offline mode; an embedding model would break clean-clone installation.
`data/lexicon_tr_en.yaml` is a small, auditable, concept-to-concept map — never concept-to-product.
This is **deterministic multilingual normalisation, not translation and not an LLM.**

Turkish is agglutinative, so matching is by Turkish-aware casefolding plus longest-prefix/fuzzy
comparison, not equality: `stok` matches `stokta`, `kahve` matches `kahvesi`, `hediye` matches
`hediyelik`. The dotted/dotless `İ i I ı` pair is handled explicitly because Python gets it wrong —
`"IYI".casefold()` returns `"iyi"` when Turkish requires `"ıyı"`, and `"İ".lower()` returns `i` plus a
combining dot. Catalog *enum* values use a separate locale-neutral fold, because English `"IN STOCK"`
would otherwise become `"ın stock"` and stop matching. Both are tested.

**How non-memorisation is demonstrated — structurally, not chronologically.** I have seen the three
official queries, so any claim about *when* the lexicon was written would be unverifiable and is not
made. Instead: `tests/test_lexicon.py` asserts mechanically that the file contains no product ID
pattern, no complete official-query string, and no mapping whose target is a specific product; a
generalisation suite of Turkish paraphrases that differ in wording, morphology, recipient, occasion
and product type all produce valid responses; and a coverage test requires **every** lexicon entry to
be either attested in the catalog vocabulary or exercised by a non-official test case. An entry that
only ever fires on an official query does not earn its place.

**The budget policy and price display rule.** Thirteen products are variants with a price range.
Default `optimistic_disclosed` qualifies on `price_min` and **always discloses** in `data_caveats`
that the product fits only at its lowest-priced variant — standard "from $X" storefront behaviour for
a *discovery* agent. `conservative` qualifies on `price_max` instead. One deterministic formatter
produces every price string in the system and renders a range honestly (`"$88.00 – $118.00"`, never
`"$88.00"`). The flat `price_min`/`price_max` fields exist only in the internal model and the CSV,
never duplicated at the public JSON level, so the two representations cannot drift apart.

**The currency policy.** The catalog is USD. A budget in another currency cannot be evaluated without
a real rate, and assuming one fabricates a fact. `"250 TL altında bir ürün öner"` therefore returns
`clarification_required` with `budget_currency_raw` preserved as `TRY` and **no rate anywhere in the
response** — not `no_match`, which would assert the catalog holds nothing suitable, a different and
probably false claim. A rate may be supplied by configuration, in which case it is recorded with its
source and effective date in `meta.fx`. There is no live exchange-rate integration in any phase.

**The relevance floor.** Without one the system can never honestly say "no" — it would always return
the three least-bad copper products for `"bana bir laptop öner"`. One global constant (`0.35`) is
applied to `combined`, never per-query and never branched on query text, and its value is recorded in
every output as `relevance_threshold`. The mechanism that makes it bite is `resolution_ratio`: a
content word the concept map *and* the catalog vocabulary both fail to satisfy drags relevance toward
zero, so "laptop" scores 0.125 and nothing clears the floor.

**The rating-evidence policy, and its degeneracy on this data.** Confidence is Bayesian shrinkage
toward the catalog mean, `(v·R + m·C)/(v+m)` with `m = 10` — deliberately simple and testable rather
than elaborate. Zero reviews and unknown reviews are different evidence states: a rating with unknown
support shrinks fully back to the mean, while a missing rating yields `null` confidence and is never
described as well-rated. **On this snapshot it barely differentiates anything**: every non-null rating
falls between 4.9 and 5.0 with review counts from 1 to 50. Sorting by rating alone separates almost
nothing, so relevance and constraint satisfaction dominate ranking and rating confidence serves only
as a documented tie-break. Saying that plainly is more useful than pretending a rating sort is
meaningful.

**Why MCP.** A storefront that wants to be discoverable by third-party AI assistants otherwise needs
a bespoke integration per assistant. MCP inverts that: the shop publishes one server, any MCP-capable
agent negotiates capabilities and discovers tools at runtime, and the shop keeps deterministic
authority over what is true about its own inventory. That is why `validate_recommendations` is
exposed alongside the read tools — an external agent can propose a basket and get an authoritative
verdict on stock, caps, totals and uniqueness instead of guessing.

---

**Live source: optional, and structurally unable to damage a run.** The case study permits exactly
two structured endpoints and forbids HTML scraping; only those two are reachable, and
`test_only_the_two_permitted_endpoints_are_accepted` asserts every other URL is rejected. Three
properties make it safe to ship. Grading never leaves the snapshot — live data is opt-in via
`--source live`. A live failure cannot break a run: every failure mode (connection error, malformed
payload, empty payload, junk records) degrades to the full 40-product snapshot with the reason
printed, and `test_a_live_failure_still_answers_the_official_query_correctly` proves the answer
quality is unaffected. And nothing is invented to fill a gap: `products.json` carries no rating and
no review count, so live products keep `rating: null` with `review_count_state: "unknown"` — which is
deliberately **not** merged with the snapshot's "zero reviews" state, so a live product can never be
described as well-rated. Live records are mapped into the snapshot's own record shape and passed
through the *same* `normalize_catalog`, so there is no parallel normalisation path to drift.
Provenance stays truthful in both directions: a live run reports
`catalog_source: "live"` and omits the snapshot checksum, because a checksum of the frozen file says
nothing about live rows; a degraded run reports `catalog_source: "snapshot"` and states why in
`meta.live_status`. This was found by inspecting a real `--source live` run that reported snapshot
provenance alongside 250 live products, and is now pinned by
`test_a_live_run_never_claims_snapshot_provenance`.

## Determinism

Deterministic and required: normalisation, parsing, filtering, lexical scoring, the `match_level`
weight mapping, combined relevance, basket assembly, budget arithmetic, price formatting, reason
composition, validation, all offline results, and all fake-provider test results. **The same set of
assessments always yields the same basket.**

Permitted to vary: `timestamp`, `run_id`, `latency_ms`, provider request identifiers, and the model's
`match_level` and `basis` wording between runs. Temperature is 0. **Bit-for-bit identical real-LLM
output is not promised**, and automated tests use the fake provider or the offline strategy.

Every ranking and selection step uses one explicit tie-break chain, otherwise "deterministic" is
unverifiable across dict and set iteration order:

> highest total combined relevance → highest aggregate rating confidence → lowest basket total →
> lexicographic product IDs

`test_shuffled_input_order_produces_an_identical_result` shuffles the catalog and asserts an
identical result, and `test_combination_selection_is_stable_under_a_genuine_tie` constructs four
identical products so that any pair is equally good and asserts the choice is fixed. One honest
footnote from an independent mutation audit: the final `product ids` element of the *basket* key is
redundant in practice, because the candidate pool is already sorted with `product.id` as its last
key and therefore carries a total order. It is retained as protection against a future change to the
pool ordering, not because it currently decides anything. `export.strip_volatile()` compares two runs while excluding the published volatile
field list in `config.VOLATILE_OUTPUT_FIELDS`.

---

## Data quality

`outputs/data_quality_report.json`, regenerated on every demo run. Every figure below was produced by
the code, not transcribed:

| Defect | Count |
|---|---|
| `price_parsed_from_string` | 3 |
| `price_range` (variant products) | 13 |
| `price_max_key_absent` | 1 |
| `rating_missing` | 12 |
| `rating_parsed_from_string` | 1 |
| `review_count_unknown` | 1 |
| `category_missing` / `category_inferred` | 1 / 1 |
| `category_alias_mapped` / `category_whitespace_case` | 1 / 1 |
| `name_whitespace` | 1 |
| `stock_spelling_normalized` | 2 |

Stock: four raw spellings (`in_stock` 37, `IN STOCK` 1, `out_of_stock` 1, `Out Of Stock` 1) collapse
to **38 `IN_STOCK` / 2 `OUT_OF_STOCK`**. Price outliers are computed per category with a modified
z-score on the median absolute deviation, and **only where the category has at least 5 records** —
smaller categories are reported as `insufficient_sample`, never as clean. No statistical significance
is claimed from 40 rows, and no statistics or ML library was added to compute any of it.

**The snapshot is never modified.** It is copied verbatim to `data/alfiq_catalog_snapshot.json`,
SHA-256 `4d4d7e2a5aca0d066a7a3815590246da5ff40a0ad09423bb1d6d7cd369092651`, and the loader verifies
that checksum at startup. Fixing defects in the source data instead of in the normalisation layer
would defeat the entire point of the exercise.

---

## Security

Catalog text and user queries are treated as **untrusted data**: candidates reach the model inside a
strict delimited JSON block explicitly framed as data, input lengths are bounded, and all structured
output is validated. Prices, ratings and review counts are **withheld from the model entirely** — it
has no legitimate use for them, and withholding makes a fabricated price structurally harder rather
than merely forbidden. Deterministic ID validation and numeric reason grounding block the worst
outcomes: an injected instruction can neither conjure a product nor plant a false price.
`tests/test_grounding_and_security.py` includes a synthetic product whose name carries an
instruction-like payload and asserts the system treats it as ordinary text. Secrets never appear in
logs (`logging_utils` redacts them) or in committed files; `.gitignore` and `.env.example` ship.

---

## Honesty note on the LLM track

The case study mandates an LLM-based flow. **No real provider call was made while building this**, so
no `outputs/llm/` directory exists — creating one from offline results would be a false provenance
claim, and `make verify` fails if `outputs/llm/` ever contains a file whose `meta.provider` does not
begin with `llm:`. The offline set is a **reproducibility aid, not a substitute**: this submission
still requires one real-provider run to fully satisfy requirement 4.

That run is one command once a key is present:

```bash
cp .env.example .env && echo "ANTHROPIC_API_KEY=sk-..." >> .env
make demo-llm       # writes outputs/llm/query_{1,2,3}.json
```

If the provider fails mid-flight the result is written to `runs/<run_id>/` and the failure is
reported, because a directory name is a claim about provenance and must never be false.

The real provider is fully implemented: timeouts, exponential backoff with jitter, a hard cap on
transport retries kept in a **separate counter** from semantic repair attempts, and graceful
degradation to the offline strategy recorded as `fallback_triggered: true`. Every one of those paths
is tested with `FakeLLMProvider`. The model id comes from `ALFIQ_LLM_MODEL` so a retired model can be
swapped without a code change, and no claim is made here about any provider's free tier.

---

## Getting the CSV into Google Sheets

The case study states explicitly that a CSV output is accepted in place of the Sheets export, so CSV
is the deliverable and the API integration was deliberately skipped.

1. `make demo-offline` → `outputs/catalog_normalized.csv`
2. Google Sheets → **File → Import → Upload** → select the file
3. Import location **Replace spreadsheet**, separator type **Comma**, and **uncheck** "Convert text
   to numbers, dates and formulas" — otherwise Sheets mangles `price_raw` values like `189,00 USD`
   and re-introduces exactly the defect this project normalises away.

No spreadsheet was created and no shareable link is claimed.

---

## MCP client configuration

```json
{
  "mcpServers": {
    "alfiq-catalog": {
      "command": "python",
      "args": ["-m", "alfiq.mcp_server.server"],
      "cwd": "/absolute/path/to/alfiq-agentic-commerce"
    }
  }
}
```

Tools: `search_products`, `get_product`, `list_categories`, `get_data_quality_report`,
`validate_recommendations`. They are tested **in-process through a real SDK client session**
(`tests/test_mcp_server.py`), which is what earns the `automatically tested` label — this config
snippet is not itself evidence that anything ran, and no desktop-client screenshot is claimed.

---

## Known limitations

- **No real LLM run.** The single most important gap; see the honesty note above.
- **The lexical signal is degenerate for occasion-only requests.** Query 1 names no product type, so
  every eligible candidate ties at 0.5 lexical and the tie-break chain decides. That is honest but it
  means the shortlist for such queries is ordered by rating confidence, not by "giftiness". A richer
  occasion vocabulary would need catalog evidence to justify it, and inventing one to make a demo
  look smarter is exactly the failure this project is arguing against.
- **`category_inferred` is nearest-vocabulary, not semantic.** It resolves ALF-0016 to Copper
  Drinkware correctly, but it is a small heuristic over one null value, not a classifier.
- **Price outlier detection is uninformative at this scale** and says so in its own output.
- **Turkish morphology is handled by prefix matching, not a stemmer.** Sufficient at this vocabulary
  size; it would mis-handle heavy suffix stacking.
- **The recipient-clause rule is pattern-based.** It handles `için` / `seven birine` correctly; an
  unusual construction could still be read as a direct object.

## What I would build next

1. **The real-provider run and a golden-output comparison** across three runs, using the volatile
   field list already implemented, to measure how much `match_level` actually drifts at temperature 0.
2. **Per-store live sync on a schedule**, now that the live loader exists — it currently runs on
   demand via `--source live`; a scheduled diff against the snapshot would surface catalog drift.
3. **An n8n workflow calling `POST /recommend`**, which needs no new application code.
4. **Per-variant modelling.** `price_min`/`price_max` is a range today; the honest structure is a
   variant list with its own stock per variant, which is also what a WMS actually needs.
5. **A/B the relevance floor against real queries.** 0.35 is defensible and documented, but only real
   traffic can tell whether it says "no" too often or too rarely.

---

## Repository layout

```
alfiq-agentic-commerce/
├── data/         snapshot (verbatim, checksummed) + lexicon_tr_en.yaml
├── prompts/       versioned prompt files, not f-strings
├── src/alfiq/     ingest normalize intent retrieve scoring assemble reason
│                  validate quality pipeline export cli + llm/ api/ mcp_server/
├── tests/         266 tests: official, generalisation, adversarial, unit, MCP, API
├── outputs/       offline/query_{1,2,3}.json, data_quality_report.json,
│                  catalog_normalized.csv
├── logs/          a real structured log from an actual run
└── docs/          requirements_audit.md, recording_script.md, cover_note_tr.md
```
