"""force_download is reader plumbing the engine applies per source (issue #1434).

A facade query is `FROM odd.<provider>.<release>.<table>` and nothing else. A source whose hosts
reject DuckDB's HTTP HEAD probe or its range requests declares `discovery.force_download: true`
and the engine reads those hosts with force_download in the caller's session, so no registry text
may tell the user to `SET force_download`. `direct_sql` is raw DuckDB control and may still set it.
"""

from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry

REGISTRY = load_registry(Path("registry/sources.yml"))["sources"]


def _tables():
    for source in REGISTRY:
        for table in source.get("tables") or []:
            yield source, table


def test_no_odd_sql_sets_force_download() -> None:
    offenders = [
        validation["id"]
        for _, table in _tables()
        for validation in table.get("validations") or []
        if "force_download" in (validation.get("odd_sql") or "")
    ]
    assert offenders == [], f"odd_sql must not set force_download; declare discovery.force_download instead: {offenders}"


def test_no_warning_tells_the_user_to_set_force_download() -> None:
    offenders = []
    for source, table in _tables():
        for warning in list(source.get("warnings") or []) + list(table.get("warnings") or []):
            if "force_download" in warning:
                offenders.append((table["ref"], warning[:80]))
    assert offenders == [], f"warnings must not mention force_download: {offenders}"


def test_direct_sql_force_download_implies_source_declares_it() -> None:
    """When the direct_sql control needs force_download to reach the host, the facade over the
    same host needs it too; the source must say so, or the facade fails on the HEAD probe."""
    offenders = [
        validation["id"]
        for source, table in _tables()
        for validation in table.get("validations") or []
        if "SET force_download" in (validation.get("direct_sql") or "")
        and not (source.get("discovery") or {}).get("force_download")
    ]
    assert offenders == [], f"direct_sql sets force_download but the source does not declare discovery.force_download: {offenders}"


def test_declaring_sources_load_httpfs() -> None:
    """force_download is an httpfs setting. The engine skips it on the discovery connection for a
    source that does not load httpfs (nothing to apply it to), so a real source that declares it
    must list httpfs or its declaration is dead. Local fixtures are the one exception."""
    offenders = [
        source["id"]
        for source in REGISTRY
        if (source.get("discovery") or {}).get("force_download")
        and not source["id"].startswith("aaa.")
        and "httpfs"
        not in {
            (extension if isinstance(extension, str) else extension["name"]).lower()
            for extension in (source.get("requirements") or {}).get("duckdb_extensions") or []
        }
    ]
    assert offenders == [], f"discovery.force_download without httpfs in requirements.duckdb_extensions: {offenders}"
