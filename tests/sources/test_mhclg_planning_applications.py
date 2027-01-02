from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "mhclg.planning-applications"
NAMESPACE = "odd.mhclg_planning_applications.latest"
PAGE_URL = "https://www.gov.uk/api/content/government/statistical-data-sets/live-tables-on-planning-application-statistics"
URLS = {
    "decisions": "https://example.test/media/abc/PS2_data.csv",
    "applications": "https://example.test/media/def/PS1_data.csv",
}
# Attachment titles as GOV.UK prints them, with the siblings that must not match.
ATTACHMENTS = {
    "Reference table 2: PS2 – England totals: July to September 2026": "https://example.test/Reference_Table_2.ods",
    "District planning application statistics (PS2) - full dataset": URLS["decisions"],
    "District planning application statistics (PS1) - full dataset": URLS["applications"],
    "County level planning application statistics (CPS2) - full dataset": "https://example.test/CPS2_data.csv",
    "County level planning application statistics (CPS1) - full dataset": "https://example.test/CPS1_data.csv",
    "District planning application statistics (PS1) - last 4 quarters to 30 September 2026": "https://example.test/PS1_last.csv",
    "District planning application statistics (PS2) - last 4 quarters to 30 September 2026": "https://example.test/PS2_last.csv",
}
TITLE_LINES = {
    "decisions": ["District Planning Application Statistics (PS2)", "England, 1 April 1979 - 30 September 2026"],
    "applications": [
        "District Planning Application Statistics (PS1)",
        "England, 1 April 1996 - 30 September 2026",
        "The category shown as ‘Retail and sui generis to residential’ was redefined",
    ],
}
# A part of the published column names. Columns that the facade reads and a test does not name come from the SQL.
HEADERS = {
    "decisions": [
        "Total decisions; grand total (all)",
        "Total granted; grand total (all)",
        "Total refused; grand total (all)",
        "Total decisions in time; grand total (excluding PAs)",
        "Total decisions in time; grand total (PAs only)",
        "Total decisions; major dwellings (all)",
        "Total granted; (other) householder developments (all)",
    ],
    "applications": ["Application decisions delegated", "Applications given an extension of time"],
}
IDENTITY = {"Region": "South East", "LPANM": "Adur", "LPACD": "E07000223", "Quarter": "2026 Q3", "F_Year": "2026-27"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths(tmp_path: Path) -> dict[str, str]:
    fixture = tmp_path / "page.json"
    attachments = [{"title": title, "url": url} for title, url in ATTACHMENTS.items()]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(PAGE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(PAGE_URL, str(fixture))).fetchall()
    assert sorted(row[:2] for row in rows) == [("applications", "sql"), ("decisions", "sql")]
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, *rows: dict[str, str]) -> list[dict]:
    """Run the facade SQL on a small UTF-8 file with the published title lines and column names.

    Columns that a row does not give hold their position in the file, so a swapped column shows up.
    """
    path = _paths(tmp_path)[table]
    headers = [*IDENTITY, *HEADERS[table]]
    known = {re.sub(r"[^a-z0-9]+", "_", header.lower()).strip("_") for header in headers}
    headers += [name for name in dict.fromkeys(re.findall(r"nullif\((\w+), '\.\.'\)", path)) if name not in known]
    defaults = {header: str(position) for position, header in enumerate(headers)} | IDENTITY
    text = io.StringIO()
    writer = csv.writer(text)
    for line in TITLE_LINES[table]:
        writer.writerow([line] + [""] * (len(headers) - 1))
    writer.writerow(headers)
    for row in rows:
        assert set(row) <= set(headers)
        writer.writerow([(defaults | row)[header] for header in headers])
    file = tmp_path / f"{table}.csv"
    file.write_text(text.getvalue(), encoding="utf-8", newline="")
    # windows-1252 needs the encodings extension, which unit tests do not download.
    assert path.count("encoding = 'windows-1252'") == 1
    path = path.replace("encoding = 'windows-1252'", "encoding = 'utf-8'").replace(URLS[table], str(file))
    result = duckdb.connect().execute(path)
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table]["columns_hint"])
    return [dict(zip(columns, values, strict=True)) for values in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "encodings"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert classify_source(SOURCE_ID, source["categories"], load_plan().classify) == ("property-housing", "developed-national")


def test_validation_pairs_use_the_facades() -> None:
    assert list(_tables()) == ["decisions", "applications"]
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert validation["source_release_floats"] is True
        # The CSV address changes every release, so the control looks it up too.
        assert PAGE_URL in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    check_source_sql(SOURCE_ID, discover_sql)
    assert discover_sql.count(";") == 1
    for path in _paths(tmp_path).values():
        check_source_sql(SOURCE_ID, path)
        # The native check rejects any semicolon, and the published column names contain them.
        assert ";" not in path


def test_each_table_reads_its_own_district_file(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    for table, url in URLS.items():
        assert paths[table].count("https://") == 1
        assert f"'{url}', skip = {len(TITLE_LINES[table])}," in paths[table]


def test_decisions_columns_hold_the_named_figures(tmp_path: Path) -> None:
    [row] = _read(
        tmp_path,
        "decisions",
        {
            "Total decisions; grand total (all)": "100",
            "Total granted; grand total (all)": "90",
            "Total refused; grand total (all)": "10",
            "Total decisions in time; grand total (excluding PAs)": "55",
            "Total decisions in time; grand total (PAs only)": "35",
            "Total decisions; major dwellings (all)": "7",
            "Total granted; (other) householder developments (all)": "42",
        },
    )
    assert [row[key] for key in ("region", "planning_authority", "authority_code", "quarter", "financial_year")] == list(IDENTITY.values())
    assert (row["all_decided"], row["all_granted"], row["all_refused"]) == (100, 90, 10)
    assert (row["all_no_agreement_in_time"], row["all_agreement_in_time"]) == (55, 35)
    assert (row["major_dwellings_decided"], row["householder_granted"]) == (7, 42)


def test_published_markers_become_null(tmp_path: Path) -> None:
    [row] = _read(tmp_path, "decisions", {"LPACD": "-", "Total decisions; major dwellings (all)": ".."})
    assert [key for key, value in row.items() if value is None] == ["authority_code", "major_dwellings_decided"]


def test_other_text_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "decisions", {"Total decisions; grand total (all)": "n/a"})


def test_columns_are_null_before_they_were_collected(tmp_path: Path) -> None:
    quarters = ["1997 Q1", "1997 Q2", "2014 Q1", "2014 Q2"]
    figures = {"Application decisions delegated": "5", "Applications given an extension of time": "3"}
    rows = _read(tmp_path, "applications", *({"Quarter": quarter, **figures} for quarter in quarters))
    assert [(row["decided_by_officers"], row["extension_of_time"]) for row in rows] == [(None, None), (5, None), (5, None), (5, 3)]


def test_warnings_cover_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = " ".join(table["warnings"])
        for part in ("applications, not homes", "not a unique key", "always sum", "sent no return", "county matters"):
            assert part.lower() in warnings.lower()
    decisions = " ".join(tables["decisions"]["warnings"])
    assert "Never add a type to its group" in decisions
    assert "divide granted by granted + refused" in decisions
    assert "Prior approvals are separate" in " ".join(tables["applications"]["warnings"])
