from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


CONTENT_API = "https://www.gov.uk/api/content/government/statistical-data-sets/immigration-system-statistics-data-tables"
MEDIA_BASE = "https://assets.publishing.service.gov.uk/media/"
NAMESPACE = "odd.homeoffice_illegal_entry.latest"
RELEASE = "6afd7e47f24e0dfc46aa7f75/illegal-entry-routes-to-the-uk-dataset-sep-2026"
SHEETS = {
    "detected_arrivals": "Data_IER_D01",
    "small_boat_asylum_claims": "Data_IER_D02",
    "small_boat_asylum_decisions": "Data_IER_D03",
    "small_boat_nrm_referrals": "Data_IER_D04",
    "small_boat_nrm_outcomes": "Data_IER_D05",
}
COUNTS = {"detections", "arrivals", "outcomes"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "homeoffice.illegal-entry")


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", RELEASE)
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _facade_over(table_id: str, rows: list[dict[str, str | None]]) -> duckdb.DuckDBPyRelation:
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
            "ffffffffffffffffffffffff/illegal-entry-routes-to-the-uk-dataset-dec-2025.xlsx",
            f"{RELEASE}.xlsx",
            "eeeeeeeeeeeeeeeeeeeeeeee/illegal-entry-routes-to-the-uk-dataset-jun-2026.xlsx",
            "ffffffffffffffffffffffff/illegal-entry-routes-to-the-uk-summary-dec-2026-tables.ods",
        )
    )
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    offline_sql = resolve_sql.replace(f"read_text('{CONTENT_API}')", "(SELECT $content AS content)")
    assert offline_sql != resolve_sql
    assert duckdb.connect().execute(offline_sql, {"content": content}).fetchall() == [(RELEASE,)]


@pytest.mark.parametrize("table_id", SHEETS)
def test_facade_types_columns_and_drops_empty_sheet_rows(table_id: str) -> None:
    count_header = {"detected_arrivals": "Number of detections"}.get(
        table_id, "Arrivals" if "arrivals" in _tables()[table_id]["columns_hint"] else "Outcomes"
    )
    result = _facade_over(table_id, [{"Year": "2025", "Quarter": "2025 Q3", count_header: "1234"}, {}])

    assert result.columns == list(_tables()[table_id]["columns_hint"])
    types = dict(zip(result.columns, map(str, result.types)))
    for column, column_type in types.items():
        assert column_type == ("INTEGER" if column == "year" else "BIGINT" if column in COUNTS else "VARCHAR")
    [row] = result.fetchall()
    assert (row[0], row[1], row[-1]) == (2025, "2025 Q3", 1234)


def test_a_text_marker_in_a_count_fails_instead_of_becoming_null() -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over("detected_arrivals", [{"Year": "2025", "Number of detections": "z"}]).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    assert "Do not compare methods of entry directly" in warnings["detected_arrivals"]
    assert "Do not add the outcome groups together" in warnings["small_boat_nrm_outcomes"]
    assert "uasc <> 'Non-UASC'" in warnings["small_boat_asylum_decisions"]
    for table_id in SHEETS:
        assert f"SET VARIABLE homeoffice_illegal_entry_release = '{RELEASE}'" in warnings[table_id]
        if table_id != "detected_arrivals":
            assert "year and quarter are the arrival date" in warnings[table_id]
