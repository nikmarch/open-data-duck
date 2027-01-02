from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ontario.municipal-elections"
NAMESPACE = "odd.ontario_municipal_elections.latest"
DATASET = "https://data.ontario.ca/dataset/a5871234-ed52-4c79-af33-b205aee59fd3/resource/"
FILE_URLS = {
    ("municipalities", 2014): DATASET + "cc4d2cdd-d620-4a3c-b08f-a952fd1cd3c7/download/2014_municipal_election_-_municipal_data.csv",
    ("municipalities", 2018): DATASET + "ec61223c-0862-4d36-8020-59a588b7f797/download/2018_municipal_election_-_municipal_data_-_csv_for_release_-_2020-05-12.csv",
    ("municipalities", 2022): DATASET + "43aa0bb3-902b-4f19-8d55-8df940188746/download/2022_municipal_election_-_municipal_data.csv",
    ("winners", 2014): DATASET + "562a2b81-b4b0-41ee-97dc-33f10c400f61/download/2014_municipal_election_-_candidate_data.csv",
    ("winners", 2018): DATASET + "80304bc4-1ab9-443e-876a-9f79dcbd2c98/download/2018_municipal_election_-_candidate_data_-_csv_for_release_-_2020-05-12.csv",
    ("winners", 2022): DATASET + "7f408f5e-71c7-43fa-82bf-5eb8be77b9a7/download/2022_municipal_election_-_successful_candidate_data_as_of_voting_day.csv",
}  # fmt: skip
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

