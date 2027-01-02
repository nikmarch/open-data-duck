from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "elections_bc.provincial"
NAMESPACE = "odd.elections_bc.provincial"
BASE_URL = "https://catalogue.data.gov.bc.ca/dataset/"
TABLE_URLS = {
    "results_by_voting_area": BASE_URL
    + "44914a35-de9a-4830-ac48-870001ef8935/resource/fb40239e-b718-4a79-b18f-7a62139d9792/download/"
    + "provincial_voting_results_by_va.csv",
    "results_by_voting_place": BASE_URL
    + "44914a35-de9a-4830-ac48-870001ef8935/resource/4e7be8e3-0805-4f39-87f3-47c4c29e262d/download/"
    + "provincial_voting_results_by_voting_place.csv",
    "registered_voters": BASE_URL
    + "60bf8c02-1436-49fc-b350-f985618d6881/resource/c332d1dc-67aa-4a6a-883f-18a50751844d/download/"
    + "provincial_registered_voter_counts.csv",
    "turnout_by_age": BASE_URL
    + "6d9db663-8c30-43ec-922b-d541d22e634f/resource/646530d4-078c-4815-8452-c75639962bb4/download/"
    + "provincial_voter_participation_by_age_group.csv",
}
RESULTS_COLUMNS = {
    "EVENT_NAME": "VARCHAR", "EVENT_YEAR": "BIGINT", "ED_ABBREVIATION": "VARCHAR", "ED_NAME": "VARCHAR",
    "VA_CODE": "VARCHAR", "EDVA_CODE": "VARCHAR", "VOTING_LOCATION": "VARCHAR", "ADDRESS_STANDARD_ID": "BIGINT",
    "VOTING_OPPORTUNITY": "VARCHAR", "CANDIDATE": "VARCHAR", "ELECTED": "VARCHAR", "AFFILIATION": "VARCHAR",
    "VOTES_CONSIDERED": "BIGINT", "VOTE_CATEGORY": "VARCHAR", "COMBINED_INDICATOR": "VARCHAR",
    "RESULTS_REPORTED_UNDER": "VARCHAR",
}
VOTING_PLACE_COLUMNS = {"ID": "VARCHAR", **RESULTS_COLUMNS}
REGISTERED_COLUMNS = {
    "EVENT_NAME": "VARCHAR", "EVENT_YEAR": "BIGINT", "ED_ABBREVIATION": "VARCHAR", "ED_NAME": "VARCHAR",
    "VA_CODE": "VARCHAR", "VA_TYPE": "VARCHAR", "EDVA_CODE": "VARCHAR", "REGISTERED_VOTERS": "BIGINT",
    "EVENT_DATE_TEXT": "DATE",
}
TURNOUT_COLUMNS = [
    "EVENT_NAME", "EVENT_YEAR", "ED_ABBREVIATION", "ED_NAME", "AGE_GROUP", "PARTICIPATION", "REGISTERED_VOTERS",
    "EVENT_DATE_TEXT",
]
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


def _read_csv_sql(path: str, options: dict) -> str:
    named = [f"header = {str(options['header']).lower()}"]
    for option in ("encoding", "dateformat"):
        if option in options:
            named.append(f"{option} = '{options[option]}'")
    columns = ", ".join(f"'{name}': '{kind}'" for name, kind in options["columns"].items())
    return f"SELECT * FROM read_csv('{path}', {', '.join(named)}, columns = {{{columns}}})"


