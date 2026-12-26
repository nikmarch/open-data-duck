from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def census_cartographic_sources() -> list[dict]:
    registry = load_registry(REGISTRY_PATH)
    return sorted(
        (source for source in registry["sources"] if source["id"].startswith("census.cartographic.")),
        key=lambda source: source["id"],
    )


def source_metadata_text(source: dict) -> str:
    return "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            "\n".join(table["description"] for table in source["tables"]),
            "\n".join("\n".join(table.get("ask_for", [])) for table in source["tables"]),
            "\n".join("\n".join(table.get("warnings", [])) for table in source["tables"]),
            "\n".join("\n".join(table.get("columns_hint", {}).values()) for table in source["tables"]),
            "\n".join(
                validation["direct_sql"]
                for table in source["tables"]
                for validation in table.get("validations", [])
            ),
            "\n".join(
                validation["odd_sql"]
                for table in source["tables"]
                for validation in table.get("validations", [])
            ),
            source["discovery"]["discover_sql"],
        ]
    ).casefold()


def test_census_cartographic_sources_use_bounded_shapefile_facades() -> None:
    sources = census_cartographic_sources()

    assert {source["id"] for source in sources} >= {
        "census.cartographic.county-boundaries",
        "census.cartographic.tract-boundaries",
    }

    for source in sources:
        metadata = source_metadata_text(source)
        assert source["status"] == "candidate", source["id"]
        assert source["source_type"] == "other", source["id"]
        assert source["authority"].startswith("U.S. Census Bureau"), source["id"]
        assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
        latest = source["release"]["latest"]
        # Release and discovery SQL runs in an isolated instance that loads only declared extensions.
        reads_url = "read_text(" in latest["resolve_sql"] + source["discovery"]["discover_sql"]
        extensions = ["httpfs", "spatial"] if reads_url else ["spatial"]
        assert source["requirements"] == {"duckdb_extensions": extensions}, source["id"]
        assert latest["method"] in {"html-listing", "fixed-latest-available"}, source["id"]
        assert latest["url"].startswith("https://www2.census.gov/geo/tiger/"), source["id"]
        assert "GENZ" in latest["resolve_sql"], source["id"]
        assert source["release"]["pinned"]["duckdb_setting"].startswith("census"), source["id"]
        assert re.fullmatch(r"odd\.[a-z0-9_]+\.[a-z0-9_]+", source["discovery"]["namespace"]), source["id"]
        assert "'st_read' AS reader" in source["discovery"]["discover_sql"], source["id"]
        assert "{release}" in source["discovery"]["discover_sql"], source["id"]
        assert "www2.census.gov/geo/tiger/GENZ{release}/shp" in source["discovery"]["discover_sql"], source["id"]
        assert "generalized" in metadata, source["id"]
        assert "census bureau" in metadata, source["id"]

        namespace = source["discovery"]["namespace"]
        for table in source["tables"]:
            assert table["ref"].startswith(f"{namespace}."), (source["id"], table["id"])
            assert table["validations"], (source["id"], table["id"])
            validation = table["validations"][0]
            assert validation["id"] == table["ref"], (source["id"], table["id"])
            expected_release = source["release"]["pinned"]["example"]
            assert validation.get("source_release", expected_release) == expected_release, source["id"]
            assert "ST_Read" in validation["direct_sql"], source["id"]
            assert f"FROM {table['ref']}" in validation["odd_sql"], source["id"]


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to resolve Census cartographic releases from the public listing",
)
@pytest.mark.parametrize("source", census_cartographic_sources(), ids=lambda source: source["id"])
def test_census_cartographic_latest_release_resolve_sql_returns_year(source: dict) -> None:
    connection = duckdb.connect(":memory:")
    try:
        row = connection.execute(source["release"]["latest"]["resolve_sql"]).fetchone()
    finally:
        connection.close()

    assert row is not None
    assert re.fullmatch(r"20\d{2}", row[0]), row


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to discover Census cartographic tables from the public listing",
)
@pytest.mark.parametrize("source", census_cartographic_sources(), ids=lambda source: source["id"])
def test_census_cartographic_discover_sql_lists_declared_tables(source: dict) -> None:
    connection = duckdb.connect(":memory:")
    try:
        release = connection.execute(source["release"]["latest"]["resolve_sql"]).fetchone()[0]
        discover_sql = source["discovery"]["discover_sql"].replace("{release}", release)
        cursor = connection.execute(discover_sql)
        rows = cursor.fetchall()
        columns = [column[0] for column in cursor.description]
    finally:
        connection.close()

    assert columns[:3] == ["name", "reader", "path"]
    discovered_names = {row[0] for row in rows}
    assert {table["id"] for table in source["tables"]} <= discovered_names
    assert {row[1] for row in rows} == {"st_read"}
    assert all(release in row[2] for row in rows)
