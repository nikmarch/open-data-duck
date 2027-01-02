from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "moj.civil-justice"
NAMESPACE = "odd.moj_civil_justice.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/civil-justice-statistics-quarterly"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/civil-justice-statistics-quarterly-{release}"
PAGE = "/government/statistics/civil-justice-statistics-quarterly-"
ZIP_URL = "https://example.test/media/abc/Main_CSVs.zip"
TABLES = ["county_court_workload", "county_court_timeliness", "claim_progression", "judicial_reviews"]
# The workload file is Windows-1252 (the dash in the Welsh business centre is byte 0x96), but
# its pound signs are UTF-8 (0xC2 0xA3), so a Windows-1252 read shows them as 'Â£'.
WORKLOAD_CSV = (
    b"year,quarter,category,sub_category1,sub_category2,value,court_code,county_court\r\n"
    b"2023,4,01. Claim,01. Money claims,\"N04. \xc2\xa3500 < Amount claimed <= \xc2\xa31,000\",59,391,"
    b"CIVIL NATIONAL BUSINESS CENTRE (CNBC) \x96 WALES\r\n"
    b"2025,1,05. Hearing,\"02. Fast, Multi and Intermediate track trials\",01. Money claims,7,102,ABERYSTWYTH\r\n"
    b"1999,1,08. Repossessions of property by county court bailiff,01. Mortgage repossession,,2,,UNKNOWN\r\n"
)
TIMELINESS_CSV = (
    "year,quarter,category,sub_category1,value,court_code,county_court\n"
    "2017,1,01. Small Claim,01. Avg time issue to hearing (weeks),30.59714152,,NATIONAL\n"
    "2017,1,01. Small Claim,01. Avg time issue to hearing (weeks),21.75,102,ABERYSTWYTH\n"
)
PROGRESSION_CSV = (
    "year,quarter,category,sub_category1,stage,value\n"
    "2009,1,01. Money claims,01. £0 < Amount claimed <= £500,01. Claims,130022\n"
    "2009,1,01. Money claims,01. £0 < Amount claimed <= £500,02. Defences,9674\n"
)
JR_CSV = (
    '"Year","Quarter","Closed","CurrentRegion","Type2","Topic","Dept","PaperOral","permission","renewal","hearing",'
    '"permission_grouped","renewal_grouped","hearing_grouped","SubstantiveDecision","time_l_to_p","time_l_to_r",'
    '"time_l_to_h","time_l_to_c","TWM","UTIAC"\n'
    '2000,"Q1",1,"LONDON","Judicial Review - CIVIL:OTHER","Tax","HMRC","Paper",1,0,0,"Refused","Other","Other",NA,17,NA,NA,198,0,0\n'
    '2020,"Q1",1,"BIRMINGHAM","Judicial Review - CIVIL:OTHER","Town and Country Planning","LA","",1,1,1,"Refused","Granted",'
    '"Allowed","Allowed",89,251,400,946,0,0\n'
    '2026,"Q3",0,"UTIAC","Judicial Review - CIVIL:IA","Immigration Not Asylum","HO",NA,0,0,0,"Other","Other","Other",NA,NA,NA,NA,NA,NA,1\n'
)
SANKEY_CSV = "Year,Type,defence_stage,allocation_stage,hearing_stage,judgment_stage,value\n2015,06. Other non-money,No defence,No allocation,No hearing,No judgment,103360\n"
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("INSTALL encodings; LOAD encodings;")
    return con


def _paths(tmp_path: Path) -> dict[str, str]:
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Civil Justice Statistics Quarterly Tables", "url": "https://example.test/media/abc/tables.ods"},
        {"title": "Civil Justice and Judicial Review data (zip file)", "url": ZIP_URL},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert [row[:2] for row in rows] == [(name, "sql") for name in TABLES]
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, folder: str) -> list[tuple]:
    """Run the facade SQL on a folder that stands in for the ZIP."""
    archive = tmp_path / "archive" / folder
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "workload_csv.csv").write_bytes(WORKLOAD_CSV)
    for name, text in (
        ("timeliness_csv.csv", TIMELINESS_CSV),
        ("case_progression_csv.csv", PROGRESSION_CSV),
        ("JR_csv.csv", JR_CSV),
        ("sankey_published.csv", SANKEY_CSV),
    ):
        (archive / name).write_text(text, encoding="utf-8", newline="")
    path = _paths(tmp_path)[table]
    assert path.count(f"zip://{ZIP_URL}/**") == 1
    result = _connect().execute(path.replace(f"zip://{ZIP_URL}/**", f"{tmp_path / 'archive'}/**"))
    assert [column[0] for column in result.description] == list(_tables()[table]["columns_hint"])
    return sorted(result.fetchall(), key=repr)


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Ministry of Justice", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == [
        "httpfs",
        {"name": "zipfs", "repository": "community"},
        "encodings",
    ]
    assert source["discovery"]["namespace"] == NAMESPACE


