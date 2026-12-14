#!/usr/bin/env python3
"""Print ODD source coverage by domain and geography against the coverage plan.

Example:

  uv run python scripts/source_coverage.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

from odd.source_coverage import DEFAULT_PLAN, DEFAULT_SOURCES_DIR, build_report, format_report, load_plan, registry_source_ids


def main() -> int:
    parser = argparse.ArgumentParser(description="Report ODD source coverage against docs/source-coverage.yml")
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    parser.add_argument("--sources-dir", type=Path, default=DEFAULT_SOURCES_DIR)
    args = parser.parse_args()

    plan = load_plan(args.plan)
    print(format_report(build_report(registry_source_ids(args.sources_dir), plan), plan))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
