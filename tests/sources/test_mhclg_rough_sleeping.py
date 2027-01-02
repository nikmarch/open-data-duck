from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "mhclg.rough-sleeping"
NAMESPACE = "odd.mhclg_rough_sleeping.latest"
PAGE_URL = "https://www.gov.uk/api/content/government/statistical-data-sets/tables-on-rough-sleeping"
ODS_URL = "https://example.test/media/abc/snapshot_2025.ods"
# Attachment titles as GOV.UK prints them, with the siblings that must not match.
ATTACHMENTS = {
    "Rough sleeping snapshot in England: autumn 2025 - data tables": ODS_URL,
    "Rough sleeping data framework, July to September 2026 - data tables": "https://example.test/framework.ods",
    "Rough Sleeping Programme management information, November 2026 - data tables": "https://example.test/rsp.ods",
}
SHEETS = {"snapshot": "Table_1_Total", "approach": "Table_3_Approach"}
HEADER = ["Local Authority Code", "Local Authority Name", "Region Code", "Region Name", "2010", "2025"]
TITLE = ["Table 1: Estimated number of people sleeping rough", None, None, None, None, None]
ENGLAND = ["[z]", "[z]", "E92000001", "England", "1768", "4793"]
WESTMINSTER = ["E09000033", "Westminster", "E12000007", "London"]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discover(tmp_path: Path, attachments: dict[str, str] = ATTACHMENTS) -> dict[str, str]:
    fixture = tmp_path / "page.json"
    rows = [{"title": title, "url": url} for title, url in attachments.items()]
    fixture.write_text(json.dumps({"details": {"attachments": rows}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(PAGE_URL) == 1
    found = duckdb.connect().execute(sql.replace(PAGE_URL, str(fixture))).fetchall()
    assert all(reader == "sql" for _, reader, _ in found)
    return {name: path for name, _, path in found}


def _read(tmp_path: Path, table: str, *rows: list, where: str = "true") -> list[tuple]:
    """Run the facade SQL on a table that stands in for the st_read sheet: all text, no header."""
    connection = duckdb.connect()
    width = len(rows[0])
    fields = ", ".join(f"Field{i} VARCHAR" for i in range(1, width + 1))
    connection.execute(f"CREATE TABLE sheet (OGC_FID BIGINT, {fields})")
    for index, row in enumerate(rows, start=1):
        connection.execute(f"INSERT INTO sheet VALUES ({', '.join('?' * (width + 1))})", [index, *row])
    path = _discover(tmp_path)[table]
    reader = f"st_read('/vsicurl/{ODS_URL}', layer = '{SHEETS[table]}')"
    assert path.count(reader) == 1
    result = connection.execute(f"SELECT * FROM ({path.replace(reader, 'sheet')}) WHERE {where}")
    assert [column[0] for column in result.description] == list(_tables()[table]["columns_hint"])
    return sorted(result.fetchall())


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG"]
    for part in ("Ministry of Housing, Communities and Local Government", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "spatial"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == PAGE_URL
    assert list(_tables()) == list(SHEETS)
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source["categories"], plan.classify) == ("property-housing", "developed-national")


@pytest.mark.parametrize("table_id", SHEETS)
def test_validation_pairs_use_the_facade(table_id: str) -> None:
    table = _tables()[table_id]
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The ODS address changes every year, so the control looks it up too.
    assert PAGE_URL in validation["direct_sql"]
    assert f"layer = '{SHEETS[table_id]}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "st_read" not in validation["odd_sql"]


def test_discovery_reads_the_snapshot_file_only(tmp_path: Path) -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _discover(tmp_path)
    assert list(paths) == list(SHEETS)
    check_source_sql(SOURCE_ID, discover_sql)
    for path in paths.values():
        assert ";" not in path
        assert re.findall(r"/vsicurl/([^']+)", path) == [ODS_URL]
        check_source_sql(SOURCE_ID, path)


def test_discovery_takes_the_newest_snapshot(tmp_path: Path) -> None:
    newer = "https://example.test/media/def/snapshot_2026.ods"
    paths = _discover(tmp_path, {"Rough sleeping snapshot in England: autumn 2026 - data tables": newer, **ATTACHMENTS})
    assert all(newer in path and ODS_URL not in path for path in paths.values())


def test_discovery_returns_no_table_without_the_snapshot_file(tmp_path: Path) -> None:
    assert _discover(tmp_path, {title: url for title, url in ATTACHMENTS.items() if url != ODS_URL}) == {}


def test_snapshot_unpivots_years_and_drops_total_rows(tmp_path: Path) -> None:
    rows = _read(tmp_path, "snapshot", TITLE, HEADER, ENGLAND, [*WESTMINSTER, "128", "360"])
    assert rows == [(*WESTMINSTER, 2010, 128), (*WESTMINSTER, 2025, 360)]


def test_a_new_year_column_appears_by_itself(tmp_path: Path) -> None:
    rows = _read(tmp_path, "snapshot", [*TITLE, None], [*HEADER, "2026"], [*WESTMINSTER, "128", "360", "0"])
    assert [(row[4], row[5]) for row in rows] == [(2010, 128), (2025, 360), (2026, 0)]


@pytest.mark.parametrize("marker", ["[x]", "[z]", "[n]", None])
def test_documented_markers_and_empty_cells_are_null(tmp_path: Path, marker: str | None) -> None:
    rows = _read(tmp_path, "snapshot", HEADER, [*WESTMINSTER, marker, "0"])
    assert [(row[4], row[5]) for row in rows] == [(2010, None), (2025, 0)]


def test_an_unknown_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "snapshot", HEADER, [*WESTMINSTER, "[c]", "360"])


def test_approach_keeps_the_text_and_writes_reorganised_councils_as_null(tmp_path: Path) -> None:
    somerset = ["E06000066", "Somerset", "E12000009", "South West"]
    rows = _read(tmp_path, "approach", HEADER, [*somerset, "[n]", "Estimate including spotlight"])
    assert rows == [(*somerset, 2010, None), (*somerset, 2025, "Estimate including spotlight")]


def test_a_year_filter_does_not_cast_data_cells_to_a_year(tmp_path: Path) -> None:
    # DuckDB pushes the filter below the header-row filter, where the cells hold text.
    rows = [[*WESTMINSTER, "Estimate", "Count"] for _ in range(50)]
    result = _read(tmp_path, "approach", TITLE, HEADER, *rows, where="year = 2025")
    assert {row[4:] for row in result} == {(2025, "Count")}


def test_a_people_filter_does_not_cast_title_or_total_cells(tmp_path: Path) -> None:
    notes = ["Some shorthand is used", None, None, None, "see notes", "see notes"]
    result = _read(tmp_path, "snapshot", notes, HEADER, ENGLAND, [*WESTMINSTER, "128", "360"], where="people > 200")
    assert result == [(*WESTMINSTER, 2025, 360)]


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_tables()["snapshot"]["warnings"])
    assert "one night" in warnings and "between 1 October and 30 November" in warnings
    assert "evidence-based estimate" in warnings
    assert "hostels and shelters are not included" in warnings
    assert "councils only" in warnings
    assert "created since 2019" in " ".join(_tables()["approach"]["warnings"])