# Upstream headers, in the order the ministry publishes them. The 2014 and 2018
# candidate files break two header names over two lines inside quotes.
MUNI_2014_HEADER = (
    "MUNICIPALITY NAME,TOTAL NUMBER OF ELECTORS,NUMBER OF ELECTORS WHO VOTED,ADVANCED POLLS - ALTERNATE VOTING METHODS,"
    "ADVANCED POLLS - VOTE BY MAIL,ADVANCED POLLS - TELEPHONE VOTING,ADVANCED POLLS - INTERNET VOTING,"
    "ADVANCED POLLS - VOTING TABULATORS,ADVANCED POLLS - TOUCH SCREEN,ADVANCED POLLS - ACCESSIBLE METHODS,"
    "ADVANCED POLLS - OTHER,ADVANCED POLLS - OTHER DESCRIPTION,VOTING DAY - ALTERNATE VOTING METHODS,"
    "VOTING DAY - VOTE BY MAIL,VOTING DAY - TELEPHONE VOTING,VOTING DAY - INTERNET VOTING,VOTING DAY - VOTING TABULATORS,"
    "VOTING DAY - TOUCH SCREEN,VOTING DAY - ACCESSIBLE METHODS,VOTING DAY - OTHER,VOTING DAY - OTHER DESCRIPTION,"
    "NOMINATION PERIOD EXTENDED?,SEATS VACANT,QUESTION ON BALLOT,BALLOT QUESTION 1,QUESTION 1 - NUMBER OF YES VOTES,"
    "QUESTION 1 - NUMBER OF NO VOTES,QUESTION 1 - TOTAL BALLOTS CAST,QUESTION 1 - ELIGIBLE VOTERS,BALLOT QUESTION 2,"
    "QUESTION 2 - NUMBER OF YES VOTES,QUESTION 2 - NUMBER OF NO VOTES,QUESTION 2 - TOTAL BALLOTS CAST,"
    "QUESTION 2 - ELIGIBLE VOTERS,BALLOT QUESTION 3,QUESTION 3 - NUMBER OF YES VOTES,QUESTION 3 - NUMBER OF NO VOTES,"
    "QUESTION 3 - TOTAL BALLOTS CAST,QUESTION 3 - ELIGIBLE VOTERS,MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE,"
    "DEPUTY MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE,VICE DEPUTY MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE,"
    "REEVE - NUMBER OF CANDIDATES FOR THE OFFICE,DEPUTY REEVE - NUMBER OF CANDIDATES FOR THE OFFICE,"
    "COUNCILLOR - NUMBER OF CANDIDATES FOR THE OFFICE,REGIONAL CHAIR - NUMBER OF CANDIDATES FOR THE OFFICE,"
    "DISTRICT CHAIR - NUMBER OF CANDIDATES FOR THE OFFICE"
)
MUNI_2018_HEADER = (
    "MUNICIPALITY NAME,TOTAL NUMBER OF ELECTORS,NUMBER OF ELECTORS WHO VOTED,ADVANCED POLLS - ALTERNATE VOTING METHODS,"
    "ADVANCED POLLS - VOTE BY MAIL,ADVANCED POLLS - TELEPHONE VOTING,ADVANCED POLLS - INTERNET VOTING,"
    "ADVANCED POLLS - VOTING TABULATORS,ADVANCED POLLS - RANKED BALLOTS,ADVANCED POLLS - TOUCH SCREEN,"
    "ADVANCED POLLS - ACCESSIBLE METHODS,ADVANCED POLLS - OTHER,ADVANCED POLLS - OTHER DESCRIPTION,"
    "VOTING DAY - ALTERNATE VOTING METHODS,VOTING DAY - VOTE BY MAIL,VOTING DAY - TELEPHONE VOTING,"
    "VOTING DAY - INTERNET VOTING,VOTING DAY - VOTING TABULATORS,VOTING DAY - RANKED BALLOTS,VOTING DAY - TOUCH SCREEN,"
    "VOTING DAY - ACCESSIBLE METHODS,VOTING DAY - OTHER,VOTING DAY - OTHER DESCRIPTION,NOMINATION PERIOD EXTENDED?,"
    "SEATS VACANT,QUESTION ON BALLOT,BALLOT QUESTION 1,QUESTION 1 - NUMBER OF YES VOTES,QUESTION 1 - NUMBER OF NO VOTES,"
    "QUESTION 1 - TOTAL BALLOTS CAST,QUESTION 1 - ELIGIBLE VOTERS,BALLOT QUESTION 2,QUESTION 2 - NUMBER OF YES VOTES,"
    "QUESTION 2 - NUMBER OF NO VOTES,QUESTION 2 - TOTAL BALLOTS CAST,QUESTION 2 - ELIGIBLE VOTERS,THIRD PARTY ADVERTISERS,"
    "MAYOR - NUMBER OF CANDIDATES FOR EACH OFFICE,DEPUTY MAYOR - NUMBER OF CANDIDATES FOR EACH OFFICE,"
    "VICE DEPUTY MAYOR - NUMBER OF CANDIDATES FOR EACH OFFICE,REEVE - NUMBER OF CANDIDATES FOR EACH OFFICE,"
    "DEPUTY REEVE - NUMBER OF CANDIDATES FOR EACH OFFICE,COUNCILLOR - NUMBER OF CANDIDATES FOR EACH OFFICE,"
    "REGIONAL CHAIR - NUMBER OF CANDIDATES FOR EACH OFFICE,DISTRICT CHAIR - NUMBER OF CANDIDATES FOR EACH OFFICE"
)
MUNI_2022_HEADER = (
    "MUNICIPALITY,NUMBER_OF_ELECTORS,NUMBER_OF_ELECTORS_WHO_VOTED,TRADITIONAL_BALLOTS,VOTE_BY_MAIL,TELEPHONE_VOTING,"
    "INTERNET_VOTING,TOUCH_SCREEN,OTHER_VOTING_METHOD,METHOD_DESCRIPTION,ADVANCED_VOTE,POLLING_STATION,REGULAR,"
    "MUNICIPAL_OFFICE,INSTITUTION,RETIREMENT_HOME,OTHER_POLLING_STATION,STATION_DESCRIPTION,VOTE_COUNTING_EQUIPMENT,"
    "EQUIPMENT_DESCRIPTION,ACCESSIBLE_DEVICES,BRAILLE,MAGNIFIERS,PADDLES,SIP_AND_PUFF,OTHER_ACCESSIBLE_DEVICES,"
    "DEVICES_DESCRIPTION,NOMINATION_PERIOD_EXTENDED,SEATS_VACANT,THIRD_PARTY_ADVERTISERS,DIFFICULTY_FINDING_CAC_MEMBERS,"
    "CAC_SHARING,CAC_SHARING_MUNICIPALITIES,NON_MMAH_CANDIDATE_SESSIONS,ELECTION_MATERIALS_OTHER_LANGUAGE,OTHER_LANGUAGES,"
    "QUESTION_ON_BALLOT,BALLOT_QUESTION_1,Q1_YES_VOTES,Q1_NO_VOTES,Q1_TOTAL_BALLOTS_CAST,Q1_ELIGIBLE_VOTERS,"
    "MAYOR_CANDIDATES,DEPUTY_MAYOR_CANDIDATES,VICE_DEPUTY_MAYOR_CANDIDATES,REEVE_CANDIDATES,DEPUTY_REEVE_CANDIDATES,"
    "COUNCILLOR_CANDIDATES,2018_COUNCIL_SIZE,2022_COUNCIL_SIZE,2018_WARD_OR_AT-LARGE,2022_WARD_OR_AT-LARGE"
)
WIN_2014_HEADER = (
    'MUNICIPALITY NAME,NAME OF PERSON ELECTED - LAST NAME,NAME OF PERSON ELECTED - FIRST NAME,"NAME OF\nOFFICE",'
    "NUMBER OF VOTES CAST FOR THE CANDIDATE,NUMBER OF VOTES CAST FOR THE OFFICE,ELECTED or ACCLAIMED?,"
    "DID CANDIDATE SERVE ON 2010-2014 COUNCIL? (YES / NO)"
)
WIN_2018_HEADER = (
    'MUNICIPALITY NAME,NAME OF PERSON ELECTED - LAST NAME,NAME OF PERSON ELECTED - FIRST NAME,"NAME OF\nOFFICE",'
    "NUMBER OF VOTES CAST FOR THE CANDIDATE?,NUMBER OF VOTES CAST FOR THE OFFICE,ELECTED or ACCLAIMED?,"
    'DID CANDIDATE SERVE ON 2014-2018 COUNCIL? (YES / NO),"IS THIS OFFICE SUBJECT TO A RECOUNT\n(YES / NO)"'
)
WIN_2022_HEADER = (
    "MUNICIPALITY,LAST_NAME,FIRST_NAME,OFFICE_FILLED,VOTES_FOR_CANDIDATE,VOTES_FOR_OFFICE,ELECTED_OR_ACCLAIMED,"
    "COUNCIL_INCUMBENT,OFFICE_INCUMBENT,OFFICE_SUBJECT_TO_RECOUNT"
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


def _branches(sql: str) -> list[str]:
    branches = re.split(r"\n\s*UNION ALL\n\s*", sql)
    assert len(branches) == 3
    return branches


def _aliases(branch: str) -> list[str]:
    match = re.search(r"\n\s*FROM read_csv\(", branch)
    assert match is not None
    select_list = branch[: match.start()]
    return re.findall(r" AS ([a-z_]+)(?:,|$)", select_list, flags=re.MULTILINE)


def _local(sql: str, table: str, tmp_path: Path) -> str:
    for (table_id, year), url in FILE_URLS.items():
        if table_id == table:
            assert f"read_csv('{url}'" in sql
            sql = sql.replace(f"read_csv('{url}'", f"read_csv('{tmp_path / f'{table_id}_{year}.csv'}'")
    return sql


def _write(path: Path, header: str, rows: list[str], encoding: str, bom: bool = False) -> None:
    text = "\r\n".join([header, *rows]) + "\r\n"
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode(encoding))


