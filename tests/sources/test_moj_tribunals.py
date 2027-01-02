from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "moj.tribunals"
NAMESPACE = "odd.moj_tribunals.latest"
TABLES = ["receipts_disposals", "immigration_asylum_by_venue", "employment_by_jurisdiction"]
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/tribunals-statistics"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/tribunals-statistics-quarterly-{release}"
PAGE = "/government/statistics/tribunals-statistics-quarterly-"
ZIP_URL = "https://example.test/media/abc/CSVs.zip"
# Headers as published: footnote numbers in the names, spaces around some of them.
NATIONAL_CSV = (
    "year,quarter,revised (1),tribunal (2),category, value \r\n"
    '2009/10,Q4 - Jan-Mar,final,Employment Tribunals,receipts,"43,750"\r\n'
    "2026/27,Q2 Jul-Sep,provisional, Welfare of Animals ,disposals,-\r\n"
    "2026/27,Q2 Jul-Sep,provisional,VAT & Duties,disposals, .. \r\n"
    ",,,,,\r\n"
    '"1) Data is revised regularly as part of annual reconciliation.",,,,,\r\n'
    "- = Zero,,,,,\r\n"
    ".. Not available,,,,,\r\n"
)
VENUE_CSV = (
    'Year,Period ,Revised (8),Appeal Tier,"Venue (1,2,4,5,6,9)","Case Type (2,3)", Receipts  , Disposals ,% Determined,'
    "% Withdrawn,% Struck Out,% Invalid,% Remitted,% Online Removals,% of Disposals Other,% of Dual Lodgements,"
    " Determined at hearing / papers ,% Allowed, % Dismissed, Av. Time Rec to Disp (weeks) (7),Open Caseload (7)\r\n"
    "2018/19,QRT1,final,First Tier,Belfast,Asylum/Protection/Revocation of Protection,25,14,93%,7%,-,-,-,..,..,..,13,62%,38%,68,..\r\n"
    '2024/25,QRT3,final,First\xa0Tier,Taylor House,Total,"2,123","1,004",50%,45%,3%,1%,-,1%,-,-,502,~,~,37,"8,912"\r\n'
    ",,,,,,,,,,,,,,,,,,,,\r\n"
    '"1) Venue data is based on the main venue.",,,,,,,,,,,,,,,,,,,,\r\n'
    ",Taylor House,,,Inner London Crown Court,,,,,,,,,,,,,,,,\r\n"
    "~ Suppressed ,,,,,,,,,,,,,,,,,,,,\r\n"
)
EMPLOYMENT_CSV = (
    'financial year,quarter,final (10),tribunal,"jurisdiction (6,7,8)",category (5),"value (1,2,3,4,9)"\r\n'
    "2022/23,Q2 Jul-Sep,final,Employment,Unfair dismissal,receipts,7\r\n"
    "2026/27,Q2 Jul-Sep,provisional,Employment,Others,open caseload,-\r\n"
    ",,,,,,\r\n"
    "2) The rollout of single cases moving to the reform system has been conducted gradually.,,,,,,\r\n"
    "..,Not available,,,,,\r\n"
)
FILES = {
    "receipts_disposals": NATIONAL_CSV,
    "immigration_asylum_by_venue": VENUE_CSV,
    "employment_by_jurisdiction": EMPLOYMENT_CSV,
}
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


def _paths(tmp_path: Path) -> dict[str, str]:
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Main Tables", "url": "https://example.test/media/abc/Main_Tables.ods"},
        {"title": "Tribunal Statistics CSV Files", "url": ZIP_URL},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert [row[:2] for row in rows] == [(table, "sql") for table in TABLES]
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, names: dict[str, str]) -> list[tuple]:
    """Run the facade SQL on a folder that stands in for the ZIP."""
    archive = tmp_path / "archive"
    archive.mkdir(exist_ok=True)
    for table_id, text in FILES.items():
        (archive / names[table_id]).write_bytes(text.encode("latin-1"))
    path = _paths(tmp_path)[table]
    assert path.count(f"zip://{ZIP_URL}/") == 1
    result = duckdb.connect().execute(path.replace(f"zip://{ZIP_URL}/", f"{archive}/"))
    assert [column[0] for column in result.description] == list(_tables()[table]["columns_hint"])
    return sorted(result.fetchall(), key=str)


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert [area["code"] for area in source["geography"]] == ["GB"]
    for part in ("Ministry of Justice", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    for table in source["tables"]:
        assert table["rows_basis"] == "full"
        assert isinstance(table["rows_estimate"], int) and table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])


