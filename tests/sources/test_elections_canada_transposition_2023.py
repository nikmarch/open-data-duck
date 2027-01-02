from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "elections_canada.transposition-2023"
NAMESPACE = "odd.elections_canada.transposition_2023"
DATASET = "https://open.canada.ca/data/dataset/08c4ffbc-c513-41a4-b741-d35b41b50c22/resource/"
TABLE_URLS = {
    "party_votes": DATASET + "0f8be6d9-d975-4022-b11f-8cd31e41c8f9/download/transposition_343_fed.csv",
    "riding_summary": DATASET + "7657696a-1dc4-44ed-a992-61c49ed76740/download/transposition_343_fed_summary.csv",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
PARTY_HEADER = "PROV_ID,PROV_NAME,FED_NUM,FED_FR,FED_EN,Political_Party_EN,Political_Party_FR,Transposed_Votes,Percent"
SUMMARY_HEADER = (
    "PROV_ID,PROV_NAME,FED_NUM,FED_FR,FED_EN,Transposed_Population,Registered_Electors,Transposed_Votes,"
    "Rejected_Ballots,Estimated_Turnout,Estimated_First_Place_EN,Estimated_First_Place_FR"
)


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


def _local(sql: str, url: str, path: Path) -> str:
    assert f"read_csv('{url}'" in sql
    return sql.replace(f"read_csv('{url}'", f"read_csv('{path}'")


def _write_fixtures(tmp_path: Path) -> tuple[Path, Path]:
    # Same shape as the Elections Canada files: UTF-8 BOM, CRLF, NA for absent
    # parties, percent strings, a Rejected_Ballots pseudo-party and a trailing
    # space on French names.
    party = tmp_path / "transposition_343_fed.csv"
    party.write_bytes(
        ("\ufeff" + "\r\n".join([
            PARTY_HEADER,
            "35,ON,35075,Oakville-Est ,Oakville East,Liberal Party of Canada,Parti libéral du Canada,22709,45.92%",
            "35,ON,35075,Oakville-Est ,Oakville East,Conservative Party of Canada,Parti conservateur du Canada,19376,39.18%",
            "35,ON,35075,Oakville-Est ,Oakville East,New Democratic Party,Nouveau Parti démocratique,4619,9.34%",
            "35,ON,35075,Oakville-Est ,Oakville East,People's Party of Canada,Parti populaire du Canada,1627,3.29%",
            "35,ON,35075,Oakville-Est ,Oakville East,Green Party of Canada,Le Parti Vert du Canada,806,1.63%",
            "35,ON,35075,Oakville-Est ,Oakville East,Bloc Québécois,Bloc Québécois,NA,NA",
            "35,ON,35075,Oakville-Est ,Oakville East,Rejected_Ballots,Rejected_Ballots,316,0.64%",
        ]) + "\r\n").encode("utf-8")
    )
    summary = tmp_path / "transposition_343_fed_summary.csv"
    summary.write_bytes(
        ("\ufeff" + "\r\n".join([
            SUMMARY_HEADER,
            "35,ON,35075,Oakville-Est ,Oakville East,108745,73701,49453,316,67.10%,Liberal Party of Canada,Parti libéral du Canada",
            "10,NL,10006,St. John's-Est ,St. John's East,84965,65070,37386,298,57.46%,Liberal Party of Canada,Parti libéral du Canada",
        ]) + "\r\n").encode("utf-8")
    )
    return party, summary


def test_transposition_2023_is_an_ogl_canada_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "CA"}]
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    assert "Open Government Licence – Canada" in source["attribution"]
    assert "Transposition of the Vote from the 44th General Election to the 2023 Representation Orders" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_URLS)

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"] == "https://open.canada.ca/data/en/dataset/08c4ffbc-c513-41a4-b741-d35b41b50c22"
    assert release["source_release"] == "2025-04-15"


def test_transposition_2023_discovery_sql_is_safe_and_aliases_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, discover_sql.rstrip().rstrip(";")) is False

    rows = _discovery_rows()
    assert list(rows) == list(TABLE_URLS)
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.connect().extract_statements(path)) == 1
        # The facade reads only its own https URL.
        assert check_source_sql(SOURCE_ID, path) is True
        assert f"read_csv('{TABLE_URLS[name]}'" in path
        # Every documented column is produced by the facade, and nothing else.
        assert _aliases(path) == list(_tables()[name]["columns_hint"])

    party = rows["party_votes"][2]
    assert "nullstr = 'NA'" in party
    assert "WHERE Political_Party_EN <> 'Rejected_Ballots'" in party
    assert "CAST(rtrim(Percent, '%') AS DOUBLE) AS vote_pct" in party

    summary = rows["riding_summary"][2]
    assert "nullstr" not in summary
    assert "Transposed_Votes - Rejected_Ballots AS valid_votes" in summary
    assert "CAST(rtrim(Estimated_Turnout, '%') AS DOUBLE) AS turnout_pct" in summary