def _header_names(header: str) -> list[str]:
    # Split a raw CSV header line into names; quoted names may hold commas or newlines.
    names, field, quoted = [], "", False
    for ch in header:
        if ch == '"':
            quoted = not quoted
        elif ch == "," and not quoted:
            names.append(field)
            field = ""
        else:
            field += ch
    names.append(field)
    return names


def _blank(header: str, filled: dict[str, str]) -> str:
    # One CSV row for the header, with the named cells filled and the rest empty.
    names = _header_names(header)
    assert not set(filled) - set(names), set(filled) - set(names)
    cells = []
    for name in names:
        value = filled.get(name, "")
        cells.append(f'"{value}"' if "," in value or "\n" in value else value)
    return ",".join(cells)


def _write_municipal_fixtures(tmp_path: Path) -> None:
    _write(tmp_path / "municipalities_2014.csv", MUNI_2014_HEADER, [
        _blank(MUNI_2014_HEADER, {
            "MUNICIPALITY NAME": "Kingston C", "TOTAL NUMBER OF ELECTORS": "90,719", "NUMBER OF ELECTORS WHO VOTED": "35,187",
            "ADVANCED POLLS - ALTERNATE VOTING METHODS": "YES", "ADVANCED POLLS - VOTE BY MAIL": "FALSE",
            "ADVANCED POLLS - TELEPHONE VOTING": "FALSE", "ADVANCED POLLS - INTERNET VOTING": "TRUE",
            "ADVANCED POLLS - VOTING TABULATORS": "TRUE", "ADVANCED POLLS - TOUCH SCREEN": "FALSE",
            "VOTING DAY - VOTE BY MAIL": "FALSE", "VOTING DAY - TELEPHONE VOTING": "FALSE",
            "VOTING DAY - INTERNET VOTING": "FALSE", "VOTING DAY - VOTING TABULATORS": "TRUE", "VOTING DAY - TOUCH SCREEN": "FALSE",
            "NOMINATION PERIOD EXTENDED?": "No", "SEATS VACANT": "NO", "QUESTION ON BALLOT": "YES",
            "BALLOT QUESTION 1": "Are you in favour of a casino being located in the City of Kingston?",
            "QUESTION 1 - NUMBER OF YES VOTES": "11,580", "QUESTION 1 - NUMBER OF NO VOTES": "23,607",
            "QUESTION 1 - TOTAL BALLOTS CAST": "35,187", "QUESTION 1 - ELIGIBLE VOTERS": "90,719",
            "MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE": "5", "DEPUTY MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE": "0",
            "VICE DEPUTY MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE": "0", "REEVE - NUMBER OF CANDIDATES FOR THE OFFICE": "0",
            "DEPUTY REEVE - NUMBER OF CANDIDATES FOR THE OFFICE": "0", "COUNCILLOR - NUMBER OF CANDIDATES FOR THE OFFICE": "41",
        }),
        # An upper tier: electors blank, question cells hold two spaces as in the file.
        _blank(MUNI_2014_HEADER, {
            "MUNICIPALITY NAME": "Frontenac Co", "ADVANCED POLLS - VOTE BY MAIL": "FALSE", "ADVANCED POLLS - TELEPHONE VOTING": "FALSE",
            "ADVANCED POLLS - INTERNET VOTING": "FALSE", "ADVANCED POLLS - VOTING TABULATORS": "FALSE", "ADVANCED POLLS - TOUCH SCREEN": "FALSE",
            "VOTING DAY - VOTE BY MAIL": "FALSE", "VOTING DAY - TELEPHONE VOTING": "FALSE", "VOTING DAY - INTERNET VOTING": "FALSE",
            "VOTING DAY - VOTING TABULATORS": "FALSE", "VOTING DAY - TOUCH SCREEN": "FALSE",
            "NOMINATION PERIOD EXTENDED?": "NO", "SEATS VACANT": "NO", "QUESTION ON BALLOT": "NO",
            "QUESTION 1 - NUMBER OF YES VOTES": "  ", "QUESTION 1 - NUMBER OF NO VOTES": "  ",
            "QUESTION 1 - TOTAL BALLOTS CAST": "  ", "QUESTION 1 - ELIGIBLE VOTERS": "  ",
            "MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE": "0", "DEPUTY MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE": "0",
            "VICE DEPUTY MAYOR - NUMBER OF CANDIDATES FOR THE OFFICE": "0", "REEVE - NUMBER OF CANDIDATES FOR THE OFFICE": "0",
            "DEPUTY REEVE - NUMBER OF CANDIDATES FOR THE OFFICE": "0", "COUNCILLOR - NUMBER OF CANDIDATES FOR THE OFFICE": "0",
        }),
    ], "utf-8")
    _write(tmp_path / "municipalities_2018.csv", MUNI_2018_HEADER, [
        _blank(MUNI_2018_HEADER, {
            "MUNICIPALITY NAME": "Kingston C", "TOTAL NUMBER OF ELECTORS": "83,608", "NUMBER OF ELECTORS WHO VOTED": "32,803",
            "ADVANCED POLLS - VOTE BY MAIL": "NO", "ADVANCED POLLS - TELEPHONE VOTING": "NO", "ADVANCED POLLS - INTERNET VOTING": "YES",
            "ADVANCED POLLS - VOTING TABULATORS": "YES", "ADVANCED POLLS - TOUCH SCREEN": "NO",
            "VOTING DAY - VOTE BY MAIL": "NO", "VOTING DAY - TELEPHONE VOTING": "NO", "VOTING DAY - INTERNET VOTING": "NO",
            "VOTING DAY - VOTING TABULATORS": "YES", "VOTING DAY - TOUCH SCREEN": "NO",
            "NOMINATION PERIOD EXTENDED?": "NO", "SEATS VACANT": "NO", "QUESTION ON BALLOT": "YES",
            "BALLOT QUESTION 1": "Are you in favour of using Ranked Ballot Voting to elect the Mayor and District Councillors in the City of Kingston?",
            "QUESTION 1 - NUMBER OF YES VOTES": "20,642", "QUESTION 1 - NUMBER OF NO VOTES": "12,161",
            "QUESTION 1 - TOTAL BALLOTS CAST": "32,803", "QUESTION 1 - ELIGIBLE VOTERS": "83,608", "THIRD PARTY ADVERTISERS": "2",
            "MAYOR - NUMBER OF CANDIDATES FOR EACH OFFICE": "4", "DEPUTY MAYOR - NUMBER OF CANDIDATES FOR EACH OFFICE": "0",
            "VICE DEPUTY MAYOR - NUMBER OF CANDIDATES FOR EACH OFFICE": "0", "REEVE - NUMBER OF CANDIDATES FOR EACH OFFICE": "0",
            "DEPUTY REEVE - NUMBER OF CANDIDATES FOR EACH OFFICE": "0", "COUNCILLOR - NUMBER OF CANDIDATES FOR EACH OFFICE": "38",
        }),
    ], "utf-8")
    _write(tmp_path / "municipalities_2022.csv", MUNI_2022_HEADER, [
        _blank(MUNI_2022_HEADER, {
            "MUNICIPALITY": "Toronto C", "NUMBER_OF_ELECTORS": "1893091", "NUMBER_OF_ELECTORS_WHO_VOTED": "563124",
            "TRADITIONAL_BALLOTS": "Yes", "VOTE_BY_MAIL": "No", "TELEPHONE_VOTING": "No", "INTERNET_VOTING": "No", "TOUCH_SCREEN": "Yes",
            "VOTE_COUNTING_EQUIPMENT": "Yes", "NOMINATION_PERIOD_EXTENDED": "No", "SEATS_VACANT": "No", "THIRD_PARTY_ADVERTISERS": "9",
            "QUESTION_ON_BALLOT": "No", "MAYOR_CANDIDATES": "31", "DEPUTY_MAYOR_CANDIDATES": "0", "VICE_DEPUTY_MAYOR_CANDIDATES": "0",
            "REEVE_CANDIDATES": "0", "DEPUTY_REEVE_CANDIDATES": "0", "COUNCILLOR_CANDIDATES": "175",
            "2018_COUNCIL_SIZE": "26", "2022_COUNCIL_SIZE": "26", "2018_WARD_OR_AT-LARGE": "Ward", "2022_WARD_OR_AT-LARGE": "Ward",
        }),
        _blank(MUNI_2022_HEADER, {
            "MUNICIPALITY": "Kingston C", "NUMBER_OF_ELECTORS": "93155", "NUMBER_OF_ELECTORS_WHO_VOTED": "30120",
            "TRADITIONAL_BALLOTS": "Yes", "VOTE_BY_MAIL": "No", "TELEPHONE_VOTING": "Yes", "INTERNET_VOTING": "Yes", "TOUCH_SCREEN": "No",
            "VOTE_COUNTING_EQUIPMENT": "Yes", "NOMINATION_PERIOD_EXTENDED": "No", "SEATS_VACANT": "No", "THIRD_PARTY_ADVERTISERS": "0",
            "QUESTION_ON_BALLOT": "No", "MAYOR_CANDIDATES": "3", "DEPUTY_MAYOR_CANDIDATES": "0", "VICE_DEPUTY_MAYOR_CANDIDATES": "0",
            "REEVE_CANDIDATES": "0", "DEPUTY_REEVE_CANDIDATES": "0", "COUNCILLOR_CANDIDATES": "35",
        }),
    ], "utf-8", bom=True)


