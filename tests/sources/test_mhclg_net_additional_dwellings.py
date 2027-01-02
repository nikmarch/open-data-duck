from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "mhclg.net-additional-dwellings"
NAMESPACE = "odd.mhclg_net_additional_dwellings.latest"
API = "https://www.gov.uk/api/content/government/statistical-data-sets/"
SUPPLY_PAGE = f"{API}live-tables-on-net-supply-of-housing"
STOCK_PAGE = f"{API}live-tables-on-dwelling-stock-including-vacants"
# Attachment titles as GOV.UK prints them, with siblings that must not match. The stock
# page also links table 122, from another address.
SUPPLY_FILES = {
    "Table 122: housing supply; net additional dwellings, by local authority district, England": "https://example.test/media/a1/Live_Table_122.ods",
    "Table 120: components of housing supply; net additional dwellings, England": "https://example.test/media/a2/Live_Table_120.ods",
    "Table 123: housing supply; net additional dwellings, component flows of, by local authority district, England": "https://example.test/media/a3/Live_Table_123.ods",
}
STOCK_FILES = {
    "Table 122: housing supply; net additional dwellings, by local authority district, England": "https://example.test/media/b1/Live_Table_122.ods",
    "Table 125: dwelling stock estimates by local authority district": "https://example.test/media/b2/LiveTable125.ods",
    "Table 126: dwelling stock density estimates by local authority district": "https://example.test/media/b3/LiveTable126.ods",
}
# Sheets as GDAL returns them: title rows first, then the header row, every cell as text.
SUPPLY_SHEET = [
    ("Net additional dwellings by local authority district", None, None, None, None, None, None, None),
    ("Geography type", "DCLG code", "Former ONS code", "Current ONS code", "Authority data", "2001-02", "2024-25 [r] [note 18]", "2025-26 [p] [note 19]"),
    ("Country", None, None, "E92000001", "England", "146704.41843577099", "208824", "203688"),
    ("London borough", None, None, None, "London Boroughs", "19688.1101379229", "32000", "28170"),
    ("Metropolitan district", "B4405", "00CC", "E08000016", "Barnsley", "576.60000000000605", "601", "[x]"),
    ("Metropolitan district", None, None, "E08000038", "Barnsley", "[x]", "[z]", "596"),
]  # fmt: skip
STOCK_SHEET = [
    ("Dwelling stock estimates by local authority district", None, None, None, None, None, None),
    ("Old ONS code", "New ONS code", "Area", "2001", "2002 [note 6]", "2025 [p]", "Notes"),
    (None, "E92000001", "England", "21206812", "21353516.420000002", "25826351", None),
    (None, "E12000005", "West Midlands", "2224650", "2235000.5", "2640180", None),
    (None, "E11000005", "West Midlands", "1100000", "1100500", "1220621", None),
    ("00EB", "E06000001", "Hartlepool UA", "39310", "39640.300000000003", "46239", None),
    ("46UB", "E07000230", "Kennet", "31275", "31744.89", "[x]", None),
]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths(tmp_path: Path) -> dict[str, str]:
    """Run discovery on local copies of the two GOV.UK pages."""
    sql = _source()["discovery"]["discover_sql"]
    for name, url, files in (("supply", SUPPLY_PAGE, SUPPLY_FILES), ("stock", STOCK_PAGE, STOCK_FILES)):
        fixture = tmp_path / f"{name}.json"
        attachments = [{"title": title, "url": address} for title, address in files.items()]
        fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
        assert sql.count(url) == 1
        sql = sql.replace(url, str(fixture))
    rows = duckdb.connect().execute(sql).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [("net_additions", "sql"), ("dwelling_stock", "sql")]
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, sheet: list[tuple], where: str = "true") -> list[dict]:
    """Run the facade SQL, filtered like a user query, with st_read replaced by a small sheet."""
    con = duckdb.connect()
    columns = ", ".join(f"Field{number} VARCHAR" for number in range(1, len(sheet[0]) + 1))
    con.execute(f"CREATE TABLE sheet (OGC_FID BIGINT, {columns})")
    con.executemany(f"INSERT INTO sheet VALUES ({', '.join('?' * (len(sheet[0]) + 1))})", [(i, *row) for i, row in enumerate(sheet)])
    sql, replaced = re.subn(r"st_read\('[^']+', layer = '[^']+'\)", "sheet", _paths(tmp_path)[table])
    assert replaced == 1
    result = con.execute(f"SELECT * FROM ({sql}) WHERE {where}")
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table]["columns_hint"])
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "spatial"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert classify_source(SOURCE_ID, source["categories"], load_plan().classify) == ("property-housing", "developed-national")


