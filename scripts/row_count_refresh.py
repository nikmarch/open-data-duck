#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

from odd.row_count_refresh import apply_counts, latest_counts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Write the newest row counts from source contract canary reports into tables[].rows_* in the registry"
    )
    parser.add_argument("reports", type=Path, nargs="+", help="canary report JSON files, or directories searched for *.json")
    parser.add_argument("--sources-dir", type=Path, default=Path("registry/sources"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = [path for item in args.reports for path in (sorted(item.rglob("*.json")) if item.is_dir() else [item])]
    if not paths:
        # Without this, a failed download would look like "nothing changed" and close the open PR.
        print("No canary reports found")
        return 1
    counts = latest_counts([json.loads(path.read_text(encoding="utf-8")) for path in paths])
    changed, left_out = apply_counts(counts, args.sources_dir)
    print(f"Read {len(paths)} report(s) with counts for {len(counts)} table(s)")
    for line in left_out:
        print(f"- left out {line}")
    print(f"Updated {len(changed)} source file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
