from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "alberta.municipal-elections"
NAMESPACE = "odd.alberta_municipal_elections.latest"
DATASET = "https://open.alberta.ca/dataset/17946cf3-18ad-45be-bb93-600200c8b62f/resource/"
URL_2021 = DATASET + "8a96dc46-3997-4b8f-92d7-60c0a3e10413/download/2021-election-report.xlsx"
URL_2017 = DATASET + "6af6bec2-64a1-4c0b-b6c9-2df8756f425d/download/election-report-2017.xlsx"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
CANDIDATE_COLUMNS = [
    "election_year", "municipality_type", "municipality", "ward", "position", "first_name", "last_name",
    "gender", "incumbent", "acclaimed", "elected", "votes",
]
TURNOUT_COLUMNS = [
    "election_year", "election_type", "election_date", "nomination_close_date", "nomination_extended_date",
    "municipality_code", "municipality_type", "municipality", "council_positions", "eligible_voters",
    "actual_voters",
]
HEADERS_2021 = ["Status", "Municipality", "Ward", "Position", "First Name", "Last Name", "Incumbent", "Acclaimed", "Elected", "Votes"]
HEADERS_2017 = ["Municipality Type", "Municipality", "Ward", "Position", "Gender", "First Name", "Last Name", "Acclaimed", "Incumbent", "Elected", "Votes"]
HEADERS_DATA = [
    "ELEC_YEAR", "ELEC_CODE", "DT_ELECTION", "DT_NOM_CLOSE", "DT_NOM_EXT", "LG_CODE", "LG_STAT_CODE",
    "LG_LEGAL_NAME", "NUM_COUNCIL_POSITIONS", "NUM_ELIGIBLE_VOTERS", "NUM_ACTUAL_VOTERS",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _fixture_relation(con: duckdb.DuckDBPyConnection, name: str, headers: list[str], rows: list[tuple]) -> None:
    columns = ", ".join(f'"{header}" VARCHAR' for header in headers)
    con.execute(f"CREATE TABLE {name} ({columns})")
    for row in rows:
        con.execute(f"INSERT INTO {name} VALUES ({', '.join('?' for _ in headers)})", list(row))


def _over_fixtures(sql: str, replacements: dict[str, str]) -> str:
    """Swap each read_xlsx(...) call for a fixture table, keyed by the file URL in the call."""
    out = sql
    for url, table in replacements.items():
        pattern = re.compile(r"read_xlsx\('" + re.escape(url) + r"'[^)]*\)")
        out, replaced = pattern.subn(table, out)
        assert replaced == 1, (url, sql)
    assert "read_xlsx" not in out
    return out


def test_alberta_municipal_elections_is_an_ogl_alberta_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "state", "code": "CA-AB"}]
    assert source["license_url"] == "https://open.alberta.ca/licence"
    assert "Open Government Licence – Alberta" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    # open.alberta.ca answers HEAD and range requests, so no force_download.
    assert "force_download" not in source["discovery"]
    assert list(_tables()) == ["candidates", "turnout_2021"]

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"] == "https://open.alberta.ca/opendata/alberta-municipal-election-results"
    assert release["source_release"] == "2023-03-13"


def test_alberta_discovery_sql_is_safe_and_reads_the_two_workbooks() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, discover_sql.rstrip().rstrip(";")) is False

    rows = _discovery_rows()
    assert list(rows) == ["candidates", "turnout_2021"]
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.connect().extract_statements(path)) == 1
        assert check_source_sql(SOURCE_ID, path) is True

    candidates = rows["candidates"][2]
    assert f"read_xlsx('{URL_2021}', sheet = 'Table 1', range = 'A5:J3166', header = true, all_varchar = true)" in candidates
    assert f"read_xlsx('{URL_2017}', sheet = 'Table 1', range = 'A5:K3096', header = true, all_varchar = true)" in candidates
    assert candidates.count('WHERE "Municipality" IS NOT NULL') == 2
    assert candidates.count("UNION ALL") == 1
    # Acclaimed winners are Elected = N (or NULL) upstream; the facade folds them in.
    assert candidates.count("""coalesce("Elected" = 'Y', false) OR "Acclaimed" = 'Y'""") == 2
    assert 'CAST("Votes" AS BIGINT)' in candidates
    assert "CAST(NULL AS VARCHAR) AS gender" in candidates
    assert '"Gender",' in candidates

    turnout = rows["turnout_2021"][2]
    assert f"read_xlsx('{URL_2021}', sheet = '2021 Election Data', header = true, all_varchar = true)" in turnout
    assert URL_2017 not in turnout
    assert turnout.count("DATE '1899-12-30' + CAST(") == 3
    assert "WHEN 'RMUN' THEN 'Municipal District'" in turnout


