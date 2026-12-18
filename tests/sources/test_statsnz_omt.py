from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statsnz.omt"
NAMESPACE = "odd.statsnz_omt.x2025"
BASE_URL = "https://www3.stats.govt.nz/HS10_by_Country/"
PATHS = {
    "exports_hs10_by_country": f"zip://{BASE_URL}2025_Exports_HS10_by_Country.zip/2025_Exports_HS10_by_Country.csv",
    "imports_hs10_by_country": f"zip://{BASE_URL}2025_Imports_HS10_by_Country.zip/2025_Imports_HS10_by_Country.csv",
}
COLUMNS = {
    "exports_hs10_by_country": {
        "month": "INTEGER",
        "hs": "VARCHAR",
        "hs_desc": "VARCHAR",
        "uom": "VARCHAR",
        "country": "VARCHAR",
        "Export_FOB": "BIGINT",
        "Export_Qty": "BIGINT",
        "Re_export_FOB": "BIGINT",
        "Re_export_Qty": "BIGINT",
        "total_export_FOB": "BIGINT",
        "total_export_qty": "BIGINT",
        "status": "VARCHAR",
    },
    "imports_hs10_by_country": {
        "month": "INTEGER",
        "hs": "VARCHAR",
        "hs_desc": "VARCHAR",
        "uom": "VARCHAR",
        "country": "VARCHAR",
        "vfd": "BIGINT",
        "cif": "BIGINT",
        "qty": "BIGINT",
        "status": "VARCHAR",
    },
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_statsnz_omt_is_a_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Stats NZ")
    assert source["license_url"] == "https://www.stats.govt.nz/about-us/copyright/"
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PATHS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_statsnz_discovery_is_safe_and_pins_column_types() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char,
    # so "Exports"/"Imports" must never appear as bare tokens like "export".
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(PATHS)
    for table_id, path in PATHS.items():
        assert rows[table_id][1:4] == ("read_csv", path, None)
        options = json.loads(rows[table_id][4])
        assert options == {"header": True, "columns": COLUMNS[table_id]}


def test_statsnz_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert set(table["columns_hint"]) == set(COLUMNS[table_id])
        assert "VARCHAR" in table["columns_hint"]["hs"]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "x2025"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert f"'{PATHS[table_id]}'," in direct_sql
        for column, column_type in COLUMNS[table_id].items():
            assert f"'{column}': '{column_type}'" in direct_sql
        assert "zipfs" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql

        # Both sides must select, filter, order and limit identically.
        def tail(sql: str) -> str:
            select = sql[sql.index("SELECT") : sql.index("\n", sql.index("SELECT"))]
            where = sql[sql.index("WHERE") :]
            return select + "\n" + where

        assert tail(direct_sql) == tail(odd_sql)


def test_statsnz_warnings_cover_trade_pitfalls() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "community zipfs" in warnings
        assert "hs is pinned to VARCHAR" in warnings
        assert "full Stats NZ labels" in warnings
        assert "NZD" in warnings
        assert "Confidential HS codes" in warnings
        assert "September" in warnings
        assert "cepii.baci" in warnings
