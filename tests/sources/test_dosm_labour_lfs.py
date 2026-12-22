from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dosm.labour.lfs"
NAMESPACE = "odd.dosm.latest"
URLS = {
    "lfs_monthly": "https://storage.dosm.gov.my/labour/lfs_month.parquet",
    "lfs_quarterly_state": "https://storage.dosm.gov.my/labour/lfs_qtr_state.parquet",
}
COUNT_COLUMNS = {"lf", "lf_employed", "lf_unemployed", "lf_outside"}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_dosm_lfs_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Department of Statistics Malaysia" in source["authority"]
    assert "OpenDOSM" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Labour Force Survey" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == "https://storage.dosm.gov.my/labour/"
    assert [table["id"] for table in source["tables"]] == list(URLS)


def test_dosm_lfs_discovery_reads_official_parquet_urls() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    for table_id, url in URLS.items():
        assert f"SELECT '{table_id}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql
    assert discover_sql.count("'read_parquet' AS reader") == 2
    assert discover_sql.count(";") == 1
    # The issue notes that lfs_state.parquet 404s; only the catalogue-linked lfs_qtr_state file is used.
    assert "lfs_state.parquet" not in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_dosm_lfs_monthly_validation_pair_matches_issue() -> None:
    table = _table("lfs_monthly")
    assert table["ref"] == f"{NAMESPACE}.lfs_monthly"
    assert set(table["columns_hint"]) == COUNT_COLUMNS | {"date", "p_rate", "ep_ratio", "u_rate"}
    [validation] = table["validations"]
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["date"]
    assert validation["limit"] == 4
    assert f"read_parquet('{URLS['lfs_monthly']}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "SELECT date, lf, lf_employed, lf_unemployed, u_rate, p_rate" in validation[sql_field]
        assert "WHERE date >= DATE '2026-07-01'" in validation[sql_field]
        assert "ORDER BY date" in validation[sql_field]
        assert "LIMIT 4" in validation[sql_field]


def test_dosm_lfs_quarterly_state_validation_pair_matches_issue() -> None:
    table = _table("lfs_quarterly_state")
    assert table["ref"] == f"{NAMESPACE}.lfs_quarterly_state"
    assert set(table["columns_hint"]) == COUNT_COLUMNS | {"date", "state", "p_rate", "u_rate"}
    assert "ep_ratio" not in table["columns_hint"]
    [validation] = table["validations"]
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["state"]
    assert validation["limit"] == 5
    assert f"read_parquet('{URLS['lfs_quarterly_state']}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "SELECT date, state, lf, lf_unemployed, u_rate" in validation[sql_field]
        assert "WHERE date = DATE '2026-07-01'" in validation[sql_field]
        assert "ORDER BY state" in validation[sql_field]
        assert "LIMIT 5" in validation[sql_field]


def test_dosm_lfs_tables_warn_about_units_and_coverage() -> None:
    for table_id in URLS:
        warnings = "\n".join(_table(table_id)["warnings"])
        assert "thousands of persons" in warnings
        assert "refreshed in place" in warnings

    monthly_warnings = "\n".join(_table("lfs_monthly")["warnings"])
    assert "not seasonally adjusted" in monthly_warnings

    state_warnings = "\n".join(_table("lfs_quarterly_state")["warnings"])
    assert "no Malaysia total row" in state_warnings
    assert "no ep_ratio column" in state_warnings
