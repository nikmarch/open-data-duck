from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.cartographic.school-district-boundaries"
NAMESPACE = "odd.census_cartographic_school_district_boundaries.latest"
LAYERS = {
    "unified_school_districts": ("unsd", "UNSDLEA"),
    "elementary_school_districts": ("elsd", "ELSDLEA"),
    "secondary_school_districts": ("scsd", "SCSDLEA"),
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_school_district_source_declares_census_cartographic_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Census Bureau Geography Program"
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert "do not imply census bureau endorsement" in source["attribution"].casefold()
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["release"]["latest"]["url"] == "https://www2.census.gov/geo/tiger/"
    assert "GENZ" in source["release"]["latest"]["resolve_sql"]
    assert source["release"]["pinned"]["duckdb_setting"] == "census_cartographic_school_district_year"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(LAYERS)


def test_school_district_discovery_maps_each_layer_to_its_zipped_shapefile() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count("'st_read' AS reader") == 3
    for table_id, (layer, _lea) in LAYERS.items():
        assert f"'{table_id}' AS name" in discover_sql
        assert (
            f"/vsizip/vsicurl/https://www2.census.gov/geo/tiger/GENZ{{release}}/shp/"
            f"cb_{{release}}_us_{layer}_500k.zip/cb_{{release}}_us_{layer}_500k.shp"
        ) in discover_sql


def test_school_district_tables_pair_facade_and_direct_validation() -> None:
    for table in _source()["tables"]:
        layer, lea = LAYERS[table["id"]]
        validation = table["validations"][0]

        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["GEOID"]
        assert f"cb_2025_us_{layer}_500k.zip" in validation["direct_sql"]
        assert "ST_Read" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "census_cartographic_school_district_year = '2025'" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert lea in sql
            assert "WHERE STATEFP = '44'" in sql
        assert lea in table["columns_hint"]
        assert "GEOID" in table["columns_hint"]
