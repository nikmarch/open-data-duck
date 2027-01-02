from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "mhclg.vacant-dwellings"
NAMESPACE = "odd.mhclg_vacant_dwellings.latest"
PAGE_URL = "https://www.gov.uk/api/content/government/statistical-data-sets/live-tables-on-dwelling-stock-including-vacants"
ODS_URL = "https://example.test/media/abc/Live_Table_615.ods"
# Attachment titles as GOV.UK prints them, with siblings that must not match.
ATTACHMENTS = {
    "Table 125: dwelling stock estimates by local authority district": "https://example.test/LiveTable125.ods",
    "Table 612: local authority vacant dwellings, England, from 1980": "https://example.test/Live_Table_612.ods",
    "Table 615: vacant dwellings by local authority district: England, from 2004": ODS_URL,
}
LAYERS = {"All_vacants": "all_sheet", "All_long_term_vacants": "long_sheet"}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip
HEADER = ["Geography type", "ONS code", "Area", "01/11/2004", "01/10/2012"]
ENGLAND = ["Country", "E92000001", "England"]
DORSET = ["Non-metropolitan district", "E07000052", "West Dorset"]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discover(tmp_path: Path, attachments: dict[str, str] = ATTACHMENTS) -> list[tuple]:
    fixture = tmp_path / "page.json"
    rows = [{"title": title, "url": url} for title, url in attachments.items()]
    fixture.write_text(json.dumps({"details": {"attachments": rows}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(PAGE_URL) == 1
    return duckdb.connect().execute(sql.replace(PAGE_URL, str(fixture))).fetchall()


def _read(tmp_path: Path, all_rows: list[list], long_rows: list[list], where: str = "true") -> list[tuple]:
    """Run the facade SQL on tables that stand in for the two sheets, all text as GDAL reads them."""
    connection = duckdb.connect()
    [(_, _, path)] = _discover(tmp_path)
    for (layer, name), rows in zip(LAYERS.items(), (all_rows, long_rows), strict=True):
        width = len(rows[0])
        columns = ", ".join(f"Field{i} VARCHAR" for i in range(1, width + 1))
        connection.execute(f"CREATE TABLE {name} (OGC_FID BIGINT, {columns})")
        titles = [["All vacants: title", *[None] * (width - 1)], ["This worksheet contains one table.", *[None] * (width - 1)]]
        for index, row in enumerate(titles + rows, start=1):
            connection.execute(f"INSERT INTO {name} VALUES ({', '.join('?' * (width + 1))})", [index, *row])
        reader = f"st_read('/vsicurl/{ODS_URL}', layer = '{layer}')"
        assert path.count(reader) == 1
        path = path.replace(reader, name)
    result = connection.execute(f"SELECT * FROM ({path}) WHERE {where}")
    assert [column[0] for column in result.description] == list(_table()["columns_hint"])
    return sorted(result.fetchall(), key=lambda row: (row[1], row[3]))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG"]
    for part in ("Ministry of Housing, Communities and Local Government", "Live Table 615", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "spatial"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == PAGE_URL


def test_validation_pair_uses_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.vacant_dwellings"
    assert validation["compare"] == "exact"
    # The ODS address changes with each release, so the control looks it up too.
    assert PAGE_URL in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "st_read" not in validation["odd_sql"]


def test_discovery_picks_table_615_only(tmp_path: Path) -> None:
    [(name, reader, path)] = _discover(tmp_path)
    assert (name, reader) == ("vacant_dwellings", "sql")
    assert path.count(ODS_URL) == 2
    assert ";" not in path
    for sql in (_source()["discovery"]["discover_sql"], path):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        check_source_sql(SOURCE_ID, sql)
    assert _discover(tmp_path, {t: u for t, u in ATTACHMENTS.items() if u != ODS_URL}) == []


def test_facade_joins_both_measures_rounds_and_writes_not_available_as_null(tmp_path: Path) -> None:
    rows = _read(
        tmp_path,
        [HEADER, [*ENGLAND, "710935", "704356.577981651"], [*DORSET, "1102", "[x]"]],
        [HEADER, [*ENGLAND, "318642", "254058.577981651"], [*DORSET, "0", "[x]"]],
    )
    assert rows == [
        (*DORSET, date(2004, 11, 1), 2004, 1102, 0),
        (*DORSET, date(2012, 10, 1), 2012, None, None),
        (*ENGLAND, date(2004, 11, 1), 2004, 710935, 318642),
        (*ENGLAND, date(2012, 10, 1), 2012, 704357, 254059),
    ]


def test_a_new_year_column_appears_without_a_registry_change(tmp_path: Path) -> None:
    header = [*HEADER, "04/10/2027"]
    rows = _read(tmp_path, [header, [*ENGLAND, "1", "2", "30"]], [header, [*ENGLAND, "1", "1", "20"]], "year = 2027")
    assert rows == [(*ENGLAND, date(2027, 10, 4), 2027, 30, 20)]


def test_dates_come_from_each_sheets_own_header(tmp_path: Path) -> None:
    swapped = [*HEADER[:3], HEADER[4], HEADER[3]]
    rows = _read(tmp_path, [HEADER, [*ENGLAND, "10", "20"]], [swapped, [*ENGLAND, "2", "1"]])
    assert [row[4:] for row in rows] == [(2004, 10, 1), (2012, 20, 2)]


def test_user_filters_do_not_reach_the_header_row(tmp_path: Path) -> None:
    sheet = [HEADER, [*ENGLAND, "10", "20"], [*DORSET, "5", "[x]"]]
    rows = _read(tmp_path, sheet, sheet, "area_name = 'West Dorset' AND all_vacant > 1 AND year < 2010")
    assert rows == [(*DORSET, date(2004, 11, 1), 2004, 5, 5)]


def test_a_new_text_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, [HEADER, [*ENGLAND, "10", "[c]"]], [HEADER, [*ENGLAND, "1", "2"]])


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in ("795,752", "332,963", "area_code LIKE 'E0%'", "April 2013", "not zero", "E08000038", "E08000039", "Wandsworth", "not rates"):
        assert part in warnings
