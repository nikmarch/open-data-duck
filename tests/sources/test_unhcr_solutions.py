from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unhcr.solutions"
NAMESPACE = "odd.unhcr.latest"
TABLE_ID = "solutions"
TABLE_REF = f"{NAMESPACE}.{TABLE_ID}"
SOLUTIONS_URL = (
    "https://api.unhcr.org/population/v1/solutions/"
    "?limit=100000&page=1&yearFrom=2024&yearTo=2024&coo_all=true&coa_all=true"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
MEASURE_COLUMNS = ["returned_refugees", "resettlement", "naturalisation", "returned_idps"]
FACADE_COLUMNS = ["year", "coo_iso", "coo_name", "coa_iso", "coa_name", *MEASURE_COLUMNS]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    [row] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def test_unhcr_solutions_is_a_cc_by_keyless_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"].startswith("https://www.unhcr.org/refugee-statistics/")
    assert "CC BY 4.0" in source["attribution"]
    assert "auth" not in source
    assert source["release"]["latest"]["method"] == "static-unhcr-api-json-sample"
    assert source["release"]["latest"]["url"] == SOLUTIONS_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert _table()["id"] == TABLE_ID
    assert _table()["ref"] == TABLE_REF
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_unhcr_solutions_shares_the_unhcr_namespace_without_table_collisions() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs: list[str] = []
    for source in registry["sources"]:
        if source.get("discovery", {}).get("namespace") != NAMESPACE:
            continue
        refs.extend(table["ref"] for table in source["tables"] if table.get("ref"))
    assert TABLE_REF in refs
    assert len(refs) == len(set(refs)), refs


def test_unhcr_solutions_discovery_row_is_a_safe_sql_facade() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == TABLE_ID
    assert reader == "sql"
    assert ";" not in path
    assert f"read_json_auto('{SOLUTIONS_URL}')" in path
    assert "unnest(items)" in path
    # The nested SQL must parse; binding needs the network so only parse here.
    duckdb.connect().extract_statements(path)

    for column in MEASURE_COLUMNS:
        expected = f"TRY_CAST(replace(CAST(r.{column} AS VARCHAR), '\"', '') AS BIGINT) AS {column}"
        assert expected in path, column
    # Legacy non-ISO codes stay out of the facade.
    assert "r.coo AS" not in path and "r.coa AS" not in path
    assert "coo_id" not in path and "coa_id" not in path


def test_unhcr_solutions_columns_hint_match_facade_columns() -> None:
    table = _table()
    assert list(table["columns_hint"]) == FACADE_COLUMNS
    _, _, path = _discovery_row()
    for column in FACADE_COLUMNS:
        assert f"AS {column}" in path, column
    # coa_iso means something different per measure; the hint must say so.
    coa_hint = table["columns_hint"]["coa_iso"]
    for word in ("resettlement", "returned_refugees", "naturalisation", "returned_idps"):
        assert word in coa_hint, word


def test_unhcr_solutions_validation_pair_pins_the_same_2024_slice() -> None:
    table = _table()
    [validation] = table["validations"]
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert validation["order_by"] == ["resettlement DESC", "coo_iso"]
    assert f"read_json_auto('{SOLUTIONS_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert "TRY_CAST(replace(CAST(r.resettlement AS VARCHAR), '\"', '') AS BIGINT)" in validation["direct_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "'USA'" in sql
        assert "ORDER BY resettlement DESC, coo_iso" in sql
        assert "LIMIT 5" in sql
        assert "IS NOT NULL" in sql


def test_unhcr_solutions_warnings_cover_sentinel_partner_meaning_and_overlap() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "yearFrom=2024&yearTo=2024" in warnings
    assert "TRY_CAST" in warnings and '"-"' in warnings
    assert "NULL means not reported, not zero" in warnings
    assert "coa_iso changes meaning per measure" in warnings
    assert "Smoke sample (2024)" in warnings and "851 rows" in warnings
    for overlap in ("unhcr.population-statistics", "unhcr.asylum", "hdx_hapi.returnees"):
        assert overlap in warnings, overlap
    assert len(table["ask_for"]) == 3
