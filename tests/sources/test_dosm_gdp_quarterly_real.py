from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dosm.gdp.quarterly-real"
NAMESPACE = "odd.dosm.latest"
URLS = {
    "gdp_qtr_real": "https://storage.dosm.gov.my/gdp/gdp_qtr_real.parquet",
    "gdp_qtr_real_sa": "https://storage.dosm.gov.my/gdp/gdp_qtr_real_sa.parquet",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_dosm_gdp_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Department of Statistics Malaysia" in source["authority"]
    assert "OpenDOSM" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(URLS)


def test_dosm_gdp_discovery_reads_official_parquet_urls() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    for table_id, url in URLS.items():
        assert f"SELECT '{table_id}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql
    assert discover_sql.count("'read_parquet' AS reader") == 2
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_dosm_gdp_validation_pairs_match_issue() -> None:
    for table_id, url in URLS.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert set(table["columns_hint"]) == {"series", "date", "value"}
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["date DESC", "series"]
        assert validation["limit"] == 6
        assert f"read_parquet('{url}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_parquet" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert "SELECT series, date, value" in validation[sql_field]
            assert "WHERE date >= DATE '2025-07-01'" in validation[sql_field]
            assert "ORDER BY date DESC, series" in validation[sql_field]
            assert "LIMIT 6" in validation[sql_field]


def test_dosm_gdp_tables_warn_about_mixed_series() -> None:
    for table_id in URLS:
        warnings = "\n".join(_table(table_id)["warnings"])
        assert "filter series" in warnings
        assert "refreshed in place" in warnings

    assert "growth_yoy" in _table("gdp_qtr_real")["columns_hint"]["series"]
    assert "no growth_yoy" in "\n".join(_table("gdp_qtr_real_sa")["warnings"])