def test_validation_pairs_use_facades() -> None:
    assert list(_tables()) == TABLES
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        # The ZIP address changes every quarter, so the control looks it up too.
        assert COLLECTION_URL in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release.
    slugs = ["october-to-december-2025", "july-to-september-2026", "april-to-june-2026", "july-to-september-2014"]
    pages = [f"{PAGE}{slug}" for slug in slugs]
    # Two real pages in the collection have other shapes and must be skipped.
    pages += [
        "/government/statistics/civil-justice-statistics-october-to-december-2018",
        f"{PAGE}january-to-march-2016-and-the-royal-courts-of-justice-2015",
    ]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("july-to-september-2026",)]
    assert release["pinned"]["duckdb_setting"] == "moj_civil_justice_release"


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    source = _source()
    paths = _paths(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
    for path in paths.values():
        assert ";" not in path
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


# Folder names in the 2026 Q3 and 2024 Q4 releases.
@pytest.mark.parametrize("folder", ["Main CSVs", "csvs"])
def test_workload_repairs_the_mixed_encoding(tmp_path: Path, folder: str) -> None:
    assert _read(tmp_path, "county_court_workload", folder) == sorted(
        [
            # The Windows-1252 dash survives and the UTF-8 pound signs are repaired.
            (
                2023, 4, "01. Claim", "01. Money claims", "N04. £500 < Amount claimed <= £1,000",
                "391", "CIVIL NATIONAL BUSINESS CENTRE (CNBC) \u2013 WALES", 59,
            ),
            # The quoted track name keeps its comma.
            (2025, 1, "05. Hearing", "02. Fast, Multi and Intermediate track trials", "01. Money claims", "102", "ABERYSTWYTH", 7),
            (1999, 1, "08. Repossessions of property by county court bailiff", "01. Mortgage repossession", None, None, "UNKNOWN", 2),
        ],  # fmt: skip
        key=repr,
    )


def test_each_table_reads_only_its_own_file(tmp_path: Path) -> None:
    assert _read(tmp_path, "county_court_timeliness", "Main CSVs") == sorted(
        [
            (2017, 1, "01. Small Claim", "01. Avg time issue to hearing (weeks)", None, "NATIONAL", 30.59714152),
            (2017, 1, "01. Small Claim", "01. Avg time issue to hearing (weeks)", "102", "ABERYSTWYTH", 21.75),
        ],
        key=repr,
    )
    assert _read(tmp_path, "claim_progression", "Main CSVs") == [
        (2009, 1, "01. Money claims", "01. £0 < Amount claimed <= £500", "01. Claims", 130022),
        (2009, 1, "01. Money claims", "01. £0 < Amount claimed <= £500", "02. Defences", 9674),
    ]


def test_judicial_reviews_turn_flags_into_booleans_and_na_into_null(tmp_path: Path) -> None:
    rows = _read(tmp_path, "judicial_reviews", "Main CSVs")
    assert rows == sorted(
        [
            (2000, 1, True, "LONDON", "Judicial Review - CIVIL:OTHER", "Tax", "HMRC", "Paper", True, False, False,
             "Refused", "Other", "Other", None, 17, None, None, 198, False, False),
            # An empty string is NULL too, as is 'NA'.
            (2020, 1, True, "BIRMINGHAM", "Judicial Review - CIVIL:OTHER", "Town and Country Planning", "LA", None,
             True, True, True, "Refused", "Granted", "Allowed", "Allowed", 89, 251, 400, 946, False, False),
            (2026, 3, False, "UTIAC", "Judicial Review - CIVIL:IA", "Immigration Not Asylum", "HO", None,
             False, False, False, "Other", "Other", "Other", None, None, None, None, None, None, True),
        ],  # fmt: skip
        key=repr,
    )


def test_warnings_cover_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        assert "SET VARIABLE moj_civil_justice_release = 'july-to-september-2026'" in " ".join(table["warnings"])
    workload = " ".join(tables["county_court_workload"]["warnings"])
    for part in ("Never add stages together", "There is no national row", "Civil National Business Centre", "moj.possession"):
        assert part in workload
    timeliness = " ".join(tables["county_court_timeliness"]["warnings"])
    for part in ("court = 'NATIONAL'", "Never average the courts", "Medians exist only from 2022"):
        assert part in timeliness
    progression = " ".join(tables["claim_progression"]["warnings"])
    assert "follows the claims issued in a quarter" in progression
    judicial = " ".join(tables["judicial_reviews"]["warnings"])
    for part in ("15,592 in 2013 to 4,065 in 2014", "Upper Tribunal", "Recent cases are still open", "not reliable before"):
        assert part in judicial
