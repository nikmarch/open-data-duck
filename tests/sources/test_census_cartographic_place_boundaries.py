from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_census_cartographic_place_boundaries_matches_2025_schema_contract() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "census.cartographic.place-boundaries")
    table = source["tables"][0]
    validation = table["validations"][0]

    assert table["id"] == "place_boundaries"
    assert table["ref"] == "odd.census_cartographic_place_boundaries.latest.place_boundaries"
    assert set(table["columns_hint"]) == {"GEOID", "NAME", "STATEFP", "PLACEFP", "geom"}
    assert "CLASSFP" not in validation["direct_sql"]
    assert "CLASSFP" not in validation["odd_sql"]
    assert "SELECT GEOID, NAME, STATEFP, PLACEFP, geom" in validation["direct_sql"]
    assert "SELECT GEOID, NAME, STATEFP, PLACEFP, geom" in validation["odd_sql"]
