from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "mhclg.homelessness"
NAMESPACE = "odd.mhclg_homelessness.latest"
PAGE_URL = "https://www.gov.uk/api/content/government/statistical-data-sets/live-tables-on-homelessness"
SERIES_URL = "https://example.test/media/aaa/StatutoryHomelessness_EnglandTimeSeries_Apr-Jun2026_202606.ods"
COUNCIL_URL = "https://example.test/media/bbb/StatutoryHomelessness_Apr-Jun2026_DetailedLocalAuthorityData_202606.ods"
# Attachment titles as GOV.UK prints them, with the siblings that must not match.
ATTACHMENTS = {
    "Detailed local authority level tables: January to March 2026 (revised)": "https://example.test/202603.ods",
    'Statutory homelessness England level time series "live tables"': SERIES_URL,
    "Detailed local authority level tables: July to September 2025 (revised) - Accessible": "https://example.test/202509.ods",
    "Detailed local authority level tables: financial year 2024-25": "https://example.test/fy2024.ods",
    "Flows tables: 2020-21": "https://example.test/flows.ods",
    "Multiple Disadvantage Detailed Local Authority Data: January to March 2026": "https://example.test/mdis.ods",
    "Detailed local authority level tables: April to June 2026": COUNCIL_URL,
    "Temporary accommodation live tables: January to March 2018": "https://example.test/ta2018.xlsx",
}
TABLE_IDS = ["temporary_accommodation_quarterly", "temporary_accommodation_by_council", "assessments_by_council"]
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _discover(tmp_path: Path, attachments: dict[str, str] = ATTACHMENTS) -> dict[str, str]:
    fixture = tmp_path / "page.json"
    rows = [{"title": title, "url": url} for title, url in attachments.items()]
    fixture.write_text(json.dumps({"details": {"attachments": rows}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(PAGE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(PAGE_URL, str(fixture))).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table_id: str, layer: str, width: int, *rows: list) -> list[tuple]:
    """Run the facade SQL on a table that stands in for the st_read sheet: every cell text, as GDAL gives it."""
    connection = duckdb.connect()
    fields = ", ".join(f"Field{index} VARCHAR" for index in range(1, width + 1))
    connection.execute(f"CREATE TABLE sheet (OGC_FID BIGINT, {fields})")
    for index, row in enumerate(rows, start=1):
        connection.execute(f"INSERT INTO sheet VALUES ({', '.join('?' * (width + 1))})", [index, *row])
    path = _discover(tmp_path)[table_id]
    url = SERIES_URL if table_id == "temporary_accommodation_quarterly" else COUNCIL_URL
    reader = f"st_read('/vsicurl/{url}', layer = '{layer}')"
    assert path.count(reader) == 1
    result = connection.execute(path.replace(reader, "sheet"))
    assert [column[0] for column in result.description] == list(_table(table_id)["columns_hint"])
    return result.fetchall()


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing", "demographics"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG"]
    for part in ("Ministry of Housing, Communities and Local Government", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "spatial"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == PAGE_URL
    assert "pinned" not in source["release"]
    assert [table["id"] for table in source["tables"]] == TABLE_IDS


@pytest.mark.parametrize("table_id", TABLE_IDS)
def test_validation_pair_uses_the_facade(table_id: str) -> None:
    table = _table(table_id)
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The ODS addresses change every quarter, so the control looks them up too.
    assert PAGE_URL in validation["direct_sql"]
    layer = "A1" if table_id == "assessments_by_council" else "TA1"
    assert f"layer = '{layer}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "st_read" not in validation["odd_sql"]
    assert "spatial" not in validation["odd_sql"]
    assert validation["order_by"] == (["quarter_end"] if table_id == "temporary_accommodation_quarterly" else ["area_code"])


def test_discovery_picks_the_series_and_the_newest_council_file(tmp_path: Path) -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _discover(tmp_path)
    assert list(paths) == TABLE_IDS
    assert f"st_read('/vsicurl/{SERIES_URL}', layer = 'TA1')" in paths["temporary_accommodation_quarterly"]
    assert f"st_read('/vsicurl/{COUNCIL_URL}', layer = 'TA1')" in paths["temporary_accommodation_by_council"]
    assert f"st_read('/vsicurl/{COUNCIL_URL}', layer = 'A1')" in paths["assessments_by_council"]
    for table_id in TABLE_IDS[1:]:
        # The council sheets carry no date, so the quarter end comes from the file title.
        assert "DATE '2026-06-30' AS quarter_end" in paths[table_id]
    for sql in (discover_sql, *paths.values()):
        assert ";" not in sql or sql is discover_sql
        assert sql.count("/vsicurl/https://") <= 1
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        check_source_sql(SOURCE_ID, sql)


def test_discovery_takes_the_latest_quarter_whatever_the_order(tmp_path: Path) -> None:
    attachments = dict(ATTACHMENTS)
    attachments["Detailed local authority level tables: October to December 2026"] = "https://example.test/202612.ods"
    attachments["Detailed local authority level tables: July to September 2026 (revised)"] = "https://example.test/202609.ods"
    paths = _discover(tmp_path, attachments)
    assert "st_read('/vsicurl/https://example.test/202612.ods', layer = 'TA1')" in paths["temporary_accommodation_by_council"]
    assert "DATE '2026-12-31' AS quarter_end" in paths["assessments_by_council"]


def test_discovery_returns_only_the_series_without_a_council_file(tmp_path: Path) -> None:
    attachments = {t: u for t, u in ATTACHMENTS.items() if not t.startswith("Detailed local authority level tables")}
    assert list(_discover(tmp_path, attachments)) == ["temporary_accommodation_quarterly"]
    attachments = {t: u for t, u in ATTACHMENTS.items() if u != SERIES_URL}
    assert list(_discover(tmp_path, attachments)) == TABLE_IDS[1:]


def test_series_facade_keeps_data_rows_and_writes_markers_as_null(tmp_path: Path) -> None:
    blank = [None] * 22
    title = ["Table TA1 - Number of households by type of temporary accommodation", *blank]
    legend = ["Some shorthand is used in this table, [p] = provisional, [r] = revised, [z] = not applicable", *blank]
    header = ["Time period", "Time period code", "Data status", "Households in TA\n\nTotal", *["x"] * 19]
    old = ["1998-06-30T00:00:00", "199806", "[z]", "49390", "[z]", "[z]", "5380", *["[z]"] * 6, "9490", "[z]", "12960", "[z]", "14800", "[z]", "6760", "[z]", "5390", "[z]"]
    revised = ["2026-03-31T00:00:00", "202603", "[r]", "135530", "86440", "177540", "12230", "1900", "990", "40", "0", "51360", "35220", "6810", "3520", "26670", "19470", "33890", "23250", "4580", "3080", "3300", "1840"]
    newest = ["2026-06-30T00:00:00", "202606", "[p]", "136280", "86840", "178690", "11640", "1750", "920", "30", "0", "51920", "35420", "6710", "3400", "27760", "20290", "34180", "23230", "4070", "2740", "3790", "2000"]
    rows = _read(tmp_path, "temporary_accommodation_quarterly", "TA1", 23, title, legend, header, old, revised, newest)
    assert [row[:7] for row in rows] == [
        (date(1998, 6, 30), "199806", None, 49390, None, None, 5380),
        (date(2026, 3, 31), "202603", "revised", 135530, 86440, 177540, 12230),
        (date(2026, 6, 30), "202606", "provisional", 136280, 86840, 178690, 11640),
    ]
    assert rows[0][7:] == (None,) * 6 + (9490, None, 12960, None, 14800, None, 6760, None, 5390, None)
    assert rows[2][7:] == (1750, 920, 30, 0, 51920, 35420, 6710, 3400, 27760, 20290, 34180, 23230, 4070, 2740, 3790, 2000)


def test_council_facade_types_areas_and_drops_the_repeated_london_row(tmp_path: Path) -> None:
    blank = [None] * 23
    title = ["Table TA1 - Number of households by type of temporary accommodation provided, 30 June 2026", *blank]
    header = ["Organisation Identification Code", "Area Name", "Households in TA\n\nTotal", *["x"] * 21]
    england = ["E92000001", "ENGLAND", "136280", "24636.976", "5.5315872", "86840", "178690", "11640", *["10"] * 16]
    london = ["E12000007", "London", "76280", "3598.036", "21.2012887", "51300", "102070", "3370", *["10"] * 16]
    rest = ["[z]", "Rest of England", "60000", "21038.94", "2.8517873", "35530", "76620", "8270", *["10"] * 16]
    london_again = ["E12000007", "London", "76280", "3598.036", "21.2012887", "51300", "102070", "3370", *["10"] * 16]
    newham = ["E09000025", "Newham", "7774", "126.479", "61.4642631", "5620", "11248", "199", "[c]", "[c]", "[c]", "[c]", *["7"] * 12]
    missing = ["E06000023", "Bristol, City of", "[x]", "209.8", "[x]", "[x]", "[x]", "[x]", *["[x]"] * 16]
    rows = _read(tmp_path, "temporary_accommodation_by_council", "TA1", 24, title, header, england, london, rest, london_again, newham, missing)
    assert sorted(rows, key=lambda row: row[2]) == sorted(
        [
            (date(2026, 6, 30), "E92000001", "ENGLAND", "England", 136280, pytest.approx(24636.976), pytest.approx(5.5315872), 86840, 178690, 11640, *[10] * 16),
            (date(2026, 6, 30), "E12000007", "London", "Region", 76280, pytest.approx(3598.036), pytest.approx(21.2012887), 51300, 102070, 3370, *[10] * 16),
            (date(2026, 6, 30), None, "Rest of England", "Rest of England", 60000, pytest.approx(21038.94), pytest.approx(2.8517873), 35530, 76620, 8270, *[10] * 16),
            (date(2026, 6, 30), "E09000025", "Newham", "Council", 7774, pytest.approx(126.479), pytest.approx(61.4642631), 5620, 11248, 199, None, None, None, None, *[7] * 12),
            (date(2026, 6, 30), "E06000023", "Bristol, City of", "Council", None, pytest.approx(209.8), None, None, None, None, *[None] * 16),
        ],
        key=lambda row: row[2],
    )


def test_assessments_facade_types_the_columns(tmp_path: Path) -> None:
    blank = [None] * 12
    title = ["Table A1 - Number of households by initial assessment of homelessness circumstances and needs, April to June 2026", *blank]
    header = ["Organisation Identification Code", "Area Name", "Initial assessments\n\nTotal", *["x"] * 10]
    england = ["E92000001", "ENGLAND", "89260", "80600", "38750", "7220", "41850", "4260", "3780", "620", "24636.976", "1.57281686", "1.69864742"]
    basildon = ["E07000066", "Basildon", "[x]", "[x]", "[x]", "[x]", "[x]", "[x]", "[x]", "[x]", "79.4", "[x]", "[x]"]
    rows = _read(tmp_path, "assessments_by_council", "A1", 13, title, header, england, basildon)
    assert rows == [
        (date(2026, 6, 30), "E92000001", "ENGLAND", "England", 89260, 80600, 38750, 7220, 41850, 4260, 3780, 620, pytest.approx(24636.976), pytest.approx(1.57281686), pytest.approx(1.69864742)),
        (date(2026, 6, 30), "E07000066", "Basildon", "Council", None, None, None, None, None, None, None, None, pytest.approx(79.4), None, None),
    ]


def test_an_unexpected_text_cell_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    header = ["Organisation Identification Code", "Area Name", "Initial assessments", *["x"] * 10]
    broken = ["E07000066", "Basildon", "n/a", "1", "1", "1", "1", "1", "1", "1", "79.4", "1", "1"]
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "assessments_by_council", "A1", 13, header, broken)


def test_warnings_cover_pitfalls() -> None:
    series = " ".join(_table("temporary_accommodation_quarterly")["warnings"])
    assert "136,280 households" in series and "178,690 children" in series
    assert "Do not add quarters together" in series
    assert "no_accommodation_secured is a separate group" in series
    assert "NULL means not collected, not zero" in series
    assert "scotgov.homelessness" in series
    assert "rows run to June 2026" in series
    council = " ".join(_table("temporary_accommodation_by_council")["warnings"])
    assert "area_type = 'Council'" in council
    assert "one quarter only" in council
    assert "133,234" in council and "136,280" in council
    assert "[c]" in council and "never zero" in council
    assert "households_per_thousand" in council
    assessments = " ".join(_table("assessments_by_council")["warnings"])
    assert "area_type = 'Council'" in assessments
    assert "flow over one quarter, not a snapshot" in assessments
    assert "89,260" in assessments and "80,600" in assessments
    assert "Do not add the parts to the totals" in assessments
    for table_id in TABLE_IDS[1:]:
        hints = _table(table_id)["columns_hint"]
        assert "NULL for 'Rest of England'" in hints["area_code"]
        assert "Filter area_type = 'Council'" in hints["area_type"]
