from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cvk_lv.saeima2022"
NAMESPACE = "odd.cvk_lv.latest"
BASE_URL = "https://data.gov.lv/dati/dataset/b89db791-7f89-4969-87ac-0700b2f541a0/resource/"
TABLE_FILES = {
    "department_list_votes": "76858736-6f50-4fdb-a495-d93b5c11dac9/download/departmentresults.json",
    "elected_candidates": "0cdfc497-baa6-425d-adb1-104e77cf9188/download/electedcandidates.json",
}
COLUMNS = {
    "department_list_votes": [
        "department_type", "department_code", "department_id", "department_name", "parent_id", "address",
        "station_count", "registered_voters", "voters_voted", "turnout_pct", "valid_envelopes", "valid_votes",
        "list_number", "list_id", "list_name", "votes", "vote_pct", "seats",
    ],
    "elected_candidates": [
        "place_number", "first_name", "surname", "candidate_id", "list_position", "list_number", "list_id",
        "list_name", "constituency_id", "constituency_name", "candidate_votes", "candidate_votes_pct",
        "plus_marks", "minus_marks", "list_votes_national", "is_elected", "is_struck_out",
    ],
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


def _discovery_rows(release: str) -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _aliases(sql: str) -> list[str]:
    select = sql.split("SELECT ", 1)[1].split(" FROM ", 1)[0]
    return [part.strip().rsplit(" AS ", 1)[1] for part in select.split(", ")]


def test_cvk_lv_saeima2022_is_a_cc0_source_with_a_fixed_election_release() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "Centrālā vēlēšanu komisija" in source["attribution"]
    assert "data.gov.lv" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_FILES)

    latest = source["release"]["latest"]
    assert latest["resolve_sql"].strip() == "SELECT 'saeima2022' AS release;"
    assert latest["source_release"] == "2022-10-01"


def test_cvk_lv_saeima2022_discovery_sql_is_safe_and_reads_the_cvk_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects semicolons and blocked tokens
    # anywhere in the discovery SQL and in each returned table SQL.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows("saeima2022")
    assert set(rows) == set(TABLE_FILES)
    for table_id, file_name in TABLE_FILES.items():
        name, reader, path, layer, options = rows[table_id]
        assert reader == "sql" and layer is None and options is None
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert re.findall(r"read_json\('([^']+)'", path) == [BASE_URL + file_name]
        # The nested JSON types are pinned so the facade schema is stable.
        assert "columns = {" in path
        assert _aliases(path) == COLUMNS[table_id]
        duckdb.connect().execute(f"EXPLAIN {path}")

    assert "unnest(CandidateLists) AS cl" in rows["department_list_votes"][2]


def test_cvk_lv_saeima2022_unknown_election_has_no_paths() -> None:
    rows = _discovery_rows("saeima2018")
    assert set(rows) == set(TABLE_FILES)
    assert all(row[2] is None for row in rows.values())


def test_cvk_lv_saeima2022_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, columns in COLUMNS.items():
        assert list(tables[table_id]["columns_hint"]) == columns
    assert any("Always filter department_type" in w for w in tables["department_list_votes"]["warnings"])
    assert any("Only elected deputies" in w for w in tables["elected_candidates"]["warnings"])

    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.cvk_lv.saeima2022.{table_id}"
        assert validation["release"] == "saeima2022"
        assert validation["source_release"] == "2022-10-01"
        assert f"FROM {validation['id']}" in validation["odd_sql"]
        assert BASE_URL + TABLE_FILES[table_id] in validation["direct_sql"]
        direct_select = validation["direct_sql"].split("\nSELECT ")[1].split("\nFROM")[0]
        odd_select = validation["odd_sql"].split("\nSELECT ")[1].split("\nFROM")[0]
        assert direct_select == odd_select
        assert validation["direct_sql"].split("\nWHERE ")[-1] == validation["odd_sql"].split("\nWHERE ")[-1]
