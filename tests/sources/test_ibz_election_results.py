from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "ibz.election-results"
NAMESPACE = "odd.ibz_election_results.latest"
AREAS_URL = "https://api.electionresults.belgium.be/election-level?PageSize=200000"
DETAILED_URL = "https://api.electionresults.belgium.be/election-level?Detailed=true&PageSize=200000"
AREAS_COLUMNS = [
    "election_type", "election_date", "election_id", "area_level", "area_id", "nis_code",
    "area_name_fr", "area_name_nl", "eligible_voters", "valid_votes", "blank_votes", "seats",
]  # fmt: skip
PARTY_COLUMNS = [
    "election_type", "election_date", "election_id", "area_level", "area_id", "nis_code",
    "area_name_fr", "area_name_nl", "list_id", "list_number", "party_id", "party", "language_group",
    "votes", "seats", "area_valid_votes",
]  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting",
}  # fmt: skip


def _labels(fr: str | None, nl: str | None, more: bool = False) -> list[dict]:
    labels = []
    if fr is not None:
        labels.append({"language": "French", "label": fr})
    if nl is not None:
        labels.append({"language": "Dutch", "label": nl})
    if more:
        labels += [{"language": "German", "label": nl}, {"language": "English", "label": nl}]
    return labels


# Rows as the API returns them: a 2024 country row (no seats, four languages, nisCode, list
# numbers and language groups, the E5 counts), a 2024 municipality row of voters abroad
# (0 registered voters), a 1894 country row (no nisCode, no blank votes, no list numbers,
# seats on the area), and a municipal row with a Dutch label only.
API_ROWS = [
    {
        "id": 251712, "electionId": 51207, "nrOfEligibleVoters": 8368029, "nrOfValidVotes": 6984906,
        "nrOfBlankVotes": 416577, "labels": _labels("Royaume", "Koninkrijk", more=True),
        "description": "Country", "electionType": "Chamber", "electionDate": "2024-06-09",
        "electionLists": [
            {"id": 1372539, "nrOfVotes": 1167061, "electionLevelId": 251712, "partyId": 303352,
             "partyLabel": "N-VA", "hasCandidateData": False, "nrOfSeats": 24, "color": "#FCB340",
             "listNumber": 10, "a_SeatsForList": 24, "b_BallotsWithListVote": 559293,
             "languageGroup": "Dutch"},
            {"id": 1372553, "nrOfVotes": 716934, "electionLevelId": 251712, "partyId": 303367,
             "partyLabel": "MR", "hasCandidateData": False, "nrOfSeats": 20, "color": "#154F99",
             "listNumber": 2, "languageGroup": "DutchFrench"},
        ],
        "nrOfSeats": None, "nrOfSubscribedVotersBB": 8114951, "nrOfTotalVotesE5": 86033, "nisCode": 0,
    },
    {
        "id": 251717, "electionId": 51207, "nrOfEligibleVoters": 0, "nrOfValidVotes": 11248,
        "nrOfBlankVotes": 396, "labels": _labels("Anvers (E5)", "Antwerpen (E5)", more=True),
        "description": "Municipality", "electionType": "Chamber", "electionDate": "2024-06-09",
        "electionLists": [
            {"id": 1372800, "nrOfVotes": 3000, "electionLevelId": 251717, "partyId": 303352,
             "partyLabel": "N-VA", "hasCandidateData": False, "nrOfSeats": None, "color": "#FCB340",
             "listNumber": 10, "languageGroup": "Dutch", "nisCode": 10998},
        ],
        "nrOfSeats": None, "nisCode": 10998,
    },
    {
        "id": 100001, "electionId": 40001, "nrOfEligibleVoters": 1354891, "nrOfValidVotes": 1852227,
        "nrOfBlankVotes": None, "labels": _labels("Le Royaume", "Het Rijk"),
        "description": "Country", "electionType": "Chamber", "electionDate": "1894-10-14",
        "electionLists": [
            {"id": 700001, "nrOfVotes": 926987, "electionLevelId": 100001, "partyId": 303441,
             "partyLabel": "Cath/Kath", "hasCandidateData": False, "nrOfSeats": 102},
        ],
        "nrOfSeats": 152,
    },
    {
        "id": 120001, "electionId": 42001, "nrOfEligibleVoters": 9000, "nrOfValidVotes": 8000,
        "nrOfBlankVotes": 100, "labels": _labels(None, "Haacht"),
        "description": "Municipality", "electionType": "Municipality", "electionDate": "2000-10-08",
        "electionLists": [],
        "nrOfSeats": 23,
    },
]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(sql).fetchall()
    assert [(name, reader) for name, reader, _path in rows] == [("areas", "sql"), ("party_results", "sql")]
    return {name: path for name, _reader, path in rows}