def test_alberta_facades_read_fixtures_shaped_like_the_workbooks() -> None:
    rows = _discovery_rows()
    con = duckdb.connect()
    # Sheet 'Table 1' as DuckDB sees it with header = true over the stated range:
    # data rows, then a blank footer row and a note row with only the first cell.
    _fixture_relation(con, "t2021", HEADERS_2021, [
        ("City", "City of Calgary", None, "Mayor", "Jyoti", "Gondek", "N", "N", "Y", "176344"),
        ("City", "City of Calgary", None, "Mayor", "Jeromy", "Farkas", "N", "N", "N", "116698"),
        ("Improvement District", "Improvement District No. 04 (Waterton)", None, "Councillor", "Kenneth ", "Black", "Y", "N", "Y", "75"),
        ("Municipal District", "Cardston County", None, "Councillor", "Randy", "Bullock", "Y", "Y", "N", None),
        ("Municipal District", "Athabasca  County", "Division 4", "Councillor", "Brian", "Hall", "N", "N", "Y", "210"),
        (None, None, None, None, None, None, None, None, None, None),
        ("Source:  Information Services, Alberta Municipal Affairs", None, None, None, None, None, None, None, None, None),
    ])
    _fixture_relation(con, "t2017", HEADERS_2017, [
        ("City", "Calgary", None, "Mayor", "M", "Naheed", "Nenshi", "N", "Y", "Y", "199131"),
        ("City", "Calgary", None, "Mayor", "M", "Bill", "Smith", "N", "N", "N", "169587"),
        ("Village", "Cowley", None, "Councillor", "F", "Mary", "Kittlaus", "Y", "N", None, None),
        ("Municipal District", "Bighorn No. 8, M.D. Of", "1", "Councillor", "M", "Paul", "Ryan", "N", "Y", "Y", "250"),
        (None, None, None, None, None, None, None, None, None, None, None),
        ("Prepared by:  Information Services Unit, Alberta Municipal Affairs, November 6, 2017", None, None, None, None, None, None, None, None, None, None),
    ])
    _fixture_relation(con, "data2021", HEADERS_DATA, [
        ("2021", "GENR", "44487", "44459", None, "0046", "CITY", "City of Calgary", "15", "800000", "393090"),
        ("2021", "GENR", "44431", "44403", None, "0515", "IDST", "Improvement District No. 04 (Waterton)", "5", "203", "132"),
        ("2021", "GENR", "44487", "44459", "44464", "0118", "RMUN", "County of Forty Mile No. 8", "7", "2364", "951"),
        ("2021", "SVIL", "44380", "44352", None, "0355", "SVIL", "Summer Village of Birch Cove", "3", "45", "80"),
        ("2021", "SVIL", "44387", "44359", None, "0201", "SVIL", "Summer Village of Kapasiwin", "3", None, None),
    ])

    candidates_sql = _over_fixtures(rows["candidates"][2], {URL_2021: "t2021", URL_2017: "t2017"})
    described = con.execute(f"DESCRIBE {candidates_sql}").fetchall()
    assert [c[0] for c in described] == CANDIDATE_COLUMNS
    assert [c[0] for c in described] == list(_tables()["candidates"]["columns_hint"])
    types = dict((c[0], c[1]) for c in described)
    assert types["election_year"] == "INTEGER"
    assert types["votes"] == "BIGINT"
    assert {types[c] for c in ("incumbent", "acclaimed", "elected")} == {"BOOLEAN"}
    result = con.execute(
        f"SELECT election_year, municipality_type, municipality, ward, first_name, last_name, gender, "
        f"incumbent, acclaimed, elected, votes FROM ({candidates_sql}) ORDER BY election_year DESC, votes DESC NULLS LAST, last_name"
    ).fetchall()
    # Footer rows dropped, names trimmed and double spaces collapsed, Y/N to booleans,
    # acclaimed folded into elected (also where Elected is NULL), 2021 gender NULL.
    assert result == [
        (2021, "City", "City of Calgary", None, "Jyoti", "Gondek", None, False, False, True, 176344),
        (2021, "City", "City of Calgary", None, "Jeromy", "Farkas", None, False, False, False, 116698),
        (2021, "Municipal District", "Athabasca County", "Division 4", "Brian", "Hall", None, False, False, True, 210),
        (2021, "Improvement District", "Improvement District No. 04 (Waterton)", None, "Kenneth", "Black", None, True, False, True, 75),
        (2021, "Municipal District", "Cardston County", None, "Randy", "Bullock", None, True, True, True, None),
        (2017, "City", "Calgary", None, "Naheed", "Nenshi", "M", True, False, True, 199131),
        (2017, "City", "Calgary", None, "Bill", "Smith", "M", False, False, False, 169587),
        (2017, "Municipal District", "Bighorn No. 8, M.D. Of", "1", "Paul", "Ryan", "M", True, False, True, 250),
        (2017, "Village", "Cowley", None, "Mary", "Kittlaus", "F", False, True, True, None),
    ]

    turnout_sql = _over_fixtures(rows["turnout_2021"][2], {URL_2021: "data2021"})
    described = con.execute(f"DESCRIBE {turnout_sql}").fetchall()
    assert [c[0] for c in described] == TURNOUT_COLUMNS
    assert [c[0] for c in described] == list(_tables()["turnout_2021"]["columns_hint"])
    types = dict((c[0], c[1]) for c in described)
    assert {types[c] for c in ("election_date", "nomination_close_date", "nomination_extended_date")} == {"DATE"}
    assert types["municipality_code"] == "VARCHAR"
    assert types["eligible_voters"] == "BIGINT"
    result = con.execute(
        f"SELECT election_year, election_type, election_date::VARCHAR, nomination_close_date::VARCHAR, "
        f"nomination_extended_date::VARCHAR, municipality_code, municipality_type, municipality, council_positions, "
        f"eligible_voters, actual_voters FROM ({turnout_sql}) ORDER BY municipality_code"
    ).fetchall()
    assert result == [
        (2021, "general", "2021-10-18", "2021-09-20", None, "0046", "City", "City of Calgary", 15, 800000, 393090),
        (2021, "general", "2021-10-18", "2021-09-20", "2021-09-25", "0118", "Municipal District", "County of Forty Mile No. 8", 7, 2364, 951),
        (2021, "summer village", "2021-07-10", "2021-06-12", None, "0201", "Summer Village", "Summer Village of Kapasiwin", 3, None, None),
        (2021, "summer village", "2021-07-03", "2021-06-05", None, "0355", "Summer Village", "Summer Village of Birch Cove", 3, 45, 80),
        (2021, "general", "2021-08-23", "2021-07-26", None, "0515", "Improvement District", "Improvement District No. 04 (Waterton)", 5, 203, 132),
    ]


