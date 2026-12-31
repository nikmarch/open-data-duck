from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
NEW_TABLES = {
    "division": "divisions",
    "division_area": "divisions",
    "division_boundary": "divisions",
    "land": "base",
    "land_cover": "base",
    "infrastructure": "base",
    "bathymetry": "base",
    "building_part": "buildings",
}
# Overture divisions are point-like; the city-scale Samarkand bbox is intentional for
# `division` and `division_boundary`. `bathymetry` needs a coastal bbox (San Francisco).
WIDE_BBOX_TABLES = {"division", "division_boundary"}
COASTAL_BBOX_TABLES = {"bathymetry"}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "overture.maps.release")


def _table(source: dict, table_id: str) -> dict:
    return next(table for table in source["tables"] if table["id"] == table_id)


def test_overture_source_exposes_the_extended_table_family() -> None:
    source = _load_source()
    table_ids = [table["id"] for table in source["tables"]]

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == "odd.overturemaps.latest"
    for table_id in NEW_TABLES:
        assert table_id in table_ids, table_id
    assert len(table_ids) == len(set(table_ids))


def test_new_overture_tables_follow_the_existing_direct_parquet_recipe() -> None:
    source = _load_source()

    for table_id, theme in NEW_TABLES.items():
        table = _table(source, table_id)
        ref = f"odd.overturemaps.latest.{table_id}"
        assert table["ref"] == ref
        assert "one row per" in table["description"].casefold(), table_id
        assert "bbox" in table["columns_hint"], table_id
        assert "geometry" in table["columns_hint"], table_id
        assert "release or latest" in table["ask_for"], table_id
        assert "limit" in table["ask_for"], table_id
        assert any("tight bbox" in warning for warning in table["warnings"]), table_id
        assert all(isinstance(warning, str) for warning in table["warnings"]), table_id

        validations = table["validations"]
        assert [validation["id"] for validation in validations] == [ref]
        validation = validations[0]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2026-12-16.0"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["id"]
        assert validation["limit"] == 10

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"/theme={theme}/type={table_id}/*" in direct_sql, table_id
        assert "read_parquet(" in direct_sql
        assert "SET s3_region='us-west-2';" in direct_sql
        assert "odd." not in direct_sql.casefold()
        assert f"FROM {ref}" in odd_sql, table_id
        assert "SET s3_region" not in odd_sql, table_id
        assert "read_parquet" not in odd_sql, table_id
        assert "SELECT id, bbox" in direct_sql and "SELECT id, bbox" in odd_sql, table_id
        assert "names" not in direct_sql.split("SELECT", 1)[1].split("FROM", 1)[0], table_id


def test_new_overture_validation_bboxes_stay_tiny() -> None:
    source = _load_source()

    for table_id in NEW_TABLES:
        validation = _table(source, table_id)["validations"][0]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            if table_id in COASTAL_BBOX_TABLES:
                assert "bbox.xmin <= -122.4" in sql, table_id
                assert "bbox.ymax >= 37.7" in sql, table_id
            elif table_id in WIDE_BBOX_TABLES:
                assert "bbox.xmin <= 67.2" in sql, table_id
                assert "bbox.ymax >= 39.5" in sql, table_id
            else:
                assert "bbox.xmin <= 66.981" in sql, table_id
                assert "bbox.ymax >= 39.652" in sql, table_id
            assert "bbox.xmin <= -149" not in sql, table_id


def test_bathymetry_and_division_tables_carry_their_special_input_hints() -> None:
    source = _load_source()

    bathymetry = _table(source, "bathymetry")
    assert "coastal or ocean bbox" in bathymetry["ask_for"]
    assert any("Inland bboxes return 0 rows" in warning for warning in bathymetry["warnings"])
    assert "depth" in bathymetry["columns_hint"]

    division = _table(source, "division")
    assert any("subtype" in item for item in division["ask_for"])
    assert "parent_division_id" in division["columns_hint"]

    division_area = _table(source, "division_area")
    assert "division_id" in division_area["columns_hint"]

    building_part = _table(source, "building_part")
    assert "building_id" in building_part["columns_hint"]


def test_overture_descriptions_name_what_people_ask_for() -> None:
    # Search and models pick a table from its description, not from its classes.
    source = _load_source()
    topics = {
        "place": ("restaurants", "hospitals", "schools"),
        "building": ("houses", "height"),
        "segment": ("motorways", "railways", "cycleways"),
        "address": ("house number", "postcode"),
        "water": ("rivers", "lakes"),
        "land_use": ("national parks", "farmland", "golf courses"),
        "connector": ("routing",),
        "division": ("cities", "population"),
        "division_area": ("outline", "counties"),
        "division_boundary": ("disputed",),
        "land": ("peaks", "islands", "glaciers"),
        "land_cover": ("forest", "satellite"),
        "infrastructure": ("airports", "runways", "power lines", "bridges", "dams"),
        "bathymetry": ("ocean depth",),
        "building_part": ("roof",),
    }

    assert set(topics) == {table["id"] for table in source["tables"]}
    for table_id, words in topics.items():
        description = _table(source, table_id)["description"].casefold()
        for word in words:
            assert word in description, (table_id, word)


def test_division_area_warns_about_land_and_maritime_rows() -> None:
    warnings = _table(_load_source(), "division_area")["warnings"]

    assert any("class = 'land'" in warning for warning in warnings)
