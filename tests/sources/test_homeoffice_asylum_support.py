from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "homeoffice.asylum-support"
NAMESPACE = "odd.homeoffice_asylum_support.latest"
API_URL = (
    "https://www.gov.uk/api/content/government/statistical-data-sets/immigration-system-statistics-data-tables"
)
# Attachment titles as GOV.UK prints them, with near misses that must not match.
ATTACHMENTS = {
    "Asylum summary tables, year ending September 2026": "summary.ods",
    "Asylum seekers in receipt of Home Office support detailed datasets, year ending September 2026": "support.xlsx",
    "Applications for section 95 support detailed datasets, year ending December 2025": "section95.xlsx",
    "Asylum seekers in receipt of Home Office support by local authority detailed datasets, "
    "year ending September 2026": "authority.xlsx",
}
SHEETS = {
    "supported_by_nationality": ("support.xlsx", "Data_Asy_D09"),
    "supported_by_local_authority": ("authority.xlsx", "Data_Asy_D11"),
}
NATIONALITY_ROW = {
    "Date (as at...)": "30 Sep 2026",
    "Nationality": "Iran",
    "Region": "Middle East",
    "Support Type": "Section 95",
    "Accommodation Type": "Contingency Accommodation - Hotel",
    "UK Region / Nation": "London",
    "People": "1234",
}
AUTHORITY_ROW = {
    "Date (as at...)": "31 Dec 2022",
    "Support Type": "Section 95",
    "UK Region / Nation": "East Midlands",
    "Local Authority": "Derby",
    "LAD Code": "E06000015",
    "Accommodation Type": "Dispersal Accommodation",
    "People": "450",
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
    fixture = tmp_path / "content.json"
    attachments = [{"title": title, "url": f"https://example.test/{name}"} for title, name in ATTACHMENTS.items()]
    fixture.write_text(json.dumps({"title": "x", "details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(API_URL) == 1
    rows = duckdb.connect().execute(sql.replace(API_URL, str(fixture))).fetchall()
    assert len(rows) == len(SHEETS)
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _read(table_id: str, tmp_path: Path, upstream: dict[str, str]) -> dict:
    """Run the facade SQL on one upstream row plus an empty sheet row, as text like read_xlsx returns it."""
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    connection.execute(f"CREATE TABLE sheet ({columns})")
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"INSERT INTO sheet VALUES ({marks})", list(upstream.values()))
    connection.execute(f"INSERT INTO sheet VALUES ({marks})", [None] * len(upstream))
    sql, count = re.subn(r"read_xlsx\([^)]*\)", "sheet", _paths(tmp_path)[table_id])
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    [row] = result.fetchall()
    return dict(zip(names, row))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "demographics"]
    for part in ("Home Office", "Crown copyright", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == list(SHEETS)


def test_validation_pairs_use_facades() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        # The file URL changes every quarter, so the control looks it up too.
        assert API_URL in validation["direct_sql"]
        assert f"sheet = '{SHEETS[table_id][1]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_xlsx" not in validation["odd_sql"]


def test_discovery_finds_each_workbook_by_title(tmp_path: Path) -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _paths(tmp_path)
    for sql in (discover_sql, *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        # The native policy refuses this reader option in table SQL.
        assert "stop_at_empty" not in sql
    for table_id, (workbook, sheet) in SHEETS.items():
        assert (
            f"read_xlsx('https://example.test/{workbook}', sheet = '{sheet}', range = 'A2:G1048576', "
            "header = true, all_varchar = true)"
        ) in paths[table_id]


def test_nationality_row_is_typed(tmp_path: Path) -> None:
    row = _read("supported_by_nationality", tmp_path, NATIONALITY_ROW)
    assert list(row.values()) == [
        datetime.date(2026, 9, 30), "Iran", "Middle East", "Section 95", "Contingency Accommodation - Hotel",
        "London", 1234,
    ]  # fmt: skip
    row = _read("supported_by_nationality", tmp_path, {**NATIONALITY_ROW, "Nationality": "Trinidad And Tobago"})
    assert row["nationality"] == "Trinidad and Tobago"


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("East Of England", "East of England"),
        ("Yorkshire And The Humber", "Yorkshire and The Humber"),
        ("Scotland", "Scotland"),
    ],
)
def test_authority_labels_have_one_spelling(tmp_path: Path, printed: str, expected: str) -> None:
    upstream = {**AUTHORITY_ROW, "UK Region / Nation": printed, "Accommodation Type": "Subsistence only"}
    row = _read("supported_by_local_authority", tmp_path, upstream)
    assert row["uk_region"] == expected
    assert row["accommodation_type"] == "Subsistence Only"
    assert (row["as_of_date"], row["lad_code"], row["people"]) == (datetime.date(2022, 12, 31), "E06000015", 450)


@pytest.mark.parametrize("code", ["N/A", "N/A - Section 4 (pre-2018)"])
def test_missing_area_code_is_null_but_the_reason_stays(tmp_path: Path, code: str) -> None:
    row = _read("supported_by_local_authority", tmp_path, {**AUTHORITY_ROW, "Local Authority": code, "LAD Code": code})
    assert row["lad_code"] is None
    assert row["local_authority"] == code


def test_a_text_marker_in_a_count_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read("supported_by_nationality", tmp_path, {**NATIONALITY_ROW, "People": "z"})


def test_warnings_cover_pitfalls() -> None:
    for table in _tables().values():
        warnings = " ".join(table["warnings"])
        assert "Do not add dates together" in warnings
        assert "Both count the same people" in warnings
        assert "On 31 December 2023 all Section 98 people" in warnings
        assert "Do not compare support types across that date" in warnings
        assert "The hotel figures start in December 2022" in warnings
    assert "Group by lad_code, not by name" in " ".join(_tables()["supported_by_local_authority"]["warnings"])
