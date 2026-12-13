from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dft.road-safety.collisions"
NAMESPACE = "odd.dft_road_safety.latest"
TABLE_REF = f"{NAMESPACE}.collisions"
CSV_URL = "https://data.dft.gov.uk/road-accidents-safety-data/dft-road-casualty-statistics-collision-last-5-years.csv"
SELECTED_COLUMNS = [
    "collision_index",
    "date",
    "police_force",
    "collision_severity",
    "number_of_vehicles",
    "number_of_casualties",
    "speed_limit",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_dft_road_safety_is_an_ogl_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "STATS19" in source["attribution"]
    assert "Department for Transport" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-csv", "url": CSV_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    discover_sql = source["discovery"]["discover_sql"]
    assert "'collisions' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{CSV_URL}' AS path" in discover_sql
    assert [table["id"] for table in source["tables"]] == ["collisions"]


def test_dft_road_safety_collisions_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["collision_index"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{CSV_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "WHERE collision_year = 2024 AND police_force = 1 AND collision_severity = 1" in sql
        assert "ORDER BY collision_index" in sql
        assert "LIMIT 5" in sql


def test_dft_road_safety_collisions_hints_and_warnings() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]

    for column in SELECTED_COLUMNS + ["collision_year", "local_authority_ons_district", "lsoa_of_accident_location"]:
        assert column in hints
    # Upstream header says "accident", not "collision", for the LSOA column.
    assert "lsoa_of_collision_location" not in hints
    assert hints["date"].startswith("DATE")
    assert hints["collision_index"].startswith("VARCHAR")

    warnings = "\n".join(table["warnings"]).casefold()
    for fragment in ["data guide", "september", "98 mb", "405", "collision_index", "513,801"]:
        assert fragment in warnings
