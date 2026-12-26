from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.cartographic.state-legislative-district-boundaries"
NAMESPACE = "odd.census_cartographic_state_legislative_district_boundaries.latest"
SETTING = "census_cartographic_state_legislative_district_boundaries_year"
CHAMBERS = {
    "state_senate_districts": ("sldu", "SLDUST"),
    "state_house_districts": ("sldl", "SLDLST"),
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_state_legislative_district_boundaries_source_metadata() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Census Bureau Geography Program"
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["release"]["latest"]["method"] == "html-listing"
    assert source["release"]["pinned"]["duckdb_setting"] == SETTING
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(CHAMBERS)


def test_state_legislative_district_boundaries_tables_match_discovery_and_validations() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.count("'st_read' AS reader") == 2

    for table in source["tables"]:
        slug, district_column = CHAMBERS[table["id"]]
        validation = table["validations"][0]
        metadata = "\n".join(
            [
                table["description"],
                "\n".join(table["ask_for"]),
                "\n".join(table["warnings"]),
                "\n".join(table["columns_hint"].values()),
            ]
        ).casefold()

        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert f"'{table['id']}' AS name" in discover_sql
        assert f"cb_{{release}}_us_{slug}_500k.zip/cb_{{release}}_us_{slug}_500k.shp" in discover_sql
        assert district_column in table["columns_hint"]
        assert "LSY" in table["columns_hint"]
        assert "nebraska" in metadata
        assert "varchar" in metadata
        assert "generalized" in metadata

        assert validation["id"] == table["ref"]
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["GEOID"]
        assert validation["limit"] == 5
        assert f"cb_2025_us_{slug}_500k.zip/cb_2025_us_{slug}_500k.shp" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert f"SET VARIABLE {SETTING} = '2025';" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT GEOID, NAMELSAD, STATEFP, {district_column}, LSY" in sql
            assert "WHERE STATEFP = '02'" in sql
            assert "ORDER BY GEOID" in sql
            assert "LIMIT 5" in sql
