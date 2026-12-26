#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

from odd.source_contract_canary import (
    DEFAULT_INSTALL_REPOSITORY,
    HTTP_PROXY_ENV_VAR,
    HttpProxy,
    build_report,
    http_proxy_from_env,
    parse_shard,
    sync_github_issues,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the Open Data Duck source contract canary")
    parser.add_argument("--registry", type=Path, default=Path("registry/sources.yml"))
    parser.add_argument("--report", type=Path, default=Path("source-contract-report.json"))
    parser.add_argument("--source", action="append", dest="source_ids", default=[], help="source id to check; may be repeated")
    parser.add_argument(
        "--install-repository",
        default=DEFAULT_INSTALL_REPOSITORY,
        help="DuckDB extension repository used before loading open_data_duck; pass empty string to disable",
    )
    parser.add_argument("--sync-issues", action="store_true", help="create/update/close GitHub issues from the report")
    parser.add_argument("--repo", help="GitHub repo for issue sync, e.g. owner/name")
    parser.add_argument("--dry-run", action="store_true", help="print planned issue actions without writing GitHub")
    parser.add_argument(
        "--table-timeout-seconds",
        type=int,
        default=120,
        help="maximum seconds to spend inspecting one source table",
    )
    parser.add_argument("--jobs", type=int, default=1, help="number of tables to inspect concurrently")
    parser.add_argument(
        "--shard",
        type=parse_shard,
        default=None,
        metavar="INDEX/COUNT",
        help=(
            "check only the sources whose stable hash bucket is INDEX of COUNT (zero-based), e.g. the hourly "
            "schedule passes $(date -u +%%H)/24 so 24 runs cover every source once a day"
        ),
    )
    parser.add_argument(
        "--http-proxy",
        default=None,
        help=(
            "http://[user:pass@]host:port proxy used to retry tables the upstream refuses with HTTP 401/403; "
            f"defaults to ${HTTP_PROXY_ENV_VAR}; unset disables the fallback"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    install_repository = args.install_repository or None
    http_proxy = http_proxy_from_env() if args.http_proxy is None else HttpProxy.from_url(args.http_proxy)
    if http_proxy is not None:
        print(f"HTTP proxy fallback enabled for refused upstreams via {http_proxy.host}", flush=True)
    report = build_report(
        args.registry,
        source_ids=args.source_ids,
        install_repository=install_repository,
        table_timeout_seconds=args.table_timeout_seconds,
        jobs=args.jobs,
        http_proxy=http_proxy,
        shard=args.shard,
        repo=args.repo,
        progress=lambda line: print(line, flush=True),
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {args.report}")
    print(json.dumps(report["summary"], sort_keys=True))

    if args.sync_issues:
        actions = sync_github_issues(report, repo=args.repo, dry_run=args.dry_run)
        if actions:
            print("Issue sync actions:")
            for action in actions:
                print(f"- {action}")
        else:
            print("Issue sync actions: none")

    return 1 if report["summary"]["breaking"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
