from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_naturalearth_roads_declares_additive_facade_metadata() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "naturalearth.roads")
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
    assert source["authority"].startswith("Natural Earth")
    assert source["requirements"] == {"duckdb_extensions": ["spatial"]}
    assert source["discovery"]["namespace"] == "odd.naturalearth_roads.latest"
    assert "'st_read' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "roads"
    assert table["ref"] == "odd.naturalearth_roads.latest.roads"
    assert validation["id"] == table["ref"]
    assert "ST_Read" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for fragment in [
        'ne_10m_roads.zip',
        'transportation-network',
        'length_km',
    ]:
        assert fragment in metadata
