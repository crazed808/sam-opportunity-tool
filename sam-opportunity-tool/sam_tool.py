#!/usr/bin/env python3
"""Install, configure, refresh, and open the local SAM.gov opportunity dashboard."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
COMMANDS = {
    "search": ("scripts/sam_search.py", "search notices without enriching them"),
    "analyze": ("scripts/analyze_sam_contracts.py", "fetch, enrich and rank SAM.gov notices"),
    "suppliers": ("scripts/discover_sam_suppliers.py", "research supplier leads and generate draft RFQs"),
    "dashboard": ("apps/sam_contract_dashboard.py", "serve the dashboard on localhost"),
}


def run(*args: str) -> int:
    return subprocess.run([str(PYTHON), "-u", *args], cwd=ROOT).returncode


def setup() -> int:
    for name in (".env.sam", ".env.business"):
        path = ROOT / name
        try:
            with path.open("x", encoding="utf-8") as config:
                config.write((ROOT / f"{name}.example").read_text(encoding="utf-8"))
        except FileExistsError:
            print(f"Kept existing {name}")
        else:
            print(f"Created {name}")
    print("Open .env.sam in a text editor and set SAM_API_KEY to your own key from SAM.gov Account Details.")
    print("Optionally edit .env.business for your RFQ signature. Do not share either file.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("install", help="create .venv and install requirements.txt")
    commands.add_parser("setup", help="create local env files without overwriting them")
    for name, (_, help_text) in COMMANDS.items():
        commands.add_parser(name, help=help_text, add_help=False)
    refresh = commands.add_parser("refresh", help="analyze notices and generate RFQs using the SAM directory")
    refresh.add_argument("--skip-suppliers", action="store_true", help="analyze only; skip supplier-directory requests")
    refresh.add_argument("--output", default="data/sam_contracts.json", help="analysis file (use --data with dashboard for a custom path)")
    args, forwarded = parser.parse_known_args()
    if args.command in {"install", "setup"} and forwarded:
        parser.error(f"unrecognized arguments: {' '.join(forwarded)}")
    if args.command == "setup":
        return setup()
    if args.command == "install":
        if sys.version_info < (3, 10):
            parser.error("Python 3.10 or newer is required")
        if not PYTHON.is_file():
            venv.create(VENV, with_pip=True)
        return run("-m", "pip", "install", "-r", "requirements.txt")
    if not PYTHON.is_file():
        parser.error("dependencies are not installed; run `python sam_tool.py install` first")
    try:
        if args.command != "refresh":
            return run(COMMANDS[args.command][0], *forwarded)
        status = run(COMMANDS["analyze"][0], "--output", args.output, *forwarded)
        if status or args.skip_suppliers or "--help" in forwarded or "-h" in forwarded:
            return status
        return run(COMMANDS["suppliers"][0], "--input", args.output, "--all", "--no-web", "--max-candidates", "5")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
