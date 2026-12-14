from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "uk_parliament.election_results"
NAMESPACE = "odd.uk_parliament_elections.latest"
CANDIDACIES_URL = "https://electionresults.parliament.uk/general-elections/6/candidacies.csv"
ELECTIONS_URL = "https://electionresults.parliament.uk/general-elections.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_uk_parliament_election_results_is_an_open_parliament_licence_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == (
        "https://www.parliament.uk/site-information/copyright-parliament/open-parliament-licence/"
    )
    assert "Open Parliament Licence v3.0" in source["attribution"]
    assert "House of Commons Library" in source["authority"]
    assert source["release"]["latest"]["url"] == CANDIDACIES_URL
    assert source["release"]["latest"]["source_release"] == "2024-07-04"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["general_election_candidacies", "general_elections"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_uk_parliament_discovery_rows_are_safe_and_pin_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == {"general_election_candidacies", "general_elections"}
    assert rows["general_election_candidacies"][1:4] == ("read_csv", CANDIDACIES_URL, None)
    assert rows["general_elections"][1:4] == ("read_csv", ELECTIONS_URL, None)

    candidacies = json.loads(rows["general_election_candidacies"][4])
    assert candidacies["header"] is True
    columns = candidacies["columns"]
    assert len(columns) == 53
    # snake_case names replace the publisher's spaced, BOM-prefixed headers.
    assert all(re.fullmatch(r"[a-z][a-z0-9_]*", name) for name in columns)
    assert columns["candidate_vote_count"] == "BIGINT"
    assert columns["candidate_vote_share"] == "DOUBLE"
    assert columns["candidate_vote_change"] == "DOUBLE"
    assert columns["general_election_is_notional"] == "BOOLEAN"
    assert columns["boundary_end_date"] == "DATE"
    assert columns["parliament_dissolved_on"] == "DATE"

    elections = json.loads(rows["general_elections"][4])
    assert elections["header"] is True
    assert len(elections["columns"]) == 10
    assert elections["columns"]["polling_date"] == "DATE"
    assert elections["columns"]["is_notional"] == "BOOLEAN"


def test_uk_parliament_validation_pairs_read_the_same_csv_as_the_facade() -> None:
    rows = _discovery_rows()
    expected = {
        "general_election_candidacies": (CANDIDACIES_URL, ["candidate_result_position"]),
        "general_elections": (ELECTIONS_URL, ["polling_date", "is_notional"]),
    }
    for table_id, table in _tables().items():
        url, order_by = expected[table_id]
        [validation] = table["validations"]
        columns = json.loads(rows[table_id][4])["columns"]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2024-07-04"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 10
        assert validation["order_by"] == order_by
        assert f"'{url}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for column, column_type in columns.items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]
        assert set(table["columns_hint"]) <= set(columns)

    candidacies = _tables()["general_election_candidacies"]["validations"][0]
    for sql in (candidacies["direct_sql"], candidacies["odd_sql"]):
        assert "constituency_geographic_code = 'W07000081'" in sql


def test_uk_parliament_warnings_cover_pinning_fractions_notional_and_personal_data() -> None:
    tables = _tables()
    candidacies = "\n".join(tables["general_election_candidacies"]["warnings"]).casefold()
    assert "pinned to the 2024-07-04 general election" in candidacies
    assert "fractions, not percentages" in candidacies
    assert "never sum" in candidacies
    assert "boundary reviews" in candidacies
    assert "personal data" in candidacies
    assert "by-elections are not in these files" in candidacies

    elections = "\n".join(tables["general_elections"]["warnings"]).casefold()
    assert "is_notional = false" in elections
    assert "surrogate keys" in elections
