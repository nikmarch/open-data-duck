from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dosm.hies.income-poverty"
NAMESPACE = "odd.dosm.latest"
BASE_URL = "https://storage.dosm.gov.my/hies/"
MEASURES = ["income_mean", "income_median", "expenditure_mean", "gini", "poverty"]
# hies_district stores date as DATE and is read directly; hies_state stores date
# as VARCHAR, so the facade casts it through the sql reader.
TABLES = {
    "hies_district": ("read_parquet", ["date", "state", "district", *MEASURES]),
    "hies_state": ("sql", ["date", "state", *MEASURES]),
}
VALIDATION_SHAPES = {
    "hies_district": (["district"], 10, "WHERE state = 'Selangor' AND date"),
    "hies_state": (["state"], 3, "WHERE state IN ('Kelantan', 'Sabah', 'Selangor') AND date"),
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


def test_dosm_hies_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Department of Statistics Malaysia" in source["authority"]
    assert "OpenDOSM" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "open.dosm.gov.my/data-catalogue/hies_district" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-parquet", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_dosm_hies_discovery_casts_only_the_state_varchar_date() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "SELECT 'hies_district' AS name" in discover_sql
    assert "'read_parquet' AS reader" in discover_sql
    assert f"'{BASE_URL}hies_district.parquet' AS path" in discover_sql

    assert "SELECT 'hies_state' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_parquet(''{BASE_URL}hies_state.parquet'')" in discover_sql
    assert f"'SELECT date::DATE AS date, state, {', '.join(MEASURES)}" in discover_sql

    assert discover_sql.count("date::DATE AS date") == 1
    assert discover_sql.count(";") == 1
    assert "http://" not in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_dosm_hies_columns_hint_match_facade_columns() -> None:
    for table_id, (_, columns) in TABLES.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == columns
        assert table["columns_hint"]["date"].startswith("DATE ")
        assert table["columns_hint"]["income_median"].startswith("BIGINT ")
        assert "RM" in table["columns_hint"]["income_mean"]
        assert table["columns_hint"]["gini"].startswith("DOUBLE ")
        assert "percent" in table["columns_hint"]["poverty"]
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        for name in ("Johor", "Sabah", "Sarawak", "W.P. Kuala Lumpur", "W.P. Putrajaya"):
            assert name in table["columns_hint"]["state"]

    assert _table("hies_district")["rows_estimate"] == 322
    assert _table("hies_state")["rows_estimate"] == 32


def test_dosm_hies_validation_pairs_match_issue() -> None:
    for table_id, (order_by, limit, where) in VALIDATION_SHAPES.items():
        table = _table(table_id)
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit
        assert f"read_parquet('{BASE_URL}{table_id}.parquet')" in validation["direct_sql"]
        assert "LOAD httpfs;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_parquet" not in validation["odd_sql"]
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
        assert "::DATE" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert where in validation[sql_field]
            assert "DATE '2024-01-01'" in validation[sql_field]
            assert f"ORDER BY {', '.join(order_by)}" in validation[sql_field]
            assert f"LIMIT {limit}" in validation[sql_field]

    # Only the state file needs the VARCHAR -> DATE cast on the direct side.
    assert "date::DATE AS date" not in _table("hies_district")["validations"][0]["direct_sql"]
    assert "date::DATE AS date" in _table("hies_state")["validations"][0]["direct_sql"]


def test_dosm_hies_warns_about_two_rounds_district_churn_and_no_national_row() -> None:
    district = _table("hies_district")
    district_warnings = "\n".join(district["warnings"])
    assert "Only two survey rounds" in district_warnings
    assert "160 districts in 2022, 162 in 2024, 172 distinct names" in district_warnings
    assert "Do not average medians or Gini across districts" in district_warnings
    assert "nominal RM" in district_warnings
    assert "dosm.cpi.monthly-division" in district_warnings
    assert "refreshed in place" in district_warnings
    assert district["ask_for"] == ["state and/or district name", "survey year (2022 or 2024)"]

    state = _table("hies_state")
    state_warnings = "\n".join(state["warnings"])
    assert "Only two survey rounds" in state_warnings
    assert "no Malaysia national row" in state_warnings
    assert "do not average state values" in state_warnings
    assert "refreshed in place" in state_warnings
    assert "cast from the file's VARCHAR" in state["columns_hint"]["date"]
