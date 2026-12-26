from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.cartographic.block-group-boundaries"
NAMESPACE = "odd.census_cartographic_block_group_boundaries.latest"
TABLE_REF = f"{NAMESPACE}.block_groups"
BLOCKED_SQL_TOKENS = {
    "attach", "load", "install", "create", "insert", "update", "delete", "drop",
    "alter", "call", "set", "copy", "export", "import", "pragma", "detach",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_block_group_source_declares_census_cartographic_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Census Bureau Geography Program"
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert "do not imply census bureau endorsement" in source["attribution"].casefold()
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["release"]["latest"]["url"] == "https://www2.census.gov/geo/tiger/"
    assert "GENZ" in source["release"]["latest"]["resolve_sql"]
    assert source["release"]["pinned"]["duckdb_setting"] == "census_cartographic_block_group_year"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["block_groups"]


def test_block_group_discovery_maps_to_national_500k_shapefile() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'block_groups' AS name" in discover_sql
    assert "'st_read' AS reader" in discover_sql
    assert (
        "/vsizip/vsicurl/https://www2.census.gov/geo/tiger/GENZ{release}/shp/"
        "cb_{release}_us_bg_500k.zip/cb_{release}_us_bg_500k.shp"
    ) in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_block_group_table_pairs_facade_and_direct_validation() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["GEOID"]
    assert "cb_2025_us_bg_500k.zip" in validation["direct_sql"]
    assert "ST_Read" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "census_cartographic_block_group_year = '2025'" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE STATEFP = '11' AND COUNTYFP = '001' AND TRACTCE = '000102'" in sql
    for column in ("GEOID", "STATEFP", "COUNTYFP", "TRACTCE", "BLKGRPCE", "geom"):
        assert column in table["columns_hint"]
    assert any("STATEFP" in warning for warning in table["warnings"])