def test_transposition_2023_facades_read_a_fixture_like_the_source(tmp_path: Path) -> None:
    rows = _discovery_rows()
    party_file, summary_file = _write_fixtures(tmp_path)
    con = duckdb.connect()

    party_sql = _local(rows["party_votes"][2], TABLE_URLS["party_votes"], party_file)
    described = {c[0]: c[1] for c in con.execute(f"DESCRIBE {party_sql}").fetchall()}
    assert described["riding_number"] == "BIGINT"
    assert described["votes"] == "BIGINT"
    assert described["vote_pct"] == "DOUBLE"
    party_rows = con.execute(
        f"SELECT province, riding_number, riding_name_en, riding_name_fr, party_en, votes, vote_pct "
        f"FROM ({party_sql}) ORDER BY votes DESC NULLS LAST"
    ).fetchall()
    # The Rejected_Ballots pseudo-party is filtered out, NA becomes NULL, names are trimmed.
    assert party_rows == [
        ("ON", 35075, "Oakville East", "Oakville-Est", "Liberal Party of Canada", 22709, 45.92),
        ("ON", 35075, "Oakville East", "Oakville-Est", "Conservative Party of Canada", 19376, 39.18),
        ("ON", 35075, "Oakville East", "Oakville-Est", "New Democratic Party", 4619, 9.34),
        ("ON", 35075, "Oakville East", "Oakville-Est", "People's Party of Canada", 1627, 3.29),
        ("ON", 35075, "Oakville East", "Oakville-Est", "Green Party of Canada", 806, 1.63),
        ("ON", 35075, "Oakville East", "Oakville-Est", "Bloc Québécois", None, None),
    ]

    summary_sql = _local(rows["riding_summary"][2], TABLE_URLS["riding_summary"], summary_file)
    described = {c[0]: c[1] for c in con.execute(f"DESCRIBE {summary_sql}").fetchall()}
    assert described["population"] == "BIGINT"
    assert described["valid_votes"] == "BIGINT"
    assert described["turnout_pct"] == "DOUBLE"
    assert con.execute(
        f"SELECT riding_number, riding_name_fr, population, registered_electors, ballots_cast, rejected_ballots, "
        f"valid_votes, turnout_pct, first_place_party_en FROM ({summary_sql}) ORDER BY riding_number"
    ).fetchall() == [
        (10006, "St. John's-Est", 84965, 65070, 37386, 298, 37088, 57.46, "Liberal Party of Canada"),
        (35075, "Oakville-Est", 108745, 73701, 49453, 316, 49137, 67.1, "Liberal Party of Canada"),
    ]
    # valid_votes equals the sum of party votes for the riding.
    assert con.execute(
        f"SELECT s.valid_votes = p.votes FROM ({summary_sql}) s "
        f"JOIN (SELECT riding_number, sum(votes) AS votes FROM ({party_sql}) GROUP BY 1) p USING (riding_number) "
        f"WHERE riding_number = 35075"
    ).fetchone() == (True,)


def test_transposition_2023_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, url in TABLE_URLS.items():
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert "estimates" in "\n".join(table["warnings"])
        assert "Smoke sample (2027-01-02" in "\n".join(table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "transposition_2023"
        assert validation["source_release"] == "2025-04-15"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert url in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert direct_sql.splitlines()[1] == odd_sql.splitlines()[2]
        assert direct_sql.split("\nGROUP BY ")[-1] == odd_sql.split("\nGROUP BY ")[-1]

    party = tables["party_votes"]
    assert party["rows_estimate"] == 8232
    party_warnings = "\n".join(party["warnings"])
    assert "votes is NULL, not 0" in party_warnings
    assert "Rejected ballots are not in this table" in party_warnings
    assert "vote_pct uses all transposed ballots including rejected ones" in party_warnings
    assert "WHERE Political_Party_EN <> 'Rejected_Ballots'" in party["validations"][0]["direct_sql"]
    assert "nullstr = 'NA'" in party["validations"][0]["direct_sql"]

    summary = tables["riding_summary"]
    assert summary["rows_estimate"] == 343
    summary_warnings = "\n".join(summary["warnings"])
    assert "ballots_cast includes rejected ballots" in summary_warnings
    assert "valid_votes" in summary["columns_hint"]
    assert "GROUP BY first_place_party_en" in summary["validations"][0]["odd_sql"]