def test_validation_pairs_use_facades() -> None:
    assert list(_tables()) == TABLES
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert validation["source_release_floats"] is True
        # The ZIP address changes every quarter, so the control looks it up too.
        assert COLLECTION_URL in validation["direct_sql"]
        assert "encoding = 'latin-1'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release.
    slugs = ["october-to-december-2025", "july-to-september-2026", "april-to-june-2026", "january-to-march-2026"]
    pages = [f"{PAGE}{slug}" for slug in slugs]
    # Older pages have other names and other CSV files.
    pages += [
        "/government/statistics/tribunal-statistics-quarterly-april-to-june-2023",
        "/government/statistics/tribunals-and-gender-recognition-certificate-statistics-quarterly-october-to-december-2018",
        f"{PAGE}earlier-editions",
        "/government/statistics/employment-tribunal-and-employment-appeal-tribunal-statistics-gb",
    ]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("july-to-september-2026",)]
    assert release["pinned"]["duckdb_setting"] == "moj_tribunals_release"


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    source = _source()
    paths = _paths(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
    for path in paths.values():
        assert ";" not in path
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


# File names in the releases of 2026 Q3 and 2025 Q4.
@pytest.mark.parametrize(
    "names",
    [
        {
            "receipts_disposals": "Receipts and Disposals National.csv",
            "immigration_asylum_by_venue": "First Tier Immigration Asylum Venue Level.csv",
            "employment_by_jurisdiction": "Employment National Level CSV.csv",
        },
        {
            "receipts_disposals": "Receipts Disposals National.csv",
            "immigration_asylum_by_venue": "First Tier Immigration Asylum Venue  Level.csv",
            "employment_by_jurisdiction": "Employment National Level.csv",
        },
    ],
)
def test_each_table_reads_only_its_own_file(tmp_path: Path, names: dict[str, str]) -> None:
    # Footnote rows are dropped, '-' is 0, '..' and '~' are NULL, quarter labels become 'Q1' to 'Q4'.
    assert _read(tmp_path, "receipts_disposals", names) == [
        ("2009/10", "Q4", "final", "Employment Tribunals", "receipts", 43750),
        ("2026/27", "Q2", "provisional", "VAT & Duties", "disposals", None),
        ("2026/27", "Q2", "provisional", "Welfare of Animals", "disposals", 0),
    ]
    assert _read(tmp_path, "immigration_asylum_by_venue", names) == [
        ("2018/19", "Q1", "final", "Belfast", "Asylum/Protection/Revocation of Protection", 25, 14, 93.0, 7.0, 0.0, 0.0, 0.0, None, None, None, 13, 62.0, 38.0, 68.0, None),
        ("2024/25", "Q3", "final", "Taylor House", "Total", 2123, 1004, 50.0, 45.0, 3.0, 1.0, 0.0, 1.0, 0.0, 0.0, 502, None, None, 37.0, 8912),
    ]  # fmt: skip
    assert _read(tmp_path, "employment_by_jurisdiction", names) == [
        ("2022/23", "Q2", "final", "Unfair dismissal", "receipts", 7),
        ("2026/27", "Q2", "provisional", "Others", "open caseload", 0),
    ]


def test_warnings_cover_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = " ".join(table["warnings"])
        assert "NULL means not published, not zero" in warnings
        assert "SET VARIABLE moj_tribunals_release = 'july-to-september-2026'" in warnings
    for table_id in ("receipts_disposals", "employment_by_jurisdiction"):
        assert "Never add them. Always filter measure." in " ".join(tables[table_id]["warnings"])
    assert "financial_year '2026/27' with quarter 'Q2' means July to September 2026" in " ".join(tables["receipts_disposals"]["warnings"])
    assert "'Total' is the sum of the other types" in " ".join(tables["immigration_asylum_by_venue"]["warnings"])
    assert "Do not average them across rows" in " ".join(tables["immigration_asylum_by_venue"]["warnings"])
    assert "complaints, not cases" in " ".join(tables["employment_by_jurisdiction"]["warnings"])