def _write_voting_area_fixture(path: Path) -> None:
    # Same shape as the Elections BC file: UTF-8 BOM on the header, CRLF, quoted
    # 'Surname, Given' names, a Latin-1 byte in one name, and the mix of plain
    # ('1') and suffixed ('059S') voting area codes that breaks INTEGER sniffing.
    header = ",".join(RESULTS_COLUMNS)
    rows = [
        "2013 General Election,2013,VNP,Vancouver-Point Grey,,,Jericho Hill Centre,4586359,Advance voting,"
        '"Raunet, Françoise",N,BC Green Party,44,Valid,N,',
        "2013 General Election,2013,VNP,Vancouver-Point Grey,1,VNP001,,,General voting,"
        '"Eby, David",Y,BC NDP,101,Valid,N,',
        "2013 General Election,2013,VNP,Vancouver-Point Grey,059S,VNP059S,,,General voting,"
        '"Eby, David",Y,BC NDP,0,Valid,Y,VNP059S',
        "2013 General Election,2013,VNP,Vancouver-Point Grey,1,VNP001,,,General voting,,,,3,Rejected,N,",
    ]
    path.write_bytes(b"\xef\xbb\xbf" + ("\r\n".join([header, *rows]) + "\r\n").encode("latin-1"))


def _write_registered_fixture(path: Path) -> None:
    header = ",".join(REGISTERED_COLUMNS)
    rows = [
        "2024 General Election,2024,VNP,Vancouver-Point Grey,1,Areal,VNP001,707,10/19/2024",
        "2024 General Election,2024,VNP,Vancouver-Point Grey,057S,Site-based,VNP057S,78,10/19/2024",
    ]
    path.write_bytes(b"\xef\xbb\xbf" + ("\r\n".join([header, *rows]) + "\r\n").encode("utf-8"))


def _write_turnout_fixture(path: Path) -> None:
    # The age-group file pads two header names and writes counts as ' 1,433 '.
    header = "EVENT_NAME,EVENT_YEAR,ED_ABBREVIATION,ED_NAME,AGE_GROUP, PARTICIPATION , REGISTERED_VOTERS ,EVENT_DATE_TEXT"
    rows = [
        '2005 General Election,2005,ABC,Abbotsford-Clayburn,18-24," 1,433 "," 2,788 ",5/17/2005',
        '2005 General Election,2005,ABC,Abbotsford-Clayburn,75+," 987 "," 1,204 ",5/17/2005',
    ]
    path.write_bytes(b"\xef\xbb\xbf" + ("\r\n".join([header, *rows]) + "\r\n").encode("utf-8"))


def test_elections_bc_provincial_is_an_elections_bc_open_data_licence_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "state", "code": "CA-BC"}]
    assert source["license_url"] == "https://www.elections.bc.ca/docs/EBC-Open-Data-Licence.pdf"
    # The licence's own attribution statement, verbatim.
    assert source["attribution"].startswith("Contains information licenced under the Elections BC Open Data Licence")
    assert "Elections BC" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_URLS)

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"] == "https://catalogue.data.gov.bc.ca/dataset/provincial-voting-results"
    assert release["source_release"] == "2025-11-25"


def test_elections_bc_provincial_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # The discovery query builds URLs and option strings from literals and reads no
    # file itself, so the policy accepts it and reports that it needs no network.
    assert check_source_sql(SOURCE_ID, discover_sql.rstrip().rstrip(";")) is False

    rows = _discovery_rows()
    assert list(rows) == list(TABLE_URLS)
    for table_id in ("results_by_voting_area", "results_by_voting_place", "registered_voters"):
        name, reader, path, layer, reader_options = rows[table_id]
        assert reader == "read_csv"
        assert path == TABLE_URLS[table_id]
        assert layer is None
        options = json.loads(reader_options)
        assert options["header"] is True
        assert options["columns"]["VA_CODE"] == "VARCHAR"

    area = json.loads(rows["results_by_voting_area"][4])
    assert area["encoding"] == "latin-1"
    assert area["columns"] == RESULTS_COLUMNS
    place = json.loads(rows["results_by_voting_place"][4])
    assert "encoding" not in place
    assert place["columns"] == VOTING_PLACE_COLUMNS
    registered = json.loads(rows["registered_voters"][4])
    assert registered["dateformat"] == "%m/%d/%Y"
    assert registered["columns"] == REGISTERED_COLUMNS

    # The age-group file is a source-controlled SQL reader: the table SQL passes the
    # same policy, reads only the catalogue URL, and casts the comma counts itself.
    name, reader, table_sql, layer, reader_options = rows["turnout_by_age"]
    assert (reader, layer, reader_options) == ("sql", None, None)
    assert check_source_sql(SOURCE_ID, table_sql) is True
    assert table_sql.count("read_csv(") == 1
    assert f"read_csv('{TABLE_URLS['turnout_by_age']}'" in table_sql
    assert "dateformat = '%m/%d/%Y'" in table_sql
    for column in ("PARTICIPATION", "REGISTERED_VOTERS"):
        assert f"replace(trim({column}), ',', '')::BIGINT AS {column}" in table_sql


