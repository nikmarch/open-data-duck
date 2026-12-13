from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.bps-county-annual"
TABLE_REF = "odd.census_bps.latest.county_annual"
LISTING_URL = "https://www2.census.gov/econ/bps/County/"
SIZES = ["1_unit", "2_units", "3_4_units", "5plus_units"]
EXPECTED_COLUMNS = (
    ["survey_date", "state_fips", "county_fips", "region_code", "division_code", "county_name"]
    + [f"{measure}_{size}" for size in SIZES for measure in ("bldgs", "units", "value")]
    + [f"{measure}_{size}_rep" for size in SIZES for measure in ("bldgs", "units", "value")]
)
# Mirrors ValidateSourceControlledSql in the native extension.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _reader_options(discover_sql: str) -> dict:
    start = discover_sql.index("'{") + 1
    end = discover_sql.rindex("}'") + 1
    return json.loads(discover_sql[start:end])


def test_census_bps_source_declares_public_domain_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert "co<yyyy>a.txt" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == LISTING_URL
    assert "co[0-9]{4}a" in source["release"]["latest"]["resolve_sql"]
    assert source["release"]["pinned"]["duckdb_setting"] == "census_bps_year"
    assert source["discovery"]["namespace"] == "odd.census_bps.latest"
    assert [t["id"] for t in source["tables"]] == ["county_annual"]
    assert table["ref"] == TABLE_REF
    assert any("absent" in warning for warning in table["warnings"])
    assert any("nominal dollars" in warning for warning in table["warnings"])
    assert "trim" in table["columns_hint"]["county_name"]
    assert "census.cartographic.county-boundaries" in table["columns_hint"]["county_fips"]


def test_census_bps_discovery_assigns_positional_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'read_csv' AS reader" in discover_sql
    assert f"'{LISTING_URL}co{{release}}a.txt' AS path" in discover_sql
    options = _reader_options(discover_sql)
    assert options["skip"] == 3
    assert options["header"] is False
    assert list(options["columns"]) == EXPECTED_COLUMNS
    assert all(options["columns"][name] == "VARCHAR" for name in EXPECTED_COLUMNS[:6])
    assert all(options["columns"][name] == "BIGINT" for name in EXPECTED_COLUMNS[6:])


def test_census_bps_source_controlled_sql_avoids_blocked_tokens() -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert not BLOCKED_TOKENS & set(re.findall(r"[a-z0-9_]+", sql.lower()))
        assert ";" not in sql.rstrip().rstrip(";")


def test_census_bps_validation_pairs_direct_and_facade_sql() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["county_fips"]
    assert validation["limit"] == 5
    assert f"'{LISTING_URL}co2025a.txt'" in validation["direct_sql"]
    assert "skip = 3" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "SET VARIABLE census_bps_year = '2025'" in validation["odd_sql"]
    for column in EXPECTED_COLUMNS:
        assert f"'{column}':" in validation["direct_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "trim(county_name) AS county_name" in sql
        assert "WHERE state_fips = '02'" in sql
        assert "ORDER BY county_fips" in sql
