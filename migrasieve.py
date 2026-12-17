"""Command line for MigraSieve."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sieve_core import Invalid, Limits, Report, parse_contract, rehearse
from sieve_report import render_html, render_text


def read_text(path: Path) -> str:
    with path.open(encoding="utf-8-sig") as f:
        text = f.read(2_000_001)
    if len(text) > 2_000_000:
        raise Invalid("text input exceeds two million characters")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rehearse a SQLite migration on isolated copies.")
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--db", type=Path, help="read-only source SQLite file")
    origin.add_argument("--seed", type=Path, help="SQL for a synthetic baseline")
    parser.add_argument("migration", type=Path, help="SQL to run on the candidate branch")
    parser.add_argument("contract", type=Path, help="JSON application checks")
    parser.add_argument("--json", action="store_true", help="machine-readable stdout")
    parser.add_argument("--html", type=Path, help="create an offline report at a new path")
    parser.add_argument(
        "--show-values", action="store_true", help="include sample cells and errors"
    )
    parser.add_argument("--max-rows", type=int, default=10_000)
    parser.add_argument("--steps", type=int, default=5_000_000, help="approximate SQLite VM budget")
    args = parser.parse_args(argv)
    report: Report
    try:
        limits = Limits(args.max_rows, args.steps, args.show_values)
        checks = parse_contract(read_text(args.contract))
        report = rehearse(
            args.db,
            read_text(args.migration),
            checks,
            limits,
            seed=read_text(args.seed) if args.seed else None,
        )
        if args.html:
            with args.html.open("x", encoding="utf-8") as out:
                out.write(render_html(report))
    except (Invalid, OSError, UnicodeError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, Invalid) else type(exc).__name__
        report = {
            "format": 1,
            "exit_code": 2,
            "error": {"input_or_output": reason},
            "checks": [],
            "schema": {},
            "values": "hidden",
        }
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(render_text(report))
    return int(report["exit_code"])


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
