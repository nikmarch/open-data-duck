from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_census_cartographic_aiannh_boundaries_declares_additive_facade_metadata() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(
        source for source in registry["sources"] if source["id"] == "census.cartographic.aiannh-boundaries"
    )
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
    assert source["authority"] == "U.S. Census Bureau Geography Division"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["release"]["pinned"]["duckdb_setting"] == "census_cartographic_aiannh_boundaries_year"
    assert source["discovery"]["namespace"] == "odd.census_cartographic_aiannh_boundaries.latest"
    assert "'st_read' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "aiannh_boundaries"
    assert table["ref"] == "odd.census_cartographic_aiannh_boundaries.latest.aiannh_boundaries"
    assert validation["id"] == table["ref"]
    assert validation["source_release"] == "2025"
    assert "ST_Read" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for fragment in [
        "cb_2025_us_aiannh_500k.zip",
        "american indian, alaska native, and native hawaiian",
        "aiannhns",
        "namelsad",
        "geom",
    ]:
        assert fragment in metadata