def test_elections_bc_provincial_reader_options_decode_fixtures(tmp_path: Path) -> None:
    rows = _discovery_rows()
    con = duckdb.connect()

    area = tmp_path / "va.csv"
    _write_voting_area_fixture(area)
    sql = _read_csv_sql(area.as_posix(), json.loads(rows["results_by_voting_area"][4]))
    described = {c[0]: c[1] for c in con.execute(f"DESCRIBE {sql}").fetchall()}
    assert list(described) == list(RESULTS_COLUMNS)
    assert described["VA_CODE"] == "VARCHAR"
    assert described["VOTES_CONSIDERED"] == "BIGINT"
    assert con.execute(f"SELECT VA_CODE, EDVA_CODE FROM ({sql}) WHERE VA_CODE IS NOT NULL ORDER BY VA_CODE").fetchall() == [
        ("059S", "VNP059S"), ("1", "VNP001"), ("1", "VNP001"),
    ]
    assert con.execute(f"SELECT CANDIDATE, VOTING_LOCATION FROM ({sql}) WHERE VOTING_OPPORTUNITY = 'Advance voting'").fetchone() == (
        "Raunet, Françoise", "Jericho Hill Centre",
    )
    assert con.execute(
        f"SELECT CANDIDATE, ELECTED, AFFILIATION, VOTES_CONSIDERED FROM ({sql}) WHERE VOTE_CATEGORY = 'Rejected'"
    ).fetchall() == [(None, None, None, 3)]
    assert con.execute(
        f"SELECT sum(VOTES_CONSIDERED) FROM ({sql}) WHERE VOTE_CATEGORY = 'Valid' AND CANDIDATE = 'Eby, David'"
    ).fetchone() == (101,)
    assert con.execute(f"SELECT RESULTS_REPORTED_UNDER FROM ({sql}) WHERE COMBINED_INDICATOR = 'Y'").fetchall() == [("VNP059S",)]

    registered = tmp_path / "rv.csv"
    _write_registered_fixture(registered)
    sql = _read_csv_sql(registered.as_posix(), json.loads(rows["registered_voters"][4]))
    described = {c[0]: c[1] for c in con.execute(f"DESCRIBE {sql}").fetchall()}
    assert list(described) == list(REGISTERED_COLUMNS)
    assert described["EVENT_DATE_TEXT"] == "DATE"
    assert con.execute(f"SELECT VA_CODE, VA_TYPE, REGISTERED_VOTERS, EVENT_DATE_TEXT FROM ({sql}) ORDER BY VA_CODE").fetchall() == [
        ("057S", "Site-based", 78, date(2024, 10, 19)),
        ("1", "Areal", 707, date(2024, 10, 19)),
    ]

    turnout = tmp_path / "age.csv"
    _write_turnout_fixture(turnout)
    local_sql = rows["turnout_by_age"][2].replace(TABLE_URLS["turnout_by_age"], turnout.as_posix())
    described = {c[0]: c[1] for c in con.execute(f"DESCRIBE {local_sql}").fetchall()}
    assert list(described) == TURNOUT_COLUMNS
    assert described["PARTICIPATION"] == "BIGINT"
    assert described["REGISTERED_VOTERS"] == "BIGINT"
    assert con.execute(
        f"SELECT AGE_GROUP, PARTICIPATION, REGISTERED_VOTERS, EVENT_DATE_TEXT FROM ({local_sql}) ORDER BY AGE_GROUP"
    ).fetchall() == [
        ("18-24", 1433, 2788, date(2005, 5, 17)),
        ("75+", 987, 1204, date(2005, 5, 17)),
    ]
    assert con.execute(f"SELECT sum(PARTICIPATION), sum(REGISTERED_VOTERS) FROM ({local_sql})").fetchone() == (2420, 3992)


