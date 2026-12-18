from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unhcr.asylum"
NAMESPACE = "odd.unhcr.latest"
API_BASE = "https://api.unhcr.org/population/v1"
QUERY = "?limit=100000&page=1&yearFrom=2024&yearTo=2024&coo_all=true&coa_all=true"
APPLICATIONS_URL = f"{API_BASE}/asylum-applications/{QUERY}"
DECISIONS_URL = f"{API_BASE}/asylum-decisions/{QUERY}"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
APPLICATION_COLUMNS = [
    "year", "coo_iso", "coo_name", "coa_iso", "coa_name",
    "procedure_type", "app_type", "dec_level", "app_pc", "applied",
]
DECISION_COUNT_COLUMNS = ["dec_recognized", "dec_other", "dec_rejected", "dec_closed"]
DECISION_COLUMNS = [
    "year", "coo_iso", "coo_name", "coa_iso", "coa_name",
    "procedure_type", "dec_level", "dec_pc", *DECISION_COUNT_COLUMNS, "dec_total",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_unhcr_asylum_is_a_cc_by_keyless_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"].startswith("https://www.unhcr.org/refugee-statistics/")
    assert "CC BY 4.0" in source["attribution"]
    assert "auth" not in source
    assert source["release"]["latest"]["method"] == "static-unhcr-api-json-sample"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["asylum_applications", "asylum_decisions"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_unhcr_asylum_discovery_rows_are_safe_sql_facades() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert sorted(rows) == ["asylum_applications", "asylum_decisions"]
    for name, url in (("asylum_applications", APPLICATIONS_URL), ("asylum_decisions", DECISIONS_URL)):
        _, reader, path = rows[name]
        assert reader == "sql"
        assert ";" not in path
        assert f"read_json_auto('{url}')" in path
        assert "unnest(items)" in path
        # The nested SQL must parse; binding needs the network so only parse here.
        duckdb.connect().extract_statements(path)

    decisions_path = rows["asylum_decisions"][2]
    for column in DECISION_COUNT_COLUMNS:
        expected = f"TRY_CAST(replace(CAST(r.{column} AS VARCHAR), '\"', '') AS BIGINT) AS {column}"
        assert expected in decisions_path, column
    assert "CAST(r.dec_total AS BIGINT) AS dec_total" in decisions_path
    assert "CAST(r.applied AS BIGINT) AS applied" in rows["asylum_applications"][2]


def test_unhcr_asylum_columns_hint_match_facade_columns() -> None:
    tables = _tables()
    rows = _discovery_rows()
    for table_id, columns in (
        ("asylum_applications", APPLICATION_COLUMNS),
        ("asylum_decisions", DECISION_COLUMNS),
    ):
        assert list(tables[table_id]["columns_hint"]) == columns
        path = rows[table_id][2]
        for column in columns:
            assert f"AS {column}" in path, (table_id, column)


def test_unhcr_asylum_validation_pairs_pin_the_same_2024_slice() -> None:
    tables = _tables()
    for table_id, url in (
        ("asylum_applications", APPLICATIONS_URL),
        ("asylum_decisions", DECISIONS_URL),
    ):
        table = tables[table_id]
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert f"read_json_auto('{url}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        order_by = f"ORDER BY {', '.join(validation['order_by'])}"
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert "'SYR'" in sql and "'DEU'" in sql
            assert order_by in sql
            assert "LIMIT 5" in sql


def test_unhcr_asylum_warnings_cover_paging_units_and_quoted_counts() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "502" in warnings
        assert "persons (P) and cases (C)" in warnings
        assert "2000" in warnings
        assert "Smoke sample (2024)" in warnings
    assert "TRY_CAST" in "\n".join(tables["asylum_decisions"]["warnings"])
    assert "unhcr.population-statistics" in "\n".join(tables["asylum_applications"]["warnings"])
