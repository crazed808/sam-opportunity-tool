#!/usr/bin/env python3
"""Search SAM.gov contract opportunities through the documented public API.

This CLI intentionally accepts a SAM.gov public API key via SAM_API_KEY only;
it never automates SAM.gov login or accepts a username/password.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

from src.sam_client import SAMGovClient, SAMGovError, SAMOpportunitySearch


def _default_from() -> date:
    return date.today() - timedelta(days=30)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--posted-from",
        default=_default_from().strftime("%m/%d/%Y"),
        help="posted date start (MM/DD/YYYY; default: 30 days ago)",
    )
    parser.add_argument(
        "--posted-to",
        default=date.today().strftime("%m/%d/%Y"),
        help="posted date end (MM/DD/YYYY; default: today)",
    )
    parser.add_argument("--title", help="title keyword")
    parser.add_argument("--naics", dest="ncode", help="NAICS code")
    parser.add_argument("--classification", dest="ccode", help="classification code")
    parser.add_argument(
        "--ptype",
        default="k",
        help="procurement type (default: k, Combined Synopsis/Solicitation)",
    )
    parser.add_argument("--state", help="place-of-performance state")
    parser.add_argument("--zip", dest="zip_code", help="place-of-performance ZIP")
    parser.add_argument(
        "--set-aside",
        dest="type_of_set_aside",
        default="SBA",
        help="set-aside code (default: SBA, Total Small Business Set-Aside)",
    )
    parser.add_argument("--organization", dest="organization_name", help="organization name")
    parser.add_argument("--solicitation", dest="solnum", help="solicitation number")
    parser.add_argument("--notice-id", dest="noticeid", help="notice ID")
    parser.add_argument("--response-from", dest="rdlfrom", help="response deadline start")
    parser.add_argument("--response-to", dest="rdlto", help="response deadline end")
    parser.add_argument(
        "--page-size",
        type=int,
        default=100,
        help="records per API page (1-1000; default: 100)",
    )
    parser.add_argument(
        "--max-records",
        type=int,
        help="stop after this many records",
    )
    parser.add_argument(
        "--jsonl",
        action="store_true",
        help="write one opportunity JSON object per line instead of a JSON array",
    )
    return parser


def _filters(args: argparse.Namespace) -> dict[str, str]:
    values: dict[str, str | None] = {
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
    args = _build_parser().parse_args()
    try:
        search = SAMOpportunitySearch(
            posted_from=args.posted_from,
            posted_to=args.posted_to,
            filters=_filters(args),
        )
        client = SAMGovClient.from_env()
        records = list(
            client.iter_opportunities(
                search,
                page_size=args.page_size,
                max_records=args.max_records,
            )
        )
    except SAMGovError as exc:
        print(f"sam_search: {exc}", file=sys.stderr)
        return 2

    if args.jsonl:
        for record in records:
            print(json.dumps(record, ensure_ascii=False))
        return 0

    output: dict[str, Any] = {
        "count": len(records),
        "opportunities": records,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