def _write_winner_fixtures(tmp_path: Path) -> None:
    # 2014 and 2018: Latin-1, header over two or three lines, numbers with thousands separators,
    # ' -   ' for acclaimed seats, upper-tier rows with nothing but names.
    _write(tmp_path / "winners_2014.csv", WIN_2014_HEADER, [
        'Toronto C,TORY,JOHN,MAYOR,"395,124","981,053",ELECTED,NO',
        "Champlain Tp,SÉGUIN,MARC,LOCAL COUNCILLOR,530,\"1,215\",ELECTED,YES",
        "King Tp,PELLEGRINI,STEVE,MAYOR, -   , -   ,ACCLAIMED,YES",
        "Dufferin Co,WILLIAMS,JEREMY,LOCAL AND COUNTY COUNCILLOR,,,,NO",
    ], "latin-1")
    _write(tmp_path / "winners_2018.csv", WIN_2018_HEADER, [
        'Toronto C,Tory,John,MAYOR,"479,659","755,493",ELECTED,YES,NO',
        "Addington Highlands Tp,Hogg,Henry,REEVE,769,\"1,439\",ELECTED   ,yes,no",
        "Amaranth Tp,Aultman,Jane,Deputy Mayor, -   , -   ,ACCLAIMED,YES,NO",
        "Bruce Co,Twolan,Mitch,WARDEN,,,,YES,NO",
    ], "latin-1")
    _write(tmp_path / "winners_2022.csv", WIN_2022_HEADER, [
        "Toronto C,Tory,John,Mayor,342158,551890,Elected,Yes,Yes,No",
        "Adelaide-Metcalfe Tp,Clarke,Susan,Mayor,,,Acclaimed,Yes,No,No",
        "Clarence-Rockland C,Desjardins,Mario,Mayor,5170,9894,Elected,Yes,No,",
        "Blind River T,,,Vacant - Local Councillor,,,,,,",
    ], "latin-1")


