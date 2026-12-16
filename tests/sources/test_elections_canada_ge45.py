from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "elections_canada.ge45"
NAMESPACE = "odd.elections_canada.ge45"
BASE = "https://www.elections.ca/res/rep/off/ovrGE45/62/data_donnees/"
TABLE12_URL = f"{BASE}table_tableau12.csv"
POLLS_GLOB = f"zip://{BASE}pollresults_resultatsbureauCanada.zip/*.csv"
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


def _aliases(sql: str) -> list[str]:
    select_list = sql[: sql.index(" FROM read_csv(")]
    return re.findall(r" AS ([a-z_]+)(?:,|$)", select_list)


def test_ge45_is_an_ogl_canada_source_with_zipfs() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    assert "Open Government Licence – Canada" in source["attribution"]
    assert "Elections Canada, Official Voting Results, 45th General Election (2025)" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["candidate_results", "poll_results"]


def test_ge45_discovery_sql_is_safe_and_aliases_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == {"candidate_results", "poll_results"}
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.connect().extract_statements(path)) == 1
        # Every documented column is produced by the facade, and nothing else.
        assert _aliases(path) == list(_tables()[name]["columns_hint"])

    candidates = rows["candidate_results"][2]
    assert f"read_csv('{TABLE12_URL}'" in candidates

    polls = rows["poll_results"][2]
    assert f"read_csv('{POLLS_GLOB}'" in polls
    assert "union_by_name" not in polls
    assert 'trim("Polling Division Number/Numéro de section de vote") AS polling_division' in polls
    assert "'Polling Division Number/Numéro de section de vote': 'VARCHAR'" in polls


def test_ge45_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "ge45"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        odd_select = odd_sql[odd_sql.index("\nSELECT ") : odd_sql.index("\nFROM ")]
        assert odd_select in direct_sql
        assert odd_sql[odd_sql.index(f"FROM {ref}\n") + len(f"FROM {ref}") :] in direct_sql

    tables = _tables()
    assert TABLE12_URL in tables["candidate_results"]["validations"][0]["direct_sql"]
    assert POLLS_GLOB in tables["poll_results"]["validations"][0]["direct_sql"]


def test_ge45_warnings_cover_double_counting_and_read_cost() -> None:
    tables = _tables()
    candidate_warnings = "\n".join(tables["candidate_results"]["warnings"])
    assert "Party is not a separate column" in candidate_warnings

    poll_warnings = "\n".join(tables["poll_results"]["warnings"])
    assert "never sum them across candidates" in poll_warnings
    assert "combined_with" in poll_warnings
    assert "zipfs" in poll_warnings
