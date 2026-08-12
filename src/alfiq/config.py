"""Central configuration and every tunable constant in the system.

Everything that influences a ranking or a verdict lives here so it can be read,
tested and published in the README instead of being scattered through the code.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

# --------------------------------------------------------------------- paths
PACKAGE_ROOT: Final[Path] = Path(__file__).resolve().parent
PROJECT_ROOT: Final[Path] = PACKAGE_ROOT.parent.parent
DATA_DIR: Final[Path] = PROJECT_ROOT / "data"
PROMPTS_DIR: Final[Path] = PROJECT_ROOT / "prompts"
OUTPUTS_DIR: Final[Path] = PROJECT_ROOT / "outputs"
RUNS_DIR: Final[Path] = PROJECT_ROOT / "runs"
LOGS_DIR: Final[Path] = PROJECT_ROOT / "logs"

SNAPSHOT_PATH: Final[Path] = DATA_DIR / "alfiq_catalog_snapshot.json"
LEXICON_PATH: Final[Path] = DATA_DIR / "lexicon_tr_en.yaml"

# SHA-256 of the frozen evaluation snapshot as delivered with the case study.
# The loader verifies this and logs a warning (never a silent pass) on mismatch.
EXPECTED_SNAPSHOT_SHA256: Final[str] = (
    "4d4d7e2a5aca0d066a7a3815590246da5ff40a0ad09423bb1d6d7cd369092651"
)

# ------------------------------------------------------------------ retrieval
#: Target size of the shortlist handed to the semantic scorer. Small enough to
#: fit one cheap structured call, large enough that the deterministic optimiser
#: still has real combinations to choose between.
SHORTLIST_SIZE: Final[int] = 12

#: Minimum token length for a lexicon surface form to be accepted as a prefix of
#: a query token ("hediye" -> "hediyelik" is allowed, "bi" -> "bir" is not).
MIN_PREFIX_LEN: Final[int] = 4

#: difflib ratio above which two folded tokens count as the same surface form.
FUZZY_THRESHOLD: Final[float] = 0.86

# ------------------------------------------------------------------- scoring
#: Weights of the four deterministic lexical channels. Channels that the query
#: does not exercise are dropped and the remainder renormalised (see retrieve).
LEXICAL_CHANNEL_WEIGHTS: Final[dict[str, float]] = {
    "category": 0.45,
    "product_type": 0.30,
    "token_overlap": 0.15,
    "occasion": 0.10,
}

#: Baseline relevance when the request names no product type and no category at
#: all ("a giftable product under $100"). Every catalog item is then a legitimate
#: candidate and the documented tie-break chain, not a fake ranking, decides.
GENERIC_REQUEST_BASE: Final[float] = 0.50
GENERIC_REQUEST_OCCASION_WEIGHT: Final[float] = 0.30
GENERIC_REQUEST_OVERLAP_WEIGHT: Final[float] = 0.20

#: match_level -> weight. Published in the README. The model emits a category,
#: never a decimal; the calibration lives here, in code, under version control.
MATCH_LEVEL_WEIGHTS: Final[dict[str, float]] = {
    "strong_match": 1.0,
    "possible_match": 0.7,
    "weak_match": 0.4,
    "irrelevant": 0.0,
}

#: combined = LEXICAL_WEIGHT * lexical + LLM_WEIGHT * weight(match_level).
#: A candidate the model failed to score keeps its deterministic lexical score
#: (combined = lexical) rather than being dropped.
COMBINED_LEXICAL_WEIGHT: Final[float] = 0.60
COMBINED_LLM_WEIGHT: Final[float] = 0.40

#: Thresholds the offline strategy uses to derive match_level from the lexical
#: score, so both paths feed the same optimiser and the same tests.
#: The second threshold is deliberately equal to GENERIC_REQUEST_BASE: a product
#: that satisfies every hard constraint and carries no negative signal is a
#: "possible match" by definition. Anything below the neutral baseline only gets
#: there by failing to resolve part of the request, which is genuinely weaker.
OFFLINE_LEVEL_THRESHOLDS: Final[list[tuple[float, str]]] = [
    (0.75, "strong_match"),
    (0.50, "possible_match"),
    (0.35, "weak_match"),
    (0.00, "irrelevant"),
]

#: Multiplicative penalty per content word the request names that the catalog
#: cannot express at all -- neither a known concept nor any word in the catalog's
#: own vocabulary ("laptop", "klavye"). gate = PENALTY ** k. At 0.25 a single
#: unsatisfiable word caps the lexical score below every offline match level, so
#: the deterministic path returns no_match. It is a steep penalty rather than a
#: hard zero so the semantic stage keeps its authority to judge fit.
UNSATISFIABLE_TERM_PENALTY: Final[float] = 0.25

#: One global relevance floor applied to `combined`. Never per-query, never
#: branched on query text. Without it the system could never honestly say "no".
RELEVANCE_FLOOR: Final[float] = 0.35

# -------------------------------------------------------------------- ratings
#: Bayesian shrinkage prior weight: (v*R + m*C) / (v + m).
RATING_SHRINKAGE_M: Final[float] = 10.0

# -------------------------------------------------------------------- results
#: Maximum recommendations when the user states no count. A ceiling, not a target.
DEFAULT_MAX_RESULTS: Final[int] = 3

#: Maximum entries kept in fallback_alternatives.
MAX_FALLBACK_ALTERNATIVES: Final[int] = 5

#: Above this many combinations the optimiser switches to a documented greedy
#: fallback and records `assembly_strategy: "greedy"`.
MAX_COMBINATIONS_EXHAUSTIVE: Final[int] = 10_000

# ------------------------------------------------------------- data quality
#: A category needs at least this many records before a price outlier claim is
#: made about it. Below the threshold it is reported as `insufficient_sample`.
OUTLIER_MIN_CATEGORY_SIZE: Final[int] = 5

#: Modified z-score (median absolute deviation) cut-off for price outliers.
OUTLIER_MODIFIED_Z: Final[float] = 3.5

# ------------------------------------------------------------------ provider
DEFAULT_LLM_MODEL: Final[str] = os.environ.get(
    "ALFIQ_LLM_MODEL", "claude-sonnet-4-5-20250929"
)
LLM_TIMEOUT_SECONDS: Final[float] = float(os.environ.get("ALFIQ_LLM_TIMEOUT", "30"))
#: Cap on TRANSPORT retries (network / rate limit). Separate counter, separate
#: cap from repair attempts -- the two must never be conflated.
MAX_TRANSPORT_RETRIES: Final[int] = int(os.environ.get("ALFIQ_MAX_RETRIES", "3"))
#: Cap on bounded semantic REPAIR attempts.
MAX_REPAIR_ATTEMPTS: Final[int] = 1
RETRY_BASE_DELAY: Final[float] = 0.5
RETRY_MAX_DELAY: Final[float] = 8.0

# ------------------------------------------------------------------ security
MAX_QUERY_CHARS: Final[int] = 500
MAX_PRODUCT_TEXT_CHARS: Final[int] = 300

# ------------------------------------------------------------------ currency
CATALOG_CURRENCY: Final[str] = "USD"

#: Fields excluded from run-to-run comparison by tools/compare helper.
VOLATILE_OUTPUT_FIELDS: Final[tuple[str, ...]] = (
    "run_id",
    "timestamp",
    "meta.latency_ms",
    "meta.model",
    "meta.provider",
    "meta.request_id",
    "recommendations[].reason",
    "recommendations[].relevance.llm_level",
    "recommendations[].evidence",
)

DEFAULT_BUDGET_POLICY: Final[str] = "optimistic_disclosed"

OFFICIAL_QUERIES: Final[tuple[str, ...]] = (
    "100 dolar altında, iyi puanlı, hediyelik bir ürün öner",
    "Bir spa işletmesi için 300 dolar bütçeyle 2 ürün öner",
    "Türk kahvesi seven birine hediye arıyorum, stokta olsun",
)
