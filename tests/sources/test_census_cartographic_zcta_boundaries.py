from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_census_cartographic_zcta_boundaries_declares_additive_facade_metadata() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "census.cartographic.zcta-boundaries")
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("U.S. Census Bureau")
    assert source["requirements"] == {"duckdb_extensions": ["spatial"]}
    assert source["discovery"]["namespace"] == "odd.census_cartographic_zcta_boundaries.latest"
    assert "'st_read' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "zcta_boundaries"
    assert table["ref"] == "odd.census_cartographic_zcta_boundaries.latest.zcta_boundaries"
    assert validation["id"] == table["ref"]
    assert "ST_Read" in validation["direct_sql"]
    assert "GEOID20, ZCTA5CE20, NAME20, geom" in validation["direct_sql"]
    assert "GEOID20, ZCTA5CE20, NAME20, geom" in validation["odd_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for fragment in [
        'cb_2020_us_zcta520_500k.zip',
        'zctas approximate',
        'zcta5ce20',
    ]:
        assert fragment in metadata
