from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dosm.cpi.monthly-division"
NAMESPACE = "odd.dosm.latest"
BASE_URL = "https://storage.dosm.gov.my/cpi/"
# Both Parquet files store date as TIMESTAMP_NS, so every table goes through the
# sql reader and the facade exposes DATE like the other dosm.* tables.
TABLES = {
    "cpi_division": ("cpi_2d", ["date", "division", "index"]),
    "cpi_state_division": ("cpi_2d_state", ["state", "date", "division", "index"]),
}
VALIDATION_SHAPES = {
    "cpi_division": (["date", "division"], 8, "WHERE division IN ('overall', '01') AND date >= DATE '2026-08-01'"),
    "cpi_state_division": (["date", "state"], 4, "AND date >= DATE '2026-11-01'"),
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_dosm_cpi_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Department of Statistics Malaysia" in source["authority"]
    assert "OpenDOSM" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "open.dosm.gov.my/data-catalogue/cpi_headline" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-parquet", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_dosm_cpi_discovery_casts_timestamp_to_date() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    for table_id, (file_stem, columns) in TABLES.items():
        assert f"SELECT '{table_id}' AS name" in discover_sql
        assert f"read_parquet(''{BASE_URL}{file_stem}.parquet'')" in discover_sql
        assert f"'SELECT {', '.join(columns).replace('date', 'date::DATE AS date')}" in discover_sql
    assert discover_sql.count("'sql' AS reader") == len(TABLES)
    assert "'read_parquet' AS reader" not in discover_sql
    assert discover_sql.count("date::DATE AS date") == len(TABLES)
    assert discover_sql.count(";") == 1
    assert "http://" not in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_dosm_cpi_columns_hint_match_facade_columns() -> None:
    for table_id, (_, columns) in TABLES.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == columns
        assert table["columns_hint"]["date"].startswith("DATE ")
        assert "2010" in table["columns_hint"]["index"]
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0


def test_dosm_cpi_validation_pairs_match_issue() -> None:
    for table_id, (order_by, limit, where) in VALIDATION_SHAPES.items():
        table = _table(table_id)
        file_stem, _ = TABLES[table_id]
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit
        assert f"read_parquet('{BASE_URL}{file_stem}.parquet')" in validation["direct_sql"]
        assert "LOAD httpfs;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_parquet" not in validation["odd_sql"]
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
        # The direct side casts TIMESTAMP_NS to DATE to match the facade; the facade does not.
        assert "date::DATE AS date" in validation["direct_sql"]
        assert "::DATE" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert where in validation[sql_field]
            assert f"ORDER BY {', '.join(order_by)}" in validation[sql_field]
            assert f"LIMIT {limit}" in validation[sql_field]


def test_dosm_cpi_warns_about_overall_nulls_and_state_weights() -> None:
    national = _table("cpi_division")
    national_warnings = "\n".join(national["warnings"])
    assert "filter division" in national_warnings
    assert "NULL index" in national_warnings
    assert "lag(index, 12)" in national_warnings
    assert "refreshed in place" in national_warnings
    for label in ("01 Food", "07 Transport", "13 Personal care", "overall"):
        assert label in national["columns_hint"]["division"]

    state = _table("cpi_state_division")
    state_warnings = "\n".join(state["warnings"])
    assert "no Malaysia row" in state_warnings
    assert "Do not average state indices" in state_warnings
    assert "refreshed in place" in state_warnings
    for name in ("Johor", "Sabah", "Sarawak", "W.P. Kuala Lumpur", "W.P. Putrajaya"):
        assert name in state["columns_hint"]["state"]
