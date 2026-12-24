from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ros.house-prices"
NAMESPACE = "odd.ros.latest"
DOWNLOAD_BASE = "https://api.data.gov.scot/resource/"
RESOURCES = {
    "house_prices_monthly": "d81c1964-7e67-4359-845e-b1fb44a8d598",
    "house_prices_small_area_annual": "3d9a31a5-4b62-436a-a537-7d9bbeba1723",
}
COLUMNS = {
    "house_prices_monthly": [
        "GeographyCode", "GeographyName", "GeographyType", "DateCode", "Breakdown", "Breakdown value",
        "Measurement", "Units", "Value", "ValueMarker", "Sales",
    ],
    "house_prices_small_area_annual": [
        "GeographyCode", "GeographyName", "GeographyType", "DateCode", "Measurement", "Units", "Value", "Sales",
    ],
}
# Mirrors the native ValidateSourceControlledSql token blocklist for source-controlled SQL.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_ros_house_prices_is_a_keyless_ogl_data_gov_scot_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Registers of Scotland (RoS)")
    assert "Land Register of Scotland" in source["authority"]
    assert "data.gov.scot" in source["authority"]
    # Same OGL v3 licence as hmlr.ukhpi and scotgov.recorded_crime (CKAN license_id uk-ogl).
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert source["attribution"].startswith("Contains Registers of Scotland data © Crown copyright")
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "house_price_statistics" in source["attribution"]
    assert "house_prices___residential_properties_sales_and_price" in source["attribution"]
    assert "ValueMarker" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert "http" not in source
    assert source["release"]["latest"] == {
        "method": "static-url",
        "url": f"{DOWNLOAD_BASE}{RESOURCES['house_prices_monthly']}/download",
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert "force_download" not in source["discovery"]
    assert list(_tables()) == list(RESOURCES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ros_house_prices_owns_the_ros_namespace() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespace_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert namespace_refs == [f"{NAMESPACE}.{table_id}" for table_id in RESOURCES]
    assert len(namespace_refs) == len(set(namespace_refs))


def test_ros_house_prices_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")
    assert "http://" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(RESOURCES)

    monthly_name, monthly_reader, monthly_path, monthly_layer, monthly_options = rows["house_prices_monthly"]
    assert monthly_reader == "sql"
    assert monthly_layer is None and monthly_options is None
    assert ";" not in monthly_path
    assert not set(re.findall(r"[A-Za-z0-9_]+", monthly_path.lower())) & BLOCKED_TOKENS
    assert monthly_path.startswith("SELECT GeographyCode, GeographyName, GeographyType, DateCode, Breakdown, \"Breakdown value\", ")
    assert "TRY_CAST(Value AS DOUBLE) AS Value" in monthly_path
    assert "CASE WHEN TRY_CAST(Value AS DOUBLE) IS NULL THEN Value END AS ValueMarker" in monthly_path
    assert "TRY_CAST(Sales AS BIGINT) AS Sales" in monthly_path
    assert (
        f"FROM read_csv('{DOWNLOAD_BASE}{RESOURCES['house_prices_monthly']}/download', header = true, all_varchar = true)"
        in monthly_path
    )

    annual_name, annual_reader, annual_path, annual_layer, annual_options = rows["house_prices_small_area_annual"]
    assert annual_reader == "read_csv"
    assert annual_path == f"{DOWNLOAD_BASE}{RESOURCES['house_prices_small_area_annual']}/download"
    assert annual_layer is None
    assert annual_options == '{"header": true}'


def test_ros_monthly_facade_casts_values_and_keeps_suppression_markers(tmp_path: Path) -> None:
    # data.gov.scot long-format CSV: '[c]' (fewer than 5 sales) and '[z]' (not
    # applicable) sit in the otherwise numeric Value column.
    csv_path = tmp_path / "monthly_only.csv"
    csv_path.write_text(
        "GeographyCode,GeographyName,GeographyType,DateCode,Breakdown,Breakdown value,Measurement,Units,Value,Sales\n"
        "S12000036,City of Edinburgh,Council Areas,2026-10,All,All,Median,Pounds (GBP),270000,907\n"
        "S12000036,City of Edinburgh,Council Areas,2026-10,All,All,Volume,Number of sales,907,907\n"
        "S12000042,Dundee City,Council Areas,2020-04,All,All,Median,Pounds (GBP),[z],0\n"
        "S12000008,East Ayrshire,Council Areas,2020-04,All,All,Median,Pounds (GBP),[c],1\n"
        "S92000003,Scotland,Country,2026-10,All,All,Total value,Pounds (GBP),2054671000,8598\n",
        encoding="utf-8",
    )
    path = _discovery_rows()["house_prices_monthly"][2]
    local_sql = path.replace(f"{DOWNLOAD_BASE}{RESOURCES['house_prices_monthly']}/download", str(csv_path))
    result = duckdb.connect().execute(local_sql)

    assert [d[0] for d in result.description] == COLUMNS["house_prices_monthly"]
    assert [str(d[1]) for d in result.description][8:] == ["DOUBLE", "VARCHAR", "BIGINT"]
    assert result.fetchall() == [
        ("S12000036", "City of Edinburgh", "Council Areas", "2026-10", "All", "All", "Median", "Pounds (GBP)", 270000.0, None, 907),
        ("S12000036", "City of Edinburgh", "Council Areas", "2026-10", "All", "All", "Volume", "Number of sales", 907.0, None, 907),
        ("S12000042", "Dundee City", "Council Areas", "2020-04", "All", "All", "Median", "Pounds (GBP)", None, "[z]", 0),
        ("S12000008", "East Ayrshire", "Council Areas", "2020-04", "All", "All", "Median", "Pounds (GBP)", None, "[c]", 1),
        ("S92000003", "Scotland", "Country", "2026-10", "All", "All", "Total value", "Pounds (GBP)", 2054671000.0, None, 8598),
    ]


def test_ros_house_prices_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert isinstance(table["rows_estimate"], int) and table["rows_estimate"] > 0

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        # RoS replaces both resources in place, so latest floats.
        assert validation["source_release_floats"] is True
        assert "source_release" not in validation
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["GeographyName", "Measurement"]
        assert validation["limit"] == 10

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "INSTALL httpfs; LOAD httpfs;" in direct_sql
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in odd_sql
        assert "read_csv" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        assert f"{DOWNLOAD_BASE}{RESOURCES[table_id]}/download" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            return select + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)

    # The monthly control query wraps the exact facade SELECT so both sides cast the same way.
    monthly_direct = _tables()["house_prices_monthly"]["validations"][0]["direct_sql"]
    assert f"FROM ({rows['house_prices_monthly'][2]})\n" in monthly_direct
    assert "ValueMarker" in monthly_direct

    annual_direct = _tables()["house_prices_small_area_annual"]["validations"][0]["direct_sql"]
    assert (
        f"FROM read_csv('{DOWNLOAD_BASE}{RESOURCES['house_prices_small_area_annual']}/download', header = true)\n"
        in annual_direct
    )
    assert "GeographyType = 'Council Areas'" in annual_direct


def test_ros_house_prices_warnings_cover_the_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-22" in warnings
        assert "HEAD" in warnings and "403" in warnings
        assert "resource id" in warnings
        assert "Overlap:" in warnings and "hmlr.ukhpi" in warnings
    monthly = "\n".join(tables["house_prices_monthly"]["warnings"])
    assert "Always filter Measurement" in monthly
    assert "'[c]'" in monthly and "'[z]'" in monthly and "ValueMarker" in monthly
    assert "registration date" in monthly and "revised" in monthly
    assert "nominal pounds" in monthly
    assert "'Breakdown value'" in monthly and "double quotes" in monthly
    assert "ValueMarker" in tables["house_prices_monthly"]["columns_hint"]
    annual = "\n".join(tables["house_prices_small_area_annual"]["warnings"])
    assert "Always filter GeographyType and Measurement" in annual
    assert "818,898 rows" in annual and "55 MB" in annual
    assert "ends at 2023" in annual
    assert "Sales is a text label" in annual
    assert "'Lower Quartile' here, 'Lower quartile' monthly" in annual
    assert any("geography type" in item for item in tables["house_prices_small_area_annual"]["ask_for"])
