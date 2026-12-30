from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


CONTENT_API = "https://www.gov.uk/api/content/government/statistical-data-sets/immigration-system-statistics-data-tables"
MEDIA_BASE = "https://assets.publishing.service.gov.uk/media/"
NAMESPACE = "odd.homeoffice_immigration_detention.latest"
RELEASE = "6afd7e70de9fa70eb8b5700b/immigration-detention-datasets-sep-2026"
SHEETS = {
    "entering_detention": "Data_Det_D01",
    "in_detention": "Data_Det_D02",
    "leaving_detention": "Data_Det_D03",
}
COUNT_HEADERS = {
    "entering_detention": "Entering",
    "in_detention": "People",
    "leaving_detention": "Leaving",
}
TYPES = {"year": "INTEGER", "date": "DATE"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "homeoffice.immigration-detention")


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", RELEASE)
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _facade_over(table_id: str, rows: list[dict[str, str]]) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over fixture rows keyed by the publisher's headers."""
    sql, replaced = re.subn(r"read_xlsx\([^)]*\)", "fixture", _paths()[table_id])
    assert replaced == 1
    con = duckdb.connect()
    headers = re.findall(r'"([^"]+)"', sql.split("FROM fixture")[0])
    columns = ", ".join(f'"{header}" VARCHAR' for header in headers)
    con.execute(f"CREATE TABLE fixture ({columns})")
    for row in rows:
        con.execute(f"INSERT INTO fixture VALUES ({', '.join('?' for _ in headers)})", [row.get(h) for h in headers])
    return con.sql(sql)


def test_source_is_ogl_with_one_table_per_data_sheet() -> None:
    source = _source()
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    for part in ("Home Office", "Crown copyright", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True

    assert list(_tables()) == list(SHEETS)
    paths = _paths()
    for table_id, sheet in SHEETS.items():
        assert _tables()[table_id]["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"read_xlsx('{MEDIA_BASE}{RELEASE}.xlsx', sheet = '{sheet}', range = 'A2:" in paths[table_id]


def test_latest_is_the_newest_quarter_not_the_largest_media_id() -> None:
    content = " ".join(
        MEDIA_BASE + path
        for path in (
            "ffffffffffffffffffffffff/immigration-detention-datasets-dec-2025.xlsx",
            f"{RELEASE}.xlsx",
            "eeeeeeeeeeeeeeeeeeeeeeee/immigration-detention-datasets-jun-2026.xlsx",
            "ffffffffffffffffffffffff/immigration-detention-summary-dec-2026-tables.ods",
        )
    )
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    offline_sql = resolve_sql.replace(f"read_text('{CONTENT_API}')", "(SELECT $content AS content)")
    assert offline_sql != resolve_sql
    assert duckdb.connect().execute(offline_sql, {"content": content}).fetchall() == [(RELEASE,)]


@pytest.mark.parametrize("table_id", SHEETS)
def test_facade_types_columns_and_drops_empty_sheet_rows(table_id: str) -> None:
    filled = {"Year": "2025", "Date (as at…)": "46295", COUNT_HEADERS[table_id]: "1234"}
    result = _facade_over(table_id, [filled, {}])

    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        expected = "BIGINT" if column.startswith("people_") else TYPES.get(column, "VARCHAR")
        assert column_type == expected
    [row] = result.fetchall()
    # 46295 is the Excel serial number of the last day of 2026 Q3.
    assert row[0] == (datetime.date(2026, 9, 30) if table_id == "in_detention" else 2025)
    assert row[-1] == 1234


@pytest.mark.parametrize("table_id", SHEETS)
def test_a_text_marker_in_a_count_fails_instead_of_becoming_null(table_id: str) -> None:
    row = {"Year": "2025", "Date (as at…)": "46295", COUNT_HEADERS[table_id]: "z"}
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, [row]).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    assert "Do not add dates together" in warnings["in_detention"]
    assert "Length of detention is 'Not available' for all rows from 31 December 2022" in warnings["in_detention"]
    assert "Only the first place of detention is recorded" in warnings["entering_detention"]
    assert "Do not compare length_of_detention before and after July 2017" in warnings["leaving_detention"]
    for table_id in SHEETS:
        assert "Manston" in warnings[table_id]
        assert "provisional" in warnings[table_id]
        assert f"SET VARIABLE homeoffice_immigration_detention_release = '{RELEASE}'" in warnings[table_id]