def test_municipal_elections_is_an_ogl_ontario_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "state", "code": "CA-ON"}]
    assert source["license_url"] == "https://www.ontario.ca/page/open-government-licence-ontario"
    assert "Open Government Licence – Ontario" in source["attribution"]
    assert "Ministry of Municipal Affairs and Housing" in source["attribution"]
    assert "https://data.ontario.ca/dataset/municipal-election-results" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["municipalities", "winners"]

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"] == "https://data.ontario.ca/dataset/municipal-election-results"
    assert release["source_release"] == "2024-02-22"


def test_municipal_elections_discovery_sql_is_safe_and_stacks_three_years() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, discover_sql.rstrip().rstrip(";")) is False

    rows = _discovery_rows()
    assert list(rows) == ["municipalities", "winners"]
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.connect().extract_statements(path)) == 1
        # The facade reads only its own https URLs.
        assert check_source_sql(SOURCE_ID, path) is True
        branches = _branches(path)
        for branch, year in zip(branches, (2014, 2018, 2022)):
            assert branch.startswith(f"SELECT {year} AS election_year,")
            assert f"read_csv('{FILE_URLS[(name, year)]}'" in branch
            # Every documented column is produced by every year's branch, in order, and nothing else.
            assert _aliases(branch) == list(_tables()[name]["columns_hint"]), (name, year)

    municipalities = rows["municipalities"][2]
    assert municipalities.count("all_varchar = true") == 3
    assert "CAST(NULL AS BIGINT) AS third_party_advertisers" in _branches(municipalities)[0]
    assert '"THIRD PARTY ADVERTISERS"' in _branches(municipalities)[1]
    # 2014 and 2018 publish the method flags per advance poll and voting day; either makes the flag true.
    assert 'upper(trim("ADVANCED POLLS - INTERNET VOTING")) IN (\'YES\', \'TRUE\') OR upper(trim("VOTING DAY - INTERNET VOTING"))' in municipalities
    assert "upper(trim(VOTE_COUNTING_EQUIPMENT)) IN ('YES', 'TRUE') THEN true" in _branches(municipalities)[2]

    winners = rows["winners"][2]
    old_years = _branches(winners)[:2]
    for branch in old_years:
        assert "header = true, names = ['MUNICIPALITY', 'LAST_NAME', 'FIRST_NAME', 'OFFICE'" in branch
        assert "encoding = 'latin-1', all_varchar = true, strict_mode = false" in branch
        assert "nullif(nullif(trim(VOTES_FOR_CANDIDATE), ''), '-')" in branch
    assert "CAST(NULL AS BOOLEAN) AS recount" in old_years[0]
    assert "upper(trim(OFFICE_SUBJECT_TO_RECOUNT))" in old_years[1]
    assert "header = true, encoding = 'latin-1', all_varchar = true)" in _branches(winners)[2]
    assert "strict_mode" not in _branches(winners)[2]


