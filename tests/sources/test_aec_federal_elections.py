from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "aec.federal-elections"
NAMESPACE = "odd.aec.latest"
BASE_URL = "https://results.aec.gov.au/31496/Website/Downloads/"
CANDIDATE_URL = f"{BASE_URL}HouseFirstPrefsByCandidateByVoteTypeDownload-31496.csv"
POLLING_PLACES_URL = f"{BASE_URL}GeneralPollingPlacesDownload-31496.csv"
STATES = ("NSW", "VIC", "QLD", "WA", "SA", "TAS", "ACT", "NT")
STATE_URLS = [f"{BASE_URL}HouseStateFirstPrefsByPollingPlaceDownload-31496-{state}.csv" for state in STATES]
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


def test_aec_federal_elections_is_a_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.aec.gov.au/footer/Copyright.htm"
    assert "Australian Electoral Commission" in source["attribution"]
    assert "Creative Commons Attribution 4.0" in source["attribution"]
    assert "endorsement" in source["attribution"]
    assert source["release"]["latest"]["url"] == CANDIDATE_URL
    assert source["release"]["latest"]["source_release"] == "2025-05-03"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == [
        "house_first_prefs_by_candidate",
        "house_first_prefs_by_polling_place",
        "polling_places",
    ]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_aec_discovery_rows_are_safe_and_skip_the_title_line() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(_tables())
    assert rows["house_first_prefs_by_candidate"][1:4] == ("read_csv", CANDIDATE_URL, None)
    assert rows["polling_places"][1:4] == ("read_csv", POLLING_PLACES_URL, None)
    for table_id in ("house_first_prefs_by_candidate", "polling_places"):
        assert json.loads(rows[table_id][4]) == {"skip": 1, "header": True}

    sql_row = rows["house_first_prefs_by_polling_place"]
    assert sql_row[1] == "sql"
    table_sql = sql_row[2]
    assert ";" not in table_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", table_sql.lower())) & BLOCKED_TOKENS
    assert "skip = 1, header = true" in table_sql
    for url in STATE_URLS:
        assert f"'{url}'" in table_sql
    # The nested table SQL must parse as a single SELECT.
    assert duckdb.connect().extract_statements(table_sql)[0].type.name == "SELECT"


def test_aec_validation_pairs_read_the_same_files_as_the_facade() -> None:
    expected_urls = {
        "house_first_prefs_by_candidate": [CANDIDATE_URL],
        "house_first_prefs_by_polling_place": STATE_URLS,
        "polling_places": [POLLING_PLACES_URL],
    }
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2025-05-03"
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "skip = 1, header = true" in validation["direct_sql"]
        for url in expected_urls[table_id]:
            assert f"'{url}'" in validation["direct_sql"]

    tables = _tables()
    for table_id in ("house_first_prefs_by_candidate", "polling_places"):
        for sql in (tables[table_id]["validations"][0]["direct_sql"], tables[table_id]["validations"][0]["odd_sql"]):
            assert "DivisionID = 318" in sql
    polling = tables["house_first_prefs_by_polling_place"]["validations"][0]
    for sql in (polling["direct_sql"], polling["odd_sql"]):
        assert "PollingPlaceID = 8761" in sql


def test_aec_warnings_cover_pinning_informal_rows_and_vote_types() -> None:
    tables = _tables()
    candidate = "\n".join(tables["house_first_prefs_by_candidate"]["warnings"]).casefold()
    assert "pinned to the 2025-05-03 federal election" in candidate
    assert "informal" in candidate
    assert "skip = 1" in candidate

    polling = "\n".join(tables["house_first_prefs_by_polling_place"]["warnings"]).casefold()
    assert "ordinary votes only" in polling
    assert "informal" in polling

    places = "\n".join(tables["polling_places"]["warnings"]).casefold()
    assert "null latitude/longitude" in places