def test_elections_bc_provincial_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    expected_columns = {
        "results_by_voting_area": list(RESULTS_COLUMNS),
        "results_by_voting_place": list(VOTING_PLACE_COLUMNS),
        "registered_voters": list(REGISTERED_COLUMNS),
        "turnout_by_age": TURNOUT_COLUMNS,
    }
    for table_id, url in TABLE_URLS.items():
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        assert list(table["columns_hint"]) == expected_columns[table_id]
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample (2027-01-02" in warnings
        assert "Overlap - " in warnings

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "provincial"
        assert validation["source_release"] == "2025-11-25"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;\n")
        assert url in direct_sql
        assert "columns = {" in direct_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {ref}\n" in odd_sql
        assert "read_csv" not in odd_sql
        assert "catalogue.data.gov.bc.ca" not in odd_sql
        # Same select list and same tail (WHERE / GROUP BY / ORDER BY / LIMIT) on both sides.
        assert direct_sql.split("\n", 1)[1].split("\nFROM ")[0] == odd_sql.split("\n", 2)[2].split("\nFROM ")[0]
        assert direct_sql.split("\nWHERE ")[-1] == odd_sql.split("\nWHERE ")[-1]
        assert odd_sql.rstrip().endswith(f"LIMIT {validation['limit']};")

    for table_id in ("results_by_voting_area", "results_by_voting_place"):
        table = tables[table_id]
        warnings = "\n".join(table["warnings"])
        assert "VOTE_CATEGORY = 'Valid'" in warnings
        assert "VOTING_OPPORTUNITY" in warnings
        assert "VOTE_CATEGORY = 'Valid'" in table["validations"][0]["odd_sql"]
        assert "AFFILIATION IS NOT NULL" in table["validations"][0]["odd_sql"]
        assert "count(DISTINCT ED_NAME) FILTER (ELECTED = 'Y') AS seats" in table["validations"][0]["odd_sql"]

    area = tables["results_by_voting_area"]
    assert "encoding = 'latin-1'" in "\n".join(area["warnings"])
    assert "encoding = 'latin-1'" in area["validations"][0]["direct_sql"]
    assert "EVENT_NAME = '2020 General Election'" in area["validations"][0]["odd_sql"]

    place = tables["results_by_voting_place"]
    assert "encoding" not in place["validations"][0]["direct_sql"]
    assert "2024 Provincial General Election" in "\n".join(place["warnings"])
    assert "EVENT_NAME = '2024 Provincial General Election'" in place["validations"][0]["odd_sql"]

    registered = tables["registered_voters"]
    assert "EDVA_CODE" in "\n".join(registered["warnings"])
    assert "dateformat = '%m/%d/%Y'" in registered["validations"][0]["direct_sql"]
    assert "EVENT_NAME = '2024 General Election'" in registered["validations"][0]["odd_sql"]

    turnout = tables["turnout_by_age"]
    assert "thousands" in "\n".join(turnout["warnings"])
    assert "replace(trim(PARTICIPATION), ',', '')::BIGINT" in turnout["validations"][0]["direct_sql"]
    assert "sum(PARTICIPATION) / sum(REGISTERED_VOTERS)" in turnout["validations"][0]["odd_sql"]
    assert turnout["validations"][0]["limit"] == 7
