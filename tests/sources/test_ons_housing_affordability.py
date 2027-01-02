from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "ons.housing-affordability"
NAMESPACE = "odd.ons_housing_affordability.latest"
DATASET = "/peoplepopulationandcommunity/housing/datasets/ratioofhousepricetoworkplacebasedearningslowerquartileandmedian"
PAGE_URL = f"https://www.ons.gov.uk{DATASET}"
FILE_URL = f"https://www.ons.gov.uk/file?uri={DATASET}"
YEARS = [str(year) for year in range(1997, 2026)]
# Sheet -> (facade column, ONS year header prefix). Price sheets label years "Year ending Sep 1997".
LOCAL_AUTHORITY_SHEETS = {
    "5a": ("median_price_gbp", "Year ending Sep "),
    "5b": ("median_pay_gbp", ""),
    "5c": ("median_price_to_pay_ratio", ""),
    "6a": ("lower_quartile_price_gbp", "Year ending Sep "),
    "6b": ("lower_quartile_pay_gbp", ""),
    "6c": ("lower_quartile_price_to_pay_ratio", ""),
}
REGION_SHEETS = {
    "1a": ("median_price_gbp", "Year ending Sep "),
    "1b": ("median_pay_gbp", ""),
    "1c": ("median_price_to_pay_ratio", ""),
    "2a": ("lower_quartile_price_gbp", "Year ending Sep "),
    "2b": ("lower_quartile_pay_gbp", ""),
    "2c": ("lower_quartile_price_to_pay_ratio", ""),
}
LOCAL_AUTHORITY_IDS = ["Country/Region code", "Country/Region name", "Local authority code", "Local authority name"]
REGION_IDS = ["Code", "Name"]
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


