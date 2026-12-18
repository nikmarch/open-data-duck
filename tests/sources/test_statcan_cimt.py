from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statcan.cimt"
NAMESPACE = "odd.statcan_cimt.x2025"
BASE_URL = "https://www150.statcan.gc.ca/n1/pub/71-607-x/2021004/zip/"
PATHS = {
    "imports_hs10": f"zip://{BASE_URL}CIMT-CICM_Imp_2025.zip/CIMT-CICM_Imp_2025/ODPFN014_202512N.csv",
    "exports_total_hs8": f"zip://{BASE_URL}CIMT-CICM_Tot_Exp_2025.zip/CIMT-CICM_Tot_Exp_2025/ODPFN017_202512N.csv",
    "exports_domestic_hs8": f"zip://{BASE_URL}CIMT-CICM_Dom_Exp_2025.zip/CIMT-CICM_Dom_Exp_2025/ODPFN016_202512N.csv",
}
COLUMNS = {
    "imports_hs10": {
        "YearMonth": "INTEGER",
        "HS10": "VARCHAR",
        "Country": "VARCHAR",
        "Province": "VARCHAR",
        "State": "VARCHAR",
        "Value": "BIGINT",
        "Quantity": "BIGINT",
        "UoM": "VARCHAR",
    },
    "exports_total_hs8": {
        "YearMonth": "INTEGER",
        "HS8": "VARCHAR",
        "Country": "VARCHAR",
        "State": "VARCHAR",
        "Value": "BIGINT",
        "Quantity": "BIGINT",
        "UoM": "VARCHAR",
    },
    "exports_domestic_hs8": {
        "YearMonth": "INTEGER",
        "HS8": "VARCHAR",
        "Country": "VARCHAR",
        "Province": "VARCHAR",
        "State": "VARCHAR",
        "Value": "BIGINT",
        "Quantity": "BIGINT",
        "UoM": "VARCHAR",
    },
}
HS_COLUMN = {"imports_hs10": "HS10", "exports_total_hs8": "HS8", "exports_domestic_hs8": "HS8"}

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


def test_statcan_cimt_is_an_open_licence_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Canada")
    assert source["license_url"] == "https://www.statcan.gc.ca/en/terms-conditions/open-licence"
    assert "71-607-X2021004" in source["attribution"]
    assert "Open Licence" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PATHS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_statcan_cimt_discovery_is_safe_and_pins_column_types() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char,
    # so table names and ZIP paths must never contain bare tokens like "export"
    # or "import" ("Imp", "Exp" and "exports_total_hs8" are fine).
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(PATHS)
    for table_id, path in PATHS.items():
        assert rows[table_id][1:4] == ("read_csv", path, None)
        options = json.loads(rows[table_id][4])
        assert options == {"header": True, "columns": COLUMNS[table_id]}


def test_statcan_cimt_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert set(table["columns_hint"]) == set(COLUMNS[table_id])
        assert "VARCHAR" in table["columns_hint"][HS_COLUMN[table_id]]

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


def test_statcan_cimt_warnings_cover_trade_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "community zipfs" in warnings
        assert f"{HS_COLUMN[table_id]} is pinned to VARCHAR" in warnings
        assert "ODPF_6_CtyDesc.TXT" in warnings
        assert "CAD" in warnings
        assert "February" in warnings
        assert "cepii.baci" in warnings
