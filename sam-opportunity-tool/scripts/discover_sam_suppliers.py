#!/usr/bin/env python3
"""Find public supplier candidates and create review-only RFQ drafts."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.sam_client import SAMGovConfigurationError, sam_api_key_from_env
from src.sam_suppliers import (
    PublicWebSupplierSearch,
    build_business_case,
    build_rfq_draft,
    discover_sam_entity_suppliers,
    discover_suppliers,
    extract_requirements,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "data" / "sam_contracts.json")
    parser.add_argument("--output", type=Path, help="defaults to --input; writes atomically")
    parser.add_argument("--max-opportunities", type=int, default=10)
    parser.add_argument("--all", action="store_true", help="research every opportunity in the input file")
    parser.add_argument("--max-candidates", type=int, default=8)
    parser.add_argument("--no-page-fetch", action="store_true", help="use search-result evidence only")
    parser.add_argument(
        "--no-web",
        action="store_true",
        help="skip public search/page fetches and use only official SAM entity matches",
    )
    parser.add_argument("--delay", type=float, default=1.0, help="seconds between public web requests")
    parser.add_argument(
        "--no-sam-entities",
        action="store_true",
        help="skip the official SAM Entity Management supplier directory",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.max_opportunities < 1 or not 1 <= args.max_candidates <= 50 or args.delay < 0:
        print("discover_sam_suppliers: invalid limits", file=sys.stderr)
        return 2
    try:
        load_dotenv(ROOT / ".env")
        load_dotenv(ROOT / ".env.sam")
        load_dotenv(ROOT / ".env.business")
        api_key = None if args.no_sam_entities else sam_api_key_from_env()
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        rows = payload.get("opportunities")
        if not isinstance(rows, list):
            raise ValueError("input file has no opportunities list")
        selected = rows if args.all else rows[: args.max_opportunities]
        searcher = None if args.no_web else PublicWebSupplierSearch(delay_seconds=args.delay)
        for row in selected:
            if not isinstance(row, dict):
                continue
            if searcher is None:
                result = {
                    "requirements": extract_requirements(row),
                    "supplier_search_queries": [],
                    "supplier_candidates": [],
                    "supplier_discovery_status": "no_public_matches",
                    "business_case": build_business_case(row),
                    "rfq_draft": build_rfq_draft(row),
                }
            else:
                result = discover_suppliers(
                    row,
                    searcher,
                    max_candidates=args.max_candidates,
                    fetch_pages=not args.no_page_fetch,
                )
            entity_candidates = [] if args.no_sam_entities else discover_sam_entity_suppliers(
                row,
                api_key,
                max_results=args.max_candidates,
            )
            candidates = entity_candidates + result.get("supplier_candidates", [])
            deduped: list[dict[str, object]] = []
            seen: set[str] = set()
            for candidate in candidates:
                key = str(candidate.get("uei") or candidate.get("url") or candidate.get("name")).casefold()
                if key in seen:
                    continue
                seen.add(key)
                deduped.append(candidate)
            result["supplier_candidates"] = sorted(
                deduped,
                key=lambda candidate: candidate.get("match_score", 0),
                reverse=True,
            )[: args.max_candidates]
            result["supplier_discovery_sources"] = [
                source for source, enabled in (
                    ("SAM.gov Entity Management API", bool(entity_candidates)),
                    ("public web search", bool(result.get("supplier_search_queries"))),
                ) if enabled
            ]
            if result["supplier_candidates"]:
                result["supplier_discovery_status"] = "complete"
            row.update(result)
        output = args.output or args.input
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_suffix(output.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(output)
        print(f"researched {len(selected)} opportunities; wrote {output}")
        return 0
    except (OSError, ValueError, SAMGovConfigurationError) as exc:
        print(f"discover_sam_suppliers: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