def test_alberta_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert "Smoke sample (2027-01-02" in "\n".join(table["warnings"])
        assert "Read cost" in "\n".join(table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2023-03-13"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert URL_2021 in direct_sql
        assert "LOAD excel" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "excel" not in odd_sql
        # Same select list and the same ORDER BY / LIMIT tail on both sides.
        assert direct_sql.splitlines()[2] == odd_sql.splitlines()[2]
        assert direct_sql.split("\nORDER BY ")[-1] == odd_sql.split("\nORDER BY ")[-1]

    candidates = tables["candidates"]
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "Municipality names differ between the years" in candidate_warnings
    assert "elected includes acclaimed winners" in candidate_warnings
    assert "no Mayor row" in candidate_warnings
    assert "gender is only available for 2017" in candidate_warnings
    assert candidates["ask_for"][0] == "election year (2017 or 2021)"
    assert "WHERE election_year = 2021 AND position = 'Mayor'" in candidates["validations"][0]["odd_sql"]
    assert """WHERE "Municipality" IS NOT NULL AND "Position" = 'Mayor'""" in candidates["validations"][0]["direct_sql"]
    assert "sheet = 'Table 1', range = 'A5:J3166'" in candidates["validations"][0]["direct_sql"]

    turnout = tables["turnout_2021"]
    turnout_warnings = "\n".join(turnout["warnings"])
    assert "Turnout is actual_voters / eligible_voters" in turnout_warnings
    assert "Only 2021 is covered" in turnout_warnings
    assert "WHERE municipality_type = 'City'" in turnout["validations"][0]["odd_sql"]
    assert """WHERE "LG_STAT_CODE" = 'CITY'""" in turnout["validations"][0]["direct_sql"]
    assert "sheet = '2021 Election Data'" in turnout["validations"][0]["direct_sql"]