def test_municipalities_facade_reads_fixtures_like_the_source(tmp_path: Path) -> None:
    _write_municipal_fixtures(tmp_path)
    sql = _local(_discovery_rows()["municipalities"][2], "municipalities", tmp_path)
    con = duckdb.connect()

    described = {c[0]: c[1] for c in con.execute(f"DESCRIBE {sql}").fetchall()}
    assert described["election_year"] == "INTEGER"
    assert described["electors"] == "BIGINT"
    assert described["turnout_pct"] == "DOUBLE"
    assert described["internet_voting"] == "BOOLEAN"
    assert described["question_yes_votes"] == "BIGINT"
    assert described["councillor_candidates"] == "BIGINT"

    rows = con.execute(
        f"SELECT election_year, municipality, electors, voted, turnout_pct, vote_by_mail, telephone_voting, internet_voting, "
        f"touch_screen, vote_tabulators, nomination_period_extended, question_on_ballot, ballot_question IS NOT NULL, "
        f"question_yes_votes, question_no_votes, third_party_advertisers, mayor_candidates, councillor_candidates "
        f"FROM ({sql}) ORDER BY election_year, municipality"
    ).fetchall()
    assert rows == [
        # thousands separators become integers, TRUE/FALSE and No become booleans, internet at the advance polls counts.
        (2014, "Frontenac Co", None, None, None, False, False, False, False, False, False, False, False, None, None, None, 0, 0),
        (2014, "Kingston C", 90719, 35187, 38.79, False, False, True, False, True, False, True, True, 11580, 23607, None, 5, 41),
        (2018, "Kingston C", 83608, 32803, 39.23, False, False, True, False, True, False, True, True, 20642, 12161, 2, 4, 38),
        (2022, "Kingston C", 93155, 30120, 32.33, False, True, True, False, True, False, False, False, None, None, 0, 3, 35),
        (2022, "Toronto C", 1893091, 563124, 29.75, False, False, False, True, True, False, False, False, None, None, 9, 31, 175),
    ]
    assert con.execute(f"SELECT ballot_question FROM ({sql}) WHERE election_year = 2014 AND municipality = 'Kingston C'").fetchone() == (
        "Are you in favour of a casino being located in the City of Kingston?",
    )


