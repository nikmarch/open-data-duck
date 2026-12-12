from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ourairports.airports-runways"
AIRPORTS_REF = "odd.ourairports.latest.airports"
RUNWAYS_REF = "odd.ourairports.latest.runways"
AIRPORTS_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
RUNWAYS_URL = "https://davidmegginson.github.io/ourairports-data/runways.csv"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_ourairports_declares_two_daily_csv_facades() -> None:
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-daily-csv-snapshot"
    assert source["release"]["latest"]["url"] == AIRPORTS_URL
    assert source["discovery"]["namespace"] == "odd.ourairports.latest"
    assert set(tables) == {"airports", "runways"}

    airports = tables["airports"]
    runways = tables["runways"]
    assert airports["ref"] == AIRPORTS_REF
    assert runways["ref"] == RUNWAYS_REF

    for table, ref, url in [(airports, AIRPORTS_REF, AIRPORTS_URL), (runways, RUNWAYS_REF, RUNWAYS_URL)]:
        validation = table["validations"][0]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "daily"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["id"]
        assert validation["limit"] == 5
        assert f"read_csv_auto('{url}')" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "ORDER BY id" in validation["direct_sql"]
        assert "ORDER BY id" in validation["odd_sql"]


def test_ourairports_discovery_reads_both_snapshot_files_with_read_csv_auto() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert discover_sql.count("'read_csv_auto' AS reader") == 2
    assert f"'airports' AS name" in discover_sql
    assert f"'runways' AS name" in discover_sql
    assert f"'{AIRPORTS_URL}' AS path" in discover_sql
    assert f"'{RUNWAYS_URL}' AS path" in discover_sql
    assert "UNION ALL" in discover_sql


def test_ourairports_columns_hint_matches_published_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real OurAirports CSV header."""
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}

    airports_hints = tables["airports"]["columns_hint"]
    for column in [
        "id",
        "ident",
        "type",
        "name",
        "latitude_deg",
        "longitude_deg",
        "elevation_ft",
        "iso_country",
        "iso_region",
        "municipality",
        "scheduled_service",
        "icao_code",
        "iata_code",
        "gps_code",
        "local_code",
    ]:
        assert column in airports_hints

    runways_hints = tables["runways"]["columns_hint"]
    for column in [
        "id",
        "airport_ref",
        "airport_ident",
        "length_ft",
        "width_ft",
        "surface",
        "lighted",
        "closed",
        "le_ident",
        "le_heading_degT",
        "he_ident",
        "he_heading_degT",
    ]:
        assert column in runways_hints

    airports_warnings = "\n".join(tables["airports"]["warnings"]).casefold()
    assert "crowd-sourced" in airports_warnings
    assert "iata_code is null" in airports_warnings
    assert "daily" in airports_warnings

    runways_warnings = "\n".join(tables["runways"]["warnings"]).casefold()
    assert "surface is free text" in runways_warnings
    assert "frequently null" in runways_warnings
