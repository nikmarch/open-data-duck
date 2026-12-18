#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import UTC, date, datetime
from pathlib import Path

from odd.row_count_refresh import apply_report, build_report
from odd.source_contract_canary import DEFAULT_INSTALL_REPOSITORY


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Measure ODD facade row counts and refresh tables[].rows_* in the registry")
    parser.add_argument("--registry", type=Path, default=Path("registry/sources.yml"))
    parser.add_argument("--sources-dir", type=Path, default=Path("registry/sources"))
    parser.add_argument("--report", type=Path, default=Path("row-count-report.json"))
    parser.add_argument("--source", action="append", dest="source_ids", default=[], help="source id to measure; may be repeated")
    parser.add_argument(
        "--install-repository",
        default=DEFAULT_INSTALL_REPOSITORY,
        help="DuckDB extension repository used before loading open_data_duck; pass empty string to disable",
    )
    parser.add_argument("--table-timeout-seconds", type=int, default=120, help="maximum seconds for one table's count(*)")
    parser.add_argument("--jobs", type=int, default=4, help="tables measured in parallel")
    parser.add_argument("--apply", action="store_true", help="write measured values into registry/sources/*.yml")
    parser.add_argument("--as-of", type=date.fromisoformat, default=None, help="rows_as_of date (default: today, UTC)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = build_report(
        args.registry,
        source_ids=args.source_ids,
        install_repository=args.install_repository or None,
        table_timeout_seconds=args.table_timeout_seconds,
        jobs=args.jobs,
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {args.report}")
    print(json.dumps(report["summary"], sort_keys=True))
    for result in report["results"]:
        if result["status"] == "measured":
            print(f"- {result['table_ref']}: {result['rows_estimate']} rows ({result['rows_basis']}, {result.get('seconds')}s)")
        else:
            print(f"- {result['table_ref']}: {result['status']} {result.get('error', '')}".rstrip())
    if args.apply:
        as_of = args.as_of or datetime.now(UTC).date()
        changed = apply_report(report, args.sources_dir, as_of=as_of)
        print(f"Updated {len(changed)} source file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
