from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "faa.aircraft-registry"
ARCHIVE_URL = "https://registry.faa.gov/database/ReleasableAircraft.zip"
NAMESPACE = "odd.faa_aircraft_registry.latest"
TABLE_MEMBERS = {
    "aircraft": "MASTER.txt",
    "aircraft_reference": "ACFTREF.txt",
    "engine_reference": "ENGINE.txt",
    "deregistered_aircraft": "DEREG.txt",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_paths() -> dict[str, str]:
    with duckdb.connect() as connection:
        rows = connection.execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(reader == "sql" for _name, reader, _path in rows)
    return {name: path for name, _reader, path in rows}


def test_faa_aircraft_registry_declares_four_zipfs_facades() -> None:
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == ARCHIVE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(tables) == list(TABLE_MEMBERS)

    for table_id, member in TABLE_MEMBERS.items():
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        validation = table["validations"][0]
        assert table["ref"] == ref
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert f"read_csv('zip://{ARCHIVE_URL}/{member}', header = true, all_varchar = true)" in validation["direct_sql"]
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "zip://" not in validation["odd_sql"]


def test_faa_aircraft_registry_validation_pairs_download_whole_files_without_a_user_set() -> None:
    """registry.faa.gov answers DuckDB's HEAD probe with HTTP 503. The direct control sets
    force_download; the facade gets it from discovery.force_download (#1434)."""
    assert _source()["discovery"]["force_download"] is True
    for table in _source()["tables"]:
        validation = table["validations"][0]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        assert "force_download" not in "\n".join(table["warnings"])
    assert "downloads the full" in "\n".join(_source()["tables"][0]["warnings"])


def test_faa_aircraft_registry_discovery_trims_and_renames_every_column() -> None:
    paths = _discovered_paths()
    assert list(paths) == list(TABLE_MEMBERS)
    for table_id, path in paths.items():
        assert ";" not in path
        assert path.lstrip().startswith("SELECT trim(")
        assert f"FROM read_csv('zip://{ARCHIVE_URL}/{TABLE_MEMBERS[table_id]}', header = true, all_varchar = true)" in path
        aliases = re.findall(r'trim\("[^"]+"\) AS ([a-z0-9_]+)', path)
        assert aliases and len(aliases) == len(set(aliases))
        # The trailing-comma phantom column must never be exposed.
        assert "column" not in " ".join(aliases)


def test_faa_aircraft_registry_columns_hint_matches_facade_aliases() -> None:
    """The source-contract canary compares columns_hint keys against the facade
    schema, so every hinted column must be one of the snake_case aliases."""
    paths = _discovered_paths()
    for table in _source()["tables"]:
        aliases = set(re.findall(r'AS ([a-z0-9_]+)', paths[table["id"]]))
        assert set(table["columns_hint"]) <= aliases, table["id"]
    assert "mode_s_code_hex" in _source()["tables"][0]["columns_hint"]


def test_faa_aircraft_registry_facade_sql_parses_offline() -> None:
    with duckdb.connect() as connection:
        for path in _discovered_paths().values():
            # json_serialize_sql parses without binding the remote read_csv.
            row = connection.execute("SELECT json_serialize_sql(?::VARCHAR)", [path]).fetchone()
            assert row is not None
            assert '"error":false' in row[0].replace(" ", "")


def test_faa_aircraft_registry_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    """The native validator tokenizes source SQL on non-alphanumerics and rejects
    blocked tokens even inside string literals and aliases."""
    sql_texts = [_source()["discovery"]["discover_sql"], *_discovered_paths().values()]
    for sql in sql_texts:
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_faa_aircraft_registry_warnings_cover_pii_and_daily_refresh() -> None:
    table = _source()["tables"][0]
    metadata = "\n".join([_source()["attribution"], *table["warnings"], *table["ask_for"]]).casefold()
    for fragment in ["refreshed daily", "individual owners", "yyyymmdd", "leading n", "public domain", "mode s hex"]:
        assert fragment in metadata


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live FAA registry ZIP through community zipfs",
)
def test_faa_aircraft_registry_live_validation_pairs_match() -> None:
    """Network smoke: each direct_sql result equals the facade SQL result when the
    facade reference is replaced by its discovered source-controlled SELECT."""
    source = _source()
    paths = _discovered_paths()
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs; SET force_download = true;")
    for table in source["tables"]:
        validation = table["validations"][0]
        direct = validation["direct_sql"].split("SET force_download = true;", 1)[1]
        odd = validation["odd_sql"].split("(TYPE open_data_duck);", 1)[1]
        odd = odd.replace(table["ref"], f"({paths[table['id']]}) AS facade")
        expected = connection.execute(direct).fetchall()
        assert expected, table["id"]
        assert connection.execute(odd).fetchall() == expected, table["id"]
