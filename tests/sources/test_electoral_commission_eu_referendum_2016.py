from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "electoral_commission.eu_referendum_2016"
NAMESPACE = "odd.electoral_commission.eu_referendum_2016"
REF = f"{NAMESPACE}.voting_areas"
CSV_URL = "https://www.electoralcommission.org.uk/sites/default/files/2019-07/EU-referendum-result-data.csv"
UPSTREAM_COLUMNS = [
    "id", "Region_Code", "Region", "Area_Code", "Area", "Electorate", "ExpectedBallots", "VerifiedBallotPapers",
    "Pct_Turnout", "Votes_Cast", "Valid_Votes", "Remain", "Leave", "Rejected_Ballots", "No_official_mark",
    "Voting_for_both_answers", "Writing_or_mark", "Unmarked_or_void", "Pct_Remain", "Pct_Leave", "Pct_Rejected",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_eu_referendum_is_an_ogl_keyless_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("The Electoral Commission (UK)")
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "© Electoral Commission and/or database right" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["voting_areas"]


def test_eu_referendum_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    ((name, reader, path),) = _discovery_rows()
    assert (name, reader) == ("voting_areas", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    assert f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)" in path


def test_eu_referendum_facade_renames_and_casts_offline() -> None:
    (_, _, path) = _discovery_rows()[0]
    values = (
        "'382', 'E12000009', 'South West', 'GI', 'Gibraltar', '24119', '20172', '20172', '83.64', '20172',"
        " '20145', '19322', '823', '27', '0', '8', '0', '19', '95.91', '4.09', '0.13'"
    )
    sample = f"(VALUES ({values})) AS t({', '.join(UPSTREAM_COLUMNS)})"
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()}
    hints = _source()["tables"][0]["columns_hint"]
    assert list(described) == list(hints)
    assert described["remain"] == "BIGINT"
    assert described["pct_leave"] == "DOUBLE"
    assert described["area_code"] == "VARCHAR"

    row = con.execute(
        f"SELECT area_code, region, electorate, remain, leave, rejected_ballots,"
        f" rejected_voting_for_both_answers + rejected_unmarked_or_void, pct_leave FROM ({local_sql})"
    ).fetchone()
    assert row == ("GI", "South West", 24119, 19322, 823, 27, 27, 4.09)


def test_eu_referendum_validation_pair_matches_table_ref() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_estimate"] == 382
    assert table["rows_basis"] == "full"

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "eu_referendum_2016"
    assert validation["source_release"] == "2016-06-24"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 3
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert f"read_csv('{CSV_URL}')" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    tail = lambda sql: sql[sql.index("ORDER BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_eu_referendum_warnings_cover_boundaries_and_gibraltar() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])
    assert "2016 local-authority boundaries" in warnings
    assert "Gibraltar" in warnings
    assert "uk_parliament.election_results" in warnings
