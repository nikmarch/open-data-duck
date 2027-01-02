from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "moj.legal-aid"
NAMESPACE = "odd.moj_legal_aid.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/legal-aid-statistics-data-files"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/legal-aid-statistics-{release}-data-files"
PAGE = "/government/statistics/legal-aid-statistics-"
CSV_URL = "https://example.test/media/abc123/legal-aid-statistics-main-data-jul-sep-2026.csv"
HEADER = (
    "fin_yr,fin_qtr,scheme,category,sub_cat1,sub_cat2,sub_cat3,sub_cat4,sub_cat5,sub_cat6,"
    "volume,value,solicitor,disbursement,counsel,opponent_amount,laa_portion\r\n"
)
# Rows as published: a Crime Higher row with a pound sign and a curly quote (Windows-1252),
# a yearly Crime Lower row with a label that ends in a space and no quarter, a civil row
# with every cost column, an application row with no cost, and an Overall Expenditure row
# in thousands of pounds.
MAIN_CSV = HEADER + (
    '2007-08,4,Crime Higher,ch - Litigator Graduated Fee Scheme,ch - Appeal,ch - Appeal Against Conviction,'
    '"ch - 6.5 - Under \xa330,000.",ch - Not interim (magistrates\u2019 court),N/A,N/A,2,819,-19,19,0,,\r\n'
    "2001-02,,Crime Lower,cl - Advice & Assistance on Appeals ,\"cl - Appeals, reviews and other courts\",cl - N/A,cl - N/A,cl - N/A,cl - N/A,cl - N/A,1695,323000,,,,,\r\n"
    "2020-21,3,Civil Representation,cr - Closed - cost met by opponent,cr/lh - Non-Family,cr/lh - Housing,cr - N/A,cr - NO FINAL HEARING,cr - Benefit to client,cr - Normal,85,1094689.7,74231.31,7034.86,21956.47,991467.06,103222.64\r\n"
    "2024-25,1,Civil Representation,cr - Applications,cr/lh - Family,cr/lh - Domestic violence,cr - N/A,cr - N/A,cr - N/A,cr - N/A,3120,,,,,,\r\n"
    "2024-25,,Overall Expenditure,oe - RDEL nominal terms,oe - Civil,N/A,N/A,N/A,N/A,N/A,0,1009782.797,,,,,\r\n"
)
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path(tmp_path: Path) -> str:
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Legal aid statistics England and Wales main data Jul to Sep 2026", "url": CSV_URL},
        {
            "title": "Legal aid statistics England and Wales detailed civil data Jul to Sep 2026",
            "url": "https://example.test/media/def456/legal-aid-statistics-detailed-civil-data-jul-sep-2026.zip",
        },
        {
            "title": "Civil legal aid provider contracts data Jul to Sep 2026",
            "url": "https://example.test/media/789abc/legal-aid-statistics-civil-provider-contracts-data-jul-sep-2026.csv",
        },
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert [row[:2] for row in rows] == [("main", "sql")]
    return rows[0][2]


def _read(tmp_path: Path) -> list[tuple]:
    """Run the facade SQL on a local copy of the CSV."""
    csv = tmp_path / "main.csv"
    csv.write_bytes(MAIN_CSV.encode("windows-1252"))
    path = _path(tmp_path)
    assert path.count(f"'{CSV_URL}'") == 1
    con = duckdb.connect()
    con.execute("INSTALL encodings; LOAD encodings;")
    result = con.execute(path.replace(f"'{CSV_URL}'", f"'{csv}'"))
    assert [column[0] for column in result.description] == list(_table()["columns_hint"])
    return sorted(result.fetchall(), key=str)


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Ministry of Justice", "Legal Aid Agency", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "encodings"]
    assert source["discovery"]["namespace"] == NAMESPACE
    table = _table()
    assert table["rows_basis"] == "full"
    assert isinstance(table["rows_estimate"], int) and table["rows_estimate"] > 0
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])


def test_validation_pair_uses_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["id"] == "main"
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.main"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The CSV address changes every quarter, so the control looks it up too.
    assert COLLECTION_URL in validation["direct_sql"]
    assert "encoding = 'windows-1252'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release.
    slugs = ["october-to-december-2025", "july-to-september-2026", "april-to-june-2026", "january-to-march-2026"]
    pages = [f"{PAGE}{slug}-data-files" for slug in slugs]
    # Bulletin pages and guides sit in the main collection, not here, but keep the regex strict.
    pages += [
        f"{PAGE}quarterly-july-to-september-2026",
        "/government/statistics/a-guide-to-legal-aid-statistics-in-england-and-wales",
        "/government/statistical-data-sets/legal-aid-management-information",
    ]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("july-to-september-2026",)]
    assert release["pinned"]["duckdb_setting"] == "moj_legal_aid_release"
    assert RELEASE_URL.replace("{release}", release["pinned"]["example"]).endswith("july-to-september-2026-data-files")


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    source = _source()
    path = _path(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
    assert ";" not in path
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], path):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_facade_reads_windows_1252_trims_labels_and_scales_overall_expenditure(tmp_path: Path) -> None:
    assert _read(tmp_path) == [
        ("2001-02", None, "Crime Lower", "cl - Advice & Assistance on Appeals", "cl - Appeals, reviews and other courts",
         "cl - N/A", "cl - N/A", "cl - N/A", "cl - N/A", "cl - N/A", 1695, 323000.0, None, None, None, None, None),
        ("2007-08", "Q4", "Crime Higher", "ch - Litigator Graduated Fee Scheme", "ch - Appeal", "ch - Appeal Against Conviction",
         "ch - 6.5 - Under \xa330,000.", "ch - Not interim (magistrates\u2019 court)", "N/A", "N/A", 2, 819.0, -19.0, 19.0, 0.0, None, None),
        ("2020-21", "Q3", "Civil Representation", "cr - Closed - cost met by opponent", "cr/lh - Non-Family", "cr/lh - Housing",
         "cr - N/A", "cr - NO FINAL HEARING", "cr - Benefit to client", "cr - Normal", 85, 1094689.7, 74231.31, 7034.86, 21956.47, 991467.06, 103222.64),
        ("2024-25", "Q1", "Civil Representation", "cr - Applications", "cr/lh - Family", "cr/lh - Domestic violence",
         "cr - N/A", "cr - N/A", "cr - N/A", "cr - N/A", 3120, None, None, None, None, None, None),
        ("2024-25", None, "Overall Expenditure", "oe - RDEL nominal terms", "oe - Civil", "N/A",
         "N/A", "N/A", "N/A", "N/A", 0, 1009782797.0, None, None, None, None, None),
    ]  # fmt: skip


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "Always filter scheme and category",
        "Never add categories together",
        "financial_year '2025-26' with quarter 'Q2' is July to September 2025",
        "quarter is NULL on 785 yearly rows",
        "Series start in different years",
        "scheme 'Overall Expenditure' holds yearly totals only",
        "ODD multiplies by 1,000",
        "NULL for applications, grants and exceptional case funding",
        "includes VAT",
        "Values can be negative",
        "SET VARIABLE moj_legal_aid_release = 'july-to-september-2026'",
    ):
        assert part in warnings