@pytest.mark.parametrize(("table_id", "page"), [("net_additions", SUPPLY_PAGE), ("dwelling_stock", STOCK_PAGE)])
def test_validation_pairs_use_the_facade(table_id: str, page: str) -> None:
    table = _tables()[table_id]
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The file address changes every release, so the control looks it up too.
    assert page in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "st_read" not in validation["odd_sql"]
    assert table["rows_estimate"] > 0


def test_discovery_picks_one_file_per_table(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    assert "'/vsicurl/https://example.test/media/a1/Live_Table_122.ods', layer = 'LT_122'" in paths["net_additions"]
    assert "'/vsicurl/https://example.test/media/b2/LiveTable125.ods', layer = 'LT_125_unrounded'" in paths["dwelling_stock"]
    check_source_sql(SOURCE_ID, _source()["discovery"]["discover_sql"])
    for path in paths.values():
        check_source_sql(SOURCE_ID, path)


def test_net_additions_rows(tmp_path: Path) -> None:
    rows = _read(tmp_path, "net_additions", SUPPLY_SHEET)
    assert len(rows) == 4 * 3
    by_key = {(row["area_code"], row["year"]): row for row in rows}
    assert by_key["E92000001", "2025-26"] == {
        "geography_type": "Country",
        "area_code": "E92000001",
        "former_area_code": None,
        "area_name": "England",
        "year": "2025-26",
        "net_additions": 203688.0,
        "provisional": True,
    }
    # '[r]' means revised, not provisional.
    assert by_key["E92000001", "2024-25"]["provisional"] is False
    assert by_key["E08000016", "2001-02"]["former_area_code"] == "00CC"
    # Both markers are NULL, never zero, and the row stays.
    assert by_key["E08000016", "2025-26"]["net_additions"] is None
    assert by_key["E08000038", "2024-25"]["net_additions"] is None
    # The totals by council type must not look like councils.
    assert {row["geography_type"] for row in rows if row["area_name"] == "London Boroughs"} == {"Council type total"}


def test_dwelling_stock_rows(tmp_path: Path) -> None:
    rows = _read(tmp_path, "dwelling_stock", STOCK_SHEET)
    assert len(rows) == 5 * 3  # the 'Notes' column is not a year
    by_key = {(row["area_code"], row["year"]): row for row in rows}
    assert by_key["E06000001", 2002] == {
        "geography_type": "Unitary authority",
        "area_code": "E06000001",
        "former_area_code": "00EB",
        "area_name": "Hartlepool",
        "year": 2002,
        "dwellings": 39640.3,
        "provisional": False,
    }
    assert by_key["E92000001", 2025]["provisional"] is True
    assert by_key["E07000230", 2025]["dwellings"] is None
    assert by_key["E12000005", 2025]["geography_type"] == "Region"
    assert by_key["E11000005", 2025]["geography_type"] == "Metropolitan county"


@pytest.mark.parametrize(
    ("table", "where", "count"),
    [
        ("net_additions", "net_additions > 1000", 6),
        ("net_additions", "year = '2025-26' AND net_additions > 1000", 2),
        ("dwelling_stock", "year IN (2001, 2025)", 10),
        ("dwelling_stock", "dwellings > 1000000", 9),
        ("dwelling_stock", "year = 2025 AND dwellings > 1000000", 3),
    ],
)
def test_filters_do_not_reach_the_header_row(tmp_path: Path, table: str, where: str, count: int) -> None:
    """DuckDB can evaluate a user's filter before the facade's own row filter."""
    sheet = {"net_additions": SUPPLY_SHEET, "dwelling_stock": STOCK_SHEET}[table]
    assert len(_read(tmp_path, table, sheet, where)) == count


def test_a_new_year_column_appears_without_a_change(tmp_path: Path) -> None:
    extra = [None, "2026-27 [p]", "1", "2", "3", "4"]
    sheet = [(*row, cell) for row, cell in zip(SUPPLY_SHEET, extra, strict=True)]
    rows = _read(tmp_path, "net_additions", sheet)
    assert {row["net_additions"] for row in rows if row["year"] == "2026-27"} == {1.0, 2.0, 3.0, 4.0}


def test_unknown_text_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    sheet = [*SUPPLY_SHEET, ("London borough", None, None, "E09000001", "City of London", "..", "1", "2")]
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "net_additions", sheet)


def test_warnings_cover_pitfalls() -> None:
    tables = _tables()
    additions = " ".join(tables["net_additions"]["warnings"])
    stock = " ".join(tables["dwelling_stock"]["warnings"])
    for part in ("Filter area_code LIKE 'E0%'", "not the same as new build", "Round for display", "provisional", "E08000038"):
        assert part in additions
    for part in ("Filter area_code LIKE 'E0%'", "Dwellings are not households", "31 March 2025", "only the Isles of Scilly"):
        assert part in stock
