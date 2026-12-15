from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "medsl.elections_2024"
NAMESPACE = "odd.medsl.x2024"
COMMIT = "df531089c78e6d0098db1a6bfb3849a066a06995"
BASE_URL = f"https://raw.githubusercontent.com/MEDSL/2024-elections-official/{COMMIT}/"
PATHS = {
    "president_state": f"{BASE_URL}2024-president-state.csv",
    "senate_county": f"{BASE_URL}2024-senate-county.csv",
    "precinct_returns": f"zip://{BASE_URL}individual_states/ak24.zip/ak24.csv",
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


def test_medsl_elections_2024_is_a_cc0_pinned_github_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert "doi:10.7910/DVN/XDJYKC" in source["license_url"]
    assert "CC0 1.0" in source["attribution"]
    assert "MIT Election Data" in source["authority"]
    assert source["release"]["latest"]["url"] == PATHS["president_state"]
    assert source["release"]["latest"]["source_release"] == "2024"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["president_state", "senate_county", "precinct_returns"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_medsl_discovery_rows_are_safe_and_pinned_to_one_commit() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    # Never read the moving main branch.
    assert "/main/" not in discover_sql
    assert discover_sql.count(COMMIT) == 3

    rows = _discovery_rows()
    assert set(rows) == set(PATHS)
    for table_id, path in PATHS.items():
        assert rows[table_id][1:4] == ("read_csv", path, None)

    president = json.loads(rows["president_state"][4])["columns"]
    assert len(president) == 17
    assert president["votes"] == "BIGINT"
    assert president["state_fips"] == "VARCHAR"
    assert president["unofficial"] == "BOOLEAN"
    assert president["version"] == "DATE"

    senate = json.loads(rows["senate_county"][4])["columns"]
    assert len(senate) == 19
    assert senate["county_fips"] == "VARCHAR"
    # The publisher mixes NA and several date formats in these two columns.
    assert senate["unofficial"] == "VARCHAR"
    assert senate["version"] == "VARCHAR"

    assert json.loads(rows["precinct_returns"][4]) == {"header": True, "all_varchar": True}


def test_medsl_validation_pairs_read_the_same_files_as_the_facade() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        [validation] = table["validations"]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "x2024"
        assert validation["source_release"] == "2024"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["votes DESC"]
        assert validation["limit"] == 4
        assert f"'{PATHS[table_id]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        options = json.loads(rows[table_id][4])
        for column, column_type in options.get("columns", {}).items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]

    precinct = _tables()["precinct_returns"]["validations"][0]
    assert "all_varchar = true" in precinct["direct_sql"]
    assert "INSTALL zipfs FROM community" in precinct["direct_sql"]
    for sql in (precinct["direct_sql"], precinct["odd_sql"]):
        assert "TRY_CAST(votes AS BIGINT)" in sql


def test_medsl_columns_hints_name_real_columns() -> None:
    rows = _discovery_rows()
    precinct_columns = {
        "precinct", "office", "party_detailed", "party_simplified", "mode", "votes", "county_name",
        "county_fips", "jurisdiction_name", "jurisdiction_fips", "candidate", "district", "dataverse",
        "year", "stage", "state", "special", "writein", "state_po", "state_fips", "state_cen",
        "state_ic", "date", "magnitude",
    }
    for table_id, table in _tables().items():
        options = json.loads(rows[table_id][4])
        columns = set(options["columns"]) if "columns" in options else precinct_columns
        assert set(table["columns_hint"]) <= columns, table_id


def test_medsl_warnings_cover_modes_suppression_names_and_pinning() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"]).casefold()
        assert COMMIT in warnings

    president = "\n".join(tables["president_state"]["warnings"]).casefold()
    assert "mode = 'total'" in president
    assert "never sum" in president

    senate = "\n".join(tables["senate_county"]["warnings"]).casefold()
    assert "varchar" in senate
    assert "county_fips is 'na'" in senate

    precinct = "\n".join(tables["precinct_returns"]["warnings"]).casefold()
    assert "fixed sample pinned to the alaska file" in precinct
    assert "try_cast" in precinct
    assert "'*'" in precinct
    assert "double-counts" in precinct
    assert "fictitious zero-vote rows" in precinct
    assert "undervotes" in precinct