def test_winners_facade_reads_fixtures_like_the_source(tmp_path: Path) -> None:
    _write_winner_fixtures(tmp_path)
    sql = _local(_discovery_rows()["winners"][2], "winners", tmp_path)
    con = duckdb.connect()

    described = {c[0]: c[1] for c in con.execute(f"DESCRIBE {sql}").fetchall()}
    assert described["election_year"] == "INTEGER"
    assert described["votes"] == "BIGINT"
    assert described["office_votes"] == "BIGINT"
    assert described["council_incumbent"] == "BOOLEAN"
    assert described["recount"] == "BOOLEAN"

    rows = con.execute(
        f"SELECT election_year, municipality, last_name, first_name, office, votes, office_votes, result, "
        f"council_incumbent, office_incumbent, recount FROM ({sql}) ORDER BY election_year, municipality"
    ).fetchall()
    assert rows == [
        # Latin-1 accent decoded, ' -   ' and blanks become NULL, labels upper-cased and trimmed.
        (2014, "Champlain Tp", "SÉGUIN", "MARC", "LOCAL COUNCILLOR", 530, 1215, "ELECTED", True, None, None),
        (2014, "Dufferin Co", "WILLIAMS", "JEREMY", "LOCAL AND COUNTY COUNCILLOR", None, None, None, False, None, None),
        (2014, "King Tp", "PELLEGRINI", "STEVE", "MAYOR", None, None, "ACCLAIMED", True, None, None),
        (2014, "Toronto C", "TORY", "JOHN", "MAYOR", 395124, 981053, "ELECTED", False, None, None),
        (2018, "Addington Highlands Tp", "Hogg", "Henry", "REEVE", 769, 1439, "ELECTED", True, None, False),
        (2018, "Amaranth Tp", "Aultman", "Jane", "DEPUTY MAYOR", None, None, "ACCLAIMED", True, None, False),
        (2018, "Bruce Co", "Twolan", "Mitch", "WARDEN", None, None, None, True, None, False),
        (2018, "Toronto C", "Tory", "John", "MAYOR", 479659, 755493, "ELECTED", True, None, False),
        (2022, "Adelaide-Metcalfe Tp", "Clarke", "Susan", "MAYOR", None, None, "ACCLAIMED", True, False, False),
        (2022, "Blind River T", None, None, "VACANT - LOCAL COUNCILLOR", None, None, None, None, None, None),
        (2022, "Clarence-Rockland C", "Desjardins", "Mario", "MAYOR", 5170, 9894, "ELECTED", True, False, None),
        (2022, "Toronto C", "Tory", "John", "MAYOR", 342158, 551890, "ELECTED", True, True, False),
    ]


