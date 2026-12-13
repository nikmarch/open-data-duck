from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "noaa.spc.severe-weather"
DATA_BASE = "https://www.spc.noaa.gov/wcm/data/"
TABLE_REFS = {
    "hail_reports": "odd.noaa_spc.latest.hail_reports",
    "tornadoes": "odd.noaa_spc.latest.tornadoes",
    "wind_reports": "odd.noaa_spc.latest.wind_reports",
}
DIRECT_FILES = {
    "tornadoes": DATA_BASE + "1950-2025_actual_tornadoes.csv",
    "hail_reports": "zip://" + DATA_BASE + "1955-2025_hail.csv.zip/1955-2025_hail.csv",
    "wind_reports": "zip://" + DATA_BASE + "1955-2025_wind.csv.zip/1955-2025_wind.csv",
}
DISCOVERY_PATHS = {
    "tornadoes": "'" + DATA_BASE + "1950-{release}_actual_tornadoes.csv' AS path",
    "hail_reports": "'zip://" + DATA_BASE + "1955-{release}_hail.csv.zip/1955-{release}_hail.csv' AS path",
    "wind_reports": "'zip://" + DATA_BASE + "1955-{release}_wind.csv.zip/1955-{release}_wind.csv' AS path",
}
# Mirrors ValidateSourceControlledSql in src/open_data_duck_extension.cpp.
BLOCKED_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, str]:
    """Split discover_sql into one SELECT block per table name."""
    discover_sql = _source()["discovery"]["discover_sql"]
    blocks = re.split(r"\n\s*UNION ALL\n", discover_sql)
    rows = {}
    for block in blocks:
        name = re.search(r"SELECT '([a-z_]+)' AS name", block).group(1)
        rows[name] = block
    return rows


def _reader_columns(block: str) -> dict[str, str]:
    options = re.search(r"'(\{.*\})' AS reader_options", block).group(1)
    return json.loads(options)["columns"]


def test_spc_declares_three_release_resolved_csv_facades() -> None:
    source = _source()
    tables = _tables()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == "odd.noaa_spc.latest"
    assert source["release"]["latest"]["url"] == "https://www.spc.noaa.gov/wcm/"
    assert "1950-[0-9]{4}_actual_tornadoes" in source["release"]["latest"]["resolve_sql"]
    assert source["release"]["pinned"] == {"duckdb_setting": "noaa_spc_last_year", "example": "2025"}

    assert set(tables) == set(TABLE_REFS)
    for table_id, table_ref in TABLE_REFS.items():
        table = tables[table_id]
        assert table["ref"] == table_ref
        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        assert validation["id"] == table_ref
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert f"FROM {table_ref}" in validation["odd_sql"]
        assert f"read_csv('{DIRECT_FILES[table_id]}', header = true, columns = {{" in validation["direct_sql"]


def test_spc_zip_tables_load_zipfs_only_on_direct_side() -> None:
    tables = _tables()
    assert "zipfs" not in tables["tornadoes"]["validations"][0]["direct_sql"]
    for table_id in ("hail_reports", "wind_reports"):
        validation = tables[table_id]["validations"][0]
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert "zipfs" not in validation["odd_sql"]
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "zipfs" in warnings


def test_spc_validation_pairs_pin_stable_historic_records() -> None:
    tables = _tables()
    tornado = tables["tornadoes"]["validations"][0]
    # Moore, Oklahoma EF5 on 2013-05-20 is a single finalized record.
    for sql in (tornado["direct_sql"], tornado["odd_sql"]):
        assert "WHERE yr = 2013 AND st = 'OK' AND mag = 5" in sql
    assert tornado["limit"] == 1

    hail = tables["hail_reports"]["validations"][0]
    for sql in (hail["direct_sql"], hail["odd_sql"]):
        assert "WHERE mag >= 7.5" in sql
    assert hail["limit"] == 10

    wind = tables["wind_reports"]["validations"][0]
    for sql in (wind["direct_sql"], wind["odd_sql"]):
        assert "WHERE mag >= 140" in sql
    assert wind["limit"] == 5


def test_spc_discovery_paths_use_release_and_explicit_columns() -> None:
    """Default CSV sniffing misreads om (integers early, YYMMDDHHMM-NN ids later),
    so every facade pins an explicit column list that matches the direct SQL."""
    rows = _discovery_rows()
    tables = _tables()
    assert set(rows) == set(TABLE_REFS)
    for table_id, block in rows.items():
        assert "'read_csv' AS reader" in block
        assert DISCOVERY_PATHS[table_id] in block
        columns = _reader_columns(block)
        assert columns["om"] == "VARCHAR"
        assert columns["date"] == "DATE"
        assert columns["slat"] == "DOUBLE"
        direct_sql = tables[table_id]["validations"][0]["direct_sql"]
        for name, duck_type in columns.items():
            assert f"'{name}': '{duck_type}'" in direct_sql
        # columns_hint keys feed the source-contract canary; they must be real columns.
        assert set(tables[table_id]["columns_hint"]) <= set(columns)

    assert _reader_columns(rows["tornadoes"])["mag"] == "INTEGER"
    assert "fc" in _reader_columns(rows["tornadoes"])
    assert _reader_columns(rows["hail_reports"])["mag"] == "DOUBLE"
    assert "mt" in _reader_columns(rows["wind_reports"])
    assert "mt" not in _reader_columns(rows["hail_reports"])


def test_spc_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        tokens = set(re.findall(r"[a-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SQL_TOKENS
        assert ";" not in sql.strip().rstrip(";")
