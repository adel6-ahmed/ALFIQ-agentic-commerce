"""Command line interface.

    alfiq recommend --query "..."      one request, printed or written to a file
    alfiq demo --provider offline      the three official queries, no credentials
    alfiq demo --provider llm          the three official queries, real provider
    alfiq quality                      the data-quality report
    alfiq verify                       schema-validate outputs + evidence audit

"Runs with one command" means one command *after installation*, and never a
command that silently needs credentials: `demo --provider offline` is the path
any reviewer can run from a clean clone.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import (
    DEFAULT_BUDGET_POLICY,
    LOGS_DIR,
    OFFICIAL_QUERIES,
    OUTPUTS_DIR,
    RUNS_DIR,
)
from .export import write_catalog_csv, write_json, write_response
from .llm.anthropic_provider import RealLLMProvider
from .llm.base import LLMUnavailable
from .llm.strategies import LLMScoringStrategy, OfflineRecommendationStrategy
from .logging_utils import RunLogger, new_run_id
from .models import RecommendationResponse
from .pipeline import Catalog, Pipeline
from .quality import build_report


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()


def _build_strategy(name: str):
    if name == "llm":
        provider = RealLLMProvider()
        if not provider.available:
            raise SystemExit(
                "ANTHROPIC_API_KEY is not set.\n"
                "  * for the credential-free path run:  make demo-offline\n"
                "  * to use a real provider: copy .env.example to .env and set the key"
            )
        return LLMScoringStrategy(provider)
    return OfflineRecommendationStrategy()


def _fx_from_env() -> tuple[float, str, str] | None:
    rate, source, as_of = (
        os.environ.get("ALFIQ_FX_RATE"),
        os.environ.get("ALFIQ_FX_SOURCE"),
        os.environ.get("ALFIQ_FX_AS_OF"),
    )
    if rate and source and as_of:
        return float(rate), source, as_of
    return None


def _catalog(source: str = "snapshot") -> Catalog:
    """Snapshot by default. `--source live` is optional enrichment that can
    never break a run: on any failure it degrades to the snapshot and says so."""
    if source == "live":
        catalog = Catalog.load_live()
        if catalog.live_status:
            print(f"[live] {catalog.live_status}", file=sys.stderr)
        return catalog
    return Catalog.load()


def _pipeline(provider: str, policy: str, logger: RunLogger | None = None,
              source: str = "snapshot") -> Pipeline:
    return Pipeline(
        _catalog(source),
        _build_strategy(provider),
        policy=policy,  # type: ignore[arg-type]
        logger=logger,
        fx=_fx_from_env(),
    )


# ------------------------------------------------------------------ commands
def cmd_recommend(args: argparse.Namespace) -> int:
    pipe = _pipeline(args.provider, args.policy, source=getattr(args, "source", "snapshot"))
    response = pipe.run(args.query)
    payload = response.model_dump(mode="json")
    if args.out:
        write_json(payload, args.out)
        print(f"wrote {args.out}")
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    track = "llm" if args.provider == "llm" else "offline"
    out_dir = OUTPUTS_DIR / track
    run_id = new_run_id()
    logger = RunLogger(run_id, to_file=LOGS_DIR / f"demo_{track}.jsonl")
    pipe = _pipeline(args.provider, args.policy, logger)

    catalog = pipe.catalog
    write_json(build_report(catalog.snapshot, catalog.products), OUTPUTS_DIR / "data_quality_report.json")
    write_catalog_csv(catalog.products, OUTPUTS_DIR / "catalog_normalized.csv")

    failures = 0
    for i, query in enumerate(OFFICIAL_QUERIES, start=1):
        response = pipe.run(query)
        target = out_dir / f"query_{i}.json"
        # A directory name is a claim about provenance. A run that fell back
        # mid-flight is NOT an LLM result and must never be written to outputs/llm/.
        if track == "llm" and not response.meta.provider.startswith("llm:"):
            fallback_path = RUNS_DIR / response.run_id / f"query_{i}.json"
            write_response(response, fallback_path)
            print(
                f"query {i}: provider fell back to {response.meta.provider}; "
                f"wrote {fallback_path} instead of {target}",
                file=sys.stderr,
            )
            failures += 1
            continue
        write_response(response, target)
        print(
            f"query {i}: {response.match_status}  "
            f"{response.fulfillment.delivered_item_count} product(s)  "
            f"provider={response.meta.provider}  -> {target}"
        )
    print(f"\ndata quality report -> {OUTPUTS_DIR / 'data_quality_report.json'}")
    print(f"normalized catalog  -> {OUTPUTS_DIR / 'catalog_normalized.csv'}")
    return 1 if failures else 0


def cmd_quality(args: argparse.Namespace) -> int:
    catalog = Catalog.load()
    path = write_json(build_report(catalog.snapshot, catalog.products), OUTPUTS_DIR / "data_quality_report.json")
    print(f"wrote {path}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """Schema-validate every committed output and print the evidence audit."""
    ok = True
    checked = 0
    for path in sorted(OUTPUTS_DIR.rglob("query_*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        try:
            response = RecommendationResponse.model_validate(payload)
        except Exception as exc:
            ok = False
            print(f"FAIL  {path}: schema validation failed: {exc}")
            continue
        checked += 1
        track = path.parent.name
        provider = response.meta.provider
        if track == "llm" and not provider.startswith("llm:"):
            ok = False
            print(f"FAIL  {path}: outputs/llm/ contains a non-LLM result ({provider})")
            continue
        if track == "offline" and provider != "offline_heuristic":
            ok = False
            print(f"FAIL  {path}: outputs/offline/ contains {provider}")
            continue
        print(
            f"OK    {path.relative_to(OUTPUTS_DIR.parent)}  "
            f"status={response.match_status}  items={len(response.recommendations)}  "
            f"provider={provider}"
        )

    for required in (OUTPUTS_DIR / "data_quality_report.json", OUTPUTS_DIR / "catalog_normalized.csv"):
        if required.exists():
            print(f"OK    {required.relative_to(OUTPUTS_DIR.parent)}")
        else:
            ok = False
            print(f"FAIL  missing {required}")

    audit = Path(__file__).resolve().parents[2] / "docs" / "requirements_audit.md"
    if audit.exists():
        print(f"\nrequirement-to-evidence audit: {audit}")
    print(f"\n{checked} query output(s) validated against the schema.")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    parser = argparse.ArgumentParser(prog="alfiq", description=__doc__)
    parser.add_argument(
        "--policy", default=DEFAULT_BUDGET_POLICY,
        choices=["optimistic_disclosed", "conservative"],
        help="budget policy for variant (range-priced) products",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_rec = sub.add_parser("recommend", help="run one free-text request")
    p_rec.add_argument("--query", required=True)
    p_rec.add_argument("--provider", default="offline", choices=["offline", "llm"])
    p_rec.add_argument(
        "--source", default="snapshot", choices=["snapshot", "live"],
        help="catalog source; 'live' is optional enrichment and falls back to the snapshot",
    )
    p_rec.add_argument("--out")
    p_rec.set_defaults(func=cmd_recommend)

    p_demo = sub.add_parser("demo", help="run the three official queries")
    p_demo.add_argument("--provider", default="offline", choices=["offline", "llm"])
    p_demo.set_defaults(func=cmd_demo)

    p_q = sub.add_parser("quality", help="write the data-quality report")
    p_q.set_defaults(func=cmd_quality)

    p_v = sub.add_parser("verify", help="schema-validate outputs and print the audit")
    p_v.set_defaults(func=cmd_verify)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except LLMUnavailable as exc:
        print(f"provider unavailable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