def test_municipal_elections_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"])[:2] == ["election_year", "municipality"]
        warnings = "\n".join(table["warnings"])
        assert "Winners only" in warnings
        assert "Smoke sample (2027-01-02" in warnings
        assert "Read cost: three CSV files" in warnings

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2024-02-22"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert FILE_URLS[(table_id, 2022)] in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "WHERE election_year = 2022" in odd_sql
        assert "read_" not in odd_sql
        # Both sides end with the same ORDER BY / LIMIT.
        assert direct_sql.splitlines()[-2:] == odd_sql.splitlines()[-2:]
        assert validation["order_by"] == [direct_sql.splitlines()[-2].removeprefix("ORDER BY ").split(", ")[0], "municipality"]

    municipalities = tables["municipalities"]
    assert municipalities["rows_estimate"] > 0
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", municipalities["rows_as_of"])
    assert "turnout_pct" in municipalities["columns_hint"]
    municipal_warnings = "\n".join(municipalities["warnings"])
    assert "electors and voted are NULL for the upper-tier" in municipal_warnings
    assert "'St Catharines C'" in municipal_warnings
    assert "advance polls and for voting day" in municipal_warnings
    assert "first question only" in municipal_warnings
    assert "INTERNET_VOTING AS internet_voting" in municipalities["validations"][0]["direct_sql"]
    assert "WHERE" not in municipalities["validations"][0]["direct_sql"]

    winners = tables["winners"]
    assert winners["rows_estimate"] > 0
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", winners["rows_as_of"])
    winner_warnings = "\n".join(winners["warnings"])
    assert "Acclaimed winners have votes and office_votes NULL" in winner_warnings
    assert "upper-tier counties, regions and districts" in winner_warnings
    assert "Results are as of voting day" in winner_warnings
    assert "Latin-1" in winner_warnings
    assert "WHERE OFFICE_FILLED = 'Mayor'" in winners["validations"][0]["direct_sql"]
    assert "encoding = 'latin-1'" in winners["validations"][0]["direct_sql"]
    assert "WHERE election_year = 2022 AND office = 'MAYOR'" in winners["validations"][0]["odd_sql"]