def _paths(tmp_path: Path, release: str = "current", file_name: str = "aff1ratioofhousepricetoworkplacebasedearnings.xlsx") -> dict[str, str]:
    """Run discover_sql against a local copy of the edition JSON and return the table SQL by name."""
    fixture = tmp_path / "edition.json"
    fixture.write_text(json.dumps({"downloads": [{"file": file_name}], "type": "dataset"}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    url = f"{PAGE_URL}/{release}/data"
    assert sql.count(url) == 1
    rows = duckdb.connect().execute(sql.replace(url, str(fixture))).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [
        ("affordability_by_local_authority", "sql"),
        ("affordability_by_region", "sql"),
    ]
    return {name: path for name, _, path in rows}


def _sheet_row(ids: dict[str, str], prefix: str, figure: str, overrides: dict[str, str] | None = None) -> dict[str, str | None]:
    """One data row of a sheet as text: the id columns, one column per year, and the extras ONS adds after them."""
    overrides = overrides or {}
    row: dict[str, str | None] = dict(ids)
    row.update({f"{prefix}{year}": overrides.get(year, figure) for year in YEARS})
    if prefix == "":
        row["5-Year Average"] = "9.99"  # Only the ratio sheets carry it; harmless on the others.
    row["C33"] = None
    return row


def _sheets(connection: duckdb.DuckDBPyConnection, sql: str, rows: dict[str, list[dict[str, str | None]]]) -> str:
    """Load each sheet's rows (plus a blank trailing row, as the A2:AZ range returns) into a table and point the SQL at it."""
    for sheet, sheet_rows in rows.items():
        columns = list(sheet_rows[0])
        connection.execute(f'CREATE TABLE "sheet_{sheet}" ({", ".join(f"{chr(34)}{name}{chr(34)} VARCHAR" for name in columns)})')
        marks = ", ".join("?" * len(columns))
        for row in sheet_rows:
            connection.execute(f'INSERT INTO "sheet_{sheet}" VALUES ({marks})', [row[name] for name in columns])
        connection.execute(f'INSERT INTO "sheet_{sheet}" VALUES ({marks})', [None] * len(columns))
        sql, count = re.subn(rf"read_xlsx\([^)]*sheet = '{sheet}'[^)]*\)", f'"sheet_{sheet}"', sql)
        assert count == 1, sheet
    assert "read_xlsx" not in sql
    return sql


def _local_authority_rows(
    figures: dict[str, str] | None = None, overrides: dict[str, dict[str, str]] | None = None
) -> dict[str, list[dict[str, str | None]]]:
    ids = {"Country/Region code": "E12000007", "Country/Region name": "London", "Local authority code": "E09000020", "Local authority name": "Kensington and Chelsea"}
    figures = figures or {}
    overrides = overrides or {}
    return {
        sheet: [_sheet_row(ids, prefix, figures.get(sheet, str(index)), overrides.get(sheet))]
        for index, (sheet, (_, prefix)) in enumerate(LOCAL_AUTHORITY_SHEETS.items(), start=1)
    }


def _region_rows(code: str = "E12000007", name: str = "London") -> dict[str, list[dict[str, str | None]]]:
    ids = {"Code": code, "Name": name}
    return {sheet: [_sheet_row(ids, prefix, str(index))] for index, (sheet, (_, prefix)) in enumerate(REGION_SHEETS.items(), start=1)}


def _read(tmp_path: Path, table_id: str, rows: dict[str, list[dict[str, str | None]]]) -> list[dict]:
    connection = duckdb.connect()
    sql = _sheets(connection, _paths(tmp_path)[table_id], rows)
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table(table_id)["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert [geography["code"] for geography in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Office for National Statistics", "Open Government Licence v3.0", "Land Registry", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["force_download"] is True
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["affordability_by_local_authority", "affordability_by_region"]


@pytest.mark.parametrize("table_id", ["affordability_by_local_authority", "affordability_by_region"])
def test_validation_pair_uses_the_facade(table_id: str) -> None:
    table = _table(table_id)
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The file name can change between editions, so the control looks it up too.
    assert f"{PAGE_URL}/current/data" in validation["direct_sql"]
    assert f"FROM {NAMESPACE}.{table_id}" in validation["odd_sql"]
    assert "read_xlsx" not in validation["odd_sql"]
    assert "SET force_download = true" in validation["direct_sql"]


def test_release_is_the_publisher_current_alias() -> None:
    release = _source()["release"]
    assert duckdb.connect().execute(release["latest"]["resolve_sql"]).fetchall() == [("current",)]
    assert release["pinned"] == {"duckdb_setting": "ons_housing_affordability_release", "example": "current/previous/v11"}


def test_discovery_takes_the_file_name_from_the_edition(tmp_path: Path) -> None:
    paths = _paths(tmp_path, release="current/previous/v10", file_name="aff1ratioofhousepricetoworkplacebasedearnings2024.xlsx")
    for table_id, sheets in (("affordability_by_local_authority", LOCAL_AUTHORITY_SHEETS), ("affordability_by_region", REGION_SHEETS)):
        for sheet in sheets:
            assert (
                f"read_xlsx('{FILE_URL}/current/previous/v10/aff1ratioofhousepricetoworkplacebasedearnings2024.xlsx', "
                f"sheet = '{sheet}', range = 'A2:AZ1048576', header = true, all_varchar = true)"
            ) in paths[table_id]
        assert paths[table_id].count("read_xlsx(") == 6
    for sql in (_source()["discovery"]["discover_sql"], _source()["release"]["latest"]["resolve_sql"], *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        assert ";" not in sql.strip().rstrip(";")  # Single statement: the native validator strips only the trailing one.


def test_local_authority_sheets_join_into_one_row_per_year(tmp_path: Path) -> None:
    rows = _read(tmp_path, "affordability_by_local_authority", _local_authority_rows())
    assert len(rows) == len(YEARS)
    assert [row["year"] for row in rows] == sorted(int(year) for year in YEARS)
    for row in rows:
        assert (row["region_code"], row["region_name"]) == ("E12000007", "London")
        assert (row["area_code"], row["area_name"]) == ("E09000020", "Kensington and Chelsea")
        for index, (column, _) in enumerate(LOCAL_AUTHORITY_SHEETS.values(), start=1):
            assert row[column] == index
    assert isinstance(rows[0]["median_price_gbp"], int)
    assert isinstance(rows[0]["median_pay_gbp"], int)
    assert isinstance(rows[0]["median_price_to_pay_ratio"], float)


def test_five_year_average_column_is_not_a_year(tmp_path: Path) -> None:
    rows = _read(tmp_path, "affordability_by_local_authority", _local_authority_rows())
    assert all(1997 <= row["year"] <= 2025 for row in rows)
    assert not any(row["median_price_to_pay_ratio"] == 9.99 for row in rows)


def test_ratio_keeps_the_two_decimals_ons_publishes(tmp_path: Path) -> None:
    # The workbook stores 5.06 as the double 5.0599999999999996.
    figures = {"5c": "5.0599999999999996", "6c": "8.4499999999999993"}
    [row] = [row for row in _read(tmp_path, "affordability_by_local_authority", _local_authority_rows(figures)) if row["year"] == 2025]
    assert row["median_price_to_pay_ratio"] == 5.06
    assert row["lower_quartile_price_to_pay_ratio"] == 8.45


def test_not_available_marker_is_null_and_other_text_fails(tmp_path: Path) -> None:
    rows = _read(tmp_path, "affordability_by_local_authority", _local_authority_rows(overrides={"5b": {"1997": "[x]"}, "5c": {"1997": "[x]"}}))
    by_year = {row["year"]: row for row in rows}
    assert by_year[1997]["median_pay_gbp"] is None
    assert by_year[1997]["median_price_to_pay_ratio"] is None
    assert by_year[1997]["median_price_gbp"] == 1
    assert by_year[1998]["median_pay_gbp"] == 2
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "affordability_by_local_authority", _local_authority_rows(overrides={"5b": {"1997": "[c]"}}))


def test_region_sheets_join_and_type_the_area(tmp_path: Path) -> None:
    rows = _read(tmp_path, "affordability_by_region", _region_rows())
    assert len(rows) == len(YEARS)
    for row in rows:
        assert (row["area_code"], row["area_name"], row["area_type"]) == ("E12000007", "London", "region")
        for index, (column, _) in enumerate(REGION_SHEETS.values(), start=1):
            assert row[column] == index


@pytest.mark.parametrize(
    ("code", "area_type"),
    [
        ("K04000001", "england and wales"),
        ("E92000001", "country"),
        ("W92000004", "country"),
        ("E12000001", "region"),
        ("X99000001", None),
    ],
)
def test_region_area_type(tmp_path: Path, code: str, area_type: str | None) -> None:
    rows = _read(tmp_path, "affordability_by_region", _region_rows(code, "Somewhere"))
    assert {row["area_type"] for row in rows} == {area_type}


def test_warnings_cover_pitfalls() -> None:
    local_authority = " ".join(_table("affordability_by_local_authority")["warnings"])
    for part in ("place of work", "1997 and 1998", "weekly pay", "Isles of Scilly", "latest local authority boundaries", "provisional"):
        assert part in local_authority
    region = " ".join(_table("affordability_by_region")["warnings"])
    for part in ("do not add or average across them", "place of work", "5-year average"):
        assert part in region