def _read(tmp_path: Path, table_id: str, url: str, rows: list[dict] | None = None) -> list[tuple]:
    """Run the facade SQL on a local copy of the API answer."""
    fixture = tmp_path / f"{table_id}.json"
    fixture.write_text(json.dumps(API_ROWS if rows is None else rows), encoding="utf-8")
    path = _paths()[table_id]
    assert path.count(f"'{url}'") == 1
    result = duckdb.connect().execute(path.replace(f"'{url}'", f"'{fixture}'"))
    assert [column[0] for column in result.description] == list(_tables()[table_id]["columns_hint"])
    return result.fetchall()


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "BE"}]
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    for part in ("FPS Interior", "Directorate of Elections", "CC0 1.0", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"].startswith("https://api.electionresults.belgium.be/election-level?")
    tables = _tables()
    assert list(tables) == ["areas", "party_results"]
    assert list(tables["areas"]["columns_hint"]) == AREAS_COLUMNS
    assert list(tables["party_results"]["columns_hint"]) == PARTY_COLUMNS
    for table in tables.values():
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["rows_basis"] == "full"
        assert isinstance(table["rows_estimate"], int) and table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(table["rows_as_of"]))


def test_validation_pairs_use_filtered_api_calls_and_the_facade() -> None:
    for table in _tables().values():
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["source_release_floats"] is True
        assert validation["limit"] == 5
        # The control asks the API for one election, one date and one area level.
        assert "Types=Chamber&ElectionDates=2024-06-09&Descriptions=" in validation["direct_sql"]
        assert "columns = {" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        for column in validation["order_by"]:
            assert column in table["columns_hint"]
    assert "Detailed=true" not in _tables()["areas"]["validations"][0]["direct_sql"]
    assert "Detailed=true" in _tables()["party_results"]["validations"][0]["direct_sql"]


def test_source_sql_is_allowed() -> None:
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(";") == 1
    paths = _paths()
    for text in (sql, *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", text.lower())) & BLOCKED_TOKENS
    for path in paths.values():
        assert ";" not in path
        assert "PageSize=200000" in path
    assert "Detailed=true" not in paths["areas"]
    assert "Detailed=true" in paths["party_results"]


def test_areas_facade_declares_types_and_picks_french_and_dutch_names(tmp_path: Path) -> None:
    import datetime as dt

    assert sorted(_read(tmp_path, "areas", AREAS_URL), key=str) == sorted([
        ("Chamber", dt.date(2024, 6, 9), 51207, "Country", 251712, 0, "Royaume", "Koninkrijk", 8368029, 6984906, 416577, None),
        ("Chamber", dt.date(2024, 6, 9), 51207, "Municipality", 251717, 10998, "Anvers (E5)", "Antwerpen (E5)", 0, 11248, 396, None),
        ("Chamber", dt.date(1894, 10, 14), 40001, "Country", 100001, None, "Le Royaume", "Het Rijk", 1354891, 1852227, None, 152),
        ("Municipality", dt.date(2000, 10, 8), 42001, "Municipality", 120001, None, None, "Haacht", 9000, 8000, 100, 23),
    ], key=str)  # fmt: skip


def test_party_results_facade_unnests_one_row_per_list(tmp_path: Path) -> None:
    import datetime as dt

    assert sorted(_read(tmp_path, "party_results", DETAILED_URL), key=str) == sorted([
        ("Chamber", dt.date(2024, 6, 9), 51207, "Country", 251712, 0, "Royaume", "Koninkrijk", 1372539, 10, 303352, "N-VA", "Dutch", 1167061, 24, 6984906),
        ("Chamber", dt.date(2024, 6, 9), 51207, "Country", 251712, 0, "Royaume", "Koninkrijk", 1372553, 2, 303367, "MR", "DutchFrench", 716934, 20, 6984906),
        ("Chamber", dt.date(2024, 6, 9), 51207, "Municipality", 251717, 10998, "Anvers (E5)", "Antwerpen (E5)", 1372800, 10, 303352, "N-VA", "Dutch", 3000, None, 11248),
        ("Chamber", dt.date(1894, 10, 14), 40001, "Country", 100001, None, "Le Royaume", "Het Rijk", 700001, None, 303441, "Cath/Kath", None, 926987, 102, 1852227),
    ], key=str)  # fmt: skip


def test_party_results_facade_keeps_its_columns_when_old_rows_lack_new_keys(tmp_path: Path) -> None:
    # Only the 1894 shape: no nisCode, listNumber or languageGroup anywhere in the file.
    rows = _read(tmp_path, "party_results", DETAILED_URL, rows=[API_ROWS[2]])
    assert len(rows) == 1
    assert rows[0][5] is None and rows[0][9] is None and rows[0][12] is None


def test_warnings_cover_pitfalls() -> None:
    tables = _tables()
    areas = " ".join(tables["areas"]["warnings"])
    for part in (
        "Always filter on one area_level",
        "eligible_voters = 0",
        "plural voting",
        "6,951,157",
        "6,984,906",
        "stop in 2000",
        "last elected directly in 2010",
        "nis_code is NULL for every election up to 2003",
        "CREATE TEMP TABLE first",
    ):
        assert part in areas
    party = " ".join(tables["party_results"]["warnings"])
    for part in (
        "Always filter on one area_level",
        "Seats are allocated at one level per election",
        "1894, 1919, 1925, 1939, 1954, 1965, 1968, 1974, 1978, 1995, 1999 and 2003",
        "141 of 186",
        "party_id is not unique within an area in 101 rows",
        "Party names change between elections",
        "/candidate?ListId=",
        "50 MB",
        "HTTP 403",
        "CREATE TEMP TABLE first",
    ):
        assert part in party
