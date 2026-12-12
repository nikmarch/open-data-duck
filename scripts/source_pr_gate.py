#!/usr/bin/env python3
"""Pre-merge gate for source registry PRs: validation pairs + canary schema probe.

Examples:

  # sources changed vs origin/main, extension installed from a local repository dir
  uv run python scripts/source_pr_gate.py --base origin/main \
      --install-repository /tmp/odd-repo --report source-pr-gate.json

  # explicit sources, published Pages artifact
  uv run python scripts/source_pr_gate.py --source fdic.bankfind-institutions
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from odd.source_contract_canary import DEFAULT_INSTALL_REPOSITORY
from odd.source_pr_gate import (
    changed_paths_from_git,
    changed_source_ids,
    dump_report,
    format_report,
    run_gate,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gate a source registry PR before merge")
    parser.add_argument("--registry", type=Path, default=Path("registry/sources.yml"))
    parser.add_argument("--report", type=Path, default=Path("source-pr-gate.json"))
    parser.add_argument("--source", action="append", dest="source_ids", default=[], help="source id to gate; may be repeated")
    parser.add_argument("--base", help="git ref to diff against to discover changed sources, e.g. origin/main")
    parser.add_argument(
        "--install-repository",
        default=DEFAULT_INSTALL_REPOSITORY,
        help="DuckDB extension repository for open_data_duck (local dir or URL); empty string disables FORCE INSTALL",
    )
    parser.add_argument("--table-timeout-seconds", type=int, default=180)
    parser.add_argument("--skip-canary", action="store_true", help="run validation pairs only")
    parser.add_argument("--allow-empty", action="store_true", help="exit 0 when the PR touches no registry source")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    source_ids = list(args.source_ids)
    if args.base:
        source_ids.extend(sid for sid in changed_source_ids(changed_paths_from_git(args.base), args.registry) if sid not in source_ids)
    if not source_ids:
        print("Source PR gate: no registry sources to check")
        return 0 if args.allow_empty else 2

    report = run_gate(
        args.registry,
        source_ids,
        install_repository=args.install_repository or None,
        table_timeout_seconds=args.table_timeout_seconds,
        skip_canary=args.skip_canary,
    )
    dump_report(report, args.report)
    print(format_report(report))
    print(f"Wrote {args.report}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
