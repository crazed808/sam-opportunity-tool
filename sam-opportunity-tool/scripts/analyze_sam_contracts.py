#!/usr/bin/env python3
"""Retrieve, enrich, score, and persist SAM.gov contract opportunities."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.sam_analyzer import analyze_opportunities
from src.sam_client import SAMGovClient, SAMGovError, SAMOpportunitySearch


def _default_from() -> str:
    return (date.today() - timedelta(days=30)).strftime("%m/%d/%Y")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posted-from", default=_default_from())
    parser.add_argument("--posted-to", default=date.today().strftime("%m/%d/%Y"))
    parser.add_argument("--title")
    parser.add_argument("--naics", dest="ncode")
    parser.add_argument("--classification", dest="ccode")
    parser.add_argument("--ptype", default="k", help="default: k, Combined Synopsis/Solicitation")
    parser.add_argument("--state")
    parser.add_argument("--zip", dest="zip_code")
    parser.add_argument(
        "--set-aside",
        dest="type_of_set_aside",
        default="SBA",
        help="default: SBA, Total Small Business Set-Aside",
    )
    parser.add_argument("--organization", dest="organization_name")
    parser.add_argument("--solicitation", dest="solnum")
    parser.add_argument("--notice-id", dest="noticeid")
    parser.add_argument("--response-from", dest="rdlfrom")
    parser.add_argument("--response-to", dest="rdlto")
    parser.add_argument(
        "--max-records",
        type=int,
        default=100,
        help="opportunities to enrich (default: 100; use --all-matches for all)",
    )
    parser.add_argument("--all-matches", action="store_true", help="enrich every matching opportunity")
    parser.add_argument("--max-attachments", type=int, default=5)
    parser.add_argument("--max-resource-mb", type=int, default=25)
    parser.add_argument(
        "--include-awards",
        action="store_true",
        help="look up matching award notices and include awarded-supplier evidence",
    )
    parser.add_argument(
        "--max-award-lookups",
        type=int,
        default=100,
        help="maximum distinct solicitation numbers to cross-check for awards",
    )
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "sam_contracts.json")
    return parser


def _filters(args: argparse.Namespace) -> dict[str, str]:
    values = {
        "title": args.title,
        "ncode": args.ncode,
        "ccode": args.ccode,
        "ptype": args.ptype,
        "state": args.state,
        "zip": args.zip_code,
        "typeOfSetAside": args.type_of_set_aside,
        "organizationName": args.organization_name,
        "solnum": args.solnum,
        "noticeid": args.noticeid,
        "rdlfrom": args.rdlfrom,
        "rdlto": args.rdlto,
    }
    return {key: value for key, value in values.items() if value}


def main() -> int:
    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT / ".env.sam")
    args = _parser().parse_args()
    if args.max_records is not None and args.max_records < 1:
        print("analyze_sam_contracts: --max-records must be positive", file=sys.stderr)
        return 2
    if args.max_attachments < 0 or args.max_resource_mb < 1 or args.max_award_lookups < 0:
        print("analyze_sam_contracts: enrichment limits are invalid", file=sys.stderr)
        return 2

    try:
        search = SAMOpportunitySearch(
            posted_from=args.posted_from,
            posted_to=args.posted_to,
            filters=_filters(args),
        )
        client = SAMGovClient.from_env()
        rows = analyze_opportunities(
            client,
            search,
            max_records=None if args.all_matches else args.max_records,
            max_attachments=args.max_attachments,
            max_resource_bytes=args.max_resource_mb * 1_000_000,
            include_awards=args.include_awards,
            max_award_lookups=args.max_award_lookups,
        )
    except SAMGovError as exc:
        print(f"analyze_sam_contracts: {exc}", file=sys.stderr)
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "search": {
            "posted_from": search.posted_from.strftime("%m/%d/%Y"),
            "posted_to": search.posted_to.strftime("%m/%d/%Y"),
            "filters": dict(search.filters),
        },
        "count": len(rows),
        "opportunities": rows,
    }
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(rows)} analyzed opportunities to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
