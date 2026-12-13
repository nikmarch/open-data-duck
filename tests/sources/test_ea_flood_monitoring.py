from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ea.flood-monitoring"
NAMESPACE = "odd.ea_flood_monitoring.latest"
STATIONS_URL = "https://environment.data.gov.uk/flood-monitoring/id/stations.csv?parameter=level&_limit=10000"
READINGS_URL = "https://environment.data.gov.uk/flood-monitoring/data/readings.csv?latest"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_ea_flood_monitoring_is_an_ogl_live_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Environment Agency" in source["authority"]
    assert source["attribution"] == (
        "this uses Environment Agency flood and river level data from the real-time data API (Beta)"
    )
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["stations", "latest_readings"]


def test_ea_flood_monitoring_validation_pairs_match_issue() -> None:
    for table_id, url, order_col in [
        ("stations", STATIONS_URL, "stationReference"),
        ("latest_readings", READINGS_URL, "measure"),
    ]:
        table = _table(table_id)
        validation = table["validations"][0]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == [order_col]
        assert validation["limit"] == 5
        assert f"read_csv_auto('{url}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert f"ORDER BY {order_col}" in validation[sql_field]
            assert "LIMIT 5" in validation[sql_field]


def test_ea_flood_monitoring_readings_validation_avoids_live_values() -> None:
    validation = _table("latest_readings")["validations"][0]

    for sql_field in ("direct_sql", "odd_sql"):
        select_clause = validation[sql_field].split("SELECT", 1)[1].split("FROM", 1)[0]
        assert select_clause.strip() == "measure"


def test_ea_flood_monitoring_discovery_reads_both_csv_endpoints() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("'read_csv_auto' AS reader") == 2
    assert f"'{STATIONS_URL}' AS path" in discover_sql
    assert f"'{READINGS_URL}' AS path" in discover_sql
    assert "_limit=10000" in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_ea_flood_monitoring_hints_cover_caveats() -> None:
    stations = _table("stations")
    readings = _table("latest_readings")

    for column in ["@id", "stationReference", "lat", "long", "measures", "parameter", "datumOffset"]:
        assert column in stations["columns_hint"]
    assert set(readings["columns_hint"]) == {"dateTime", "measure", "value"}

    station_warnings = "\n".join(stations["warnings"]).casefold()
    assert "pipe-joined" in station_warnings
    assert "_limit=10000" in station_warnings
    assert "england only" in station_warnings
    reading_warnings = "\n".join(readings["warnings"]).casefold()
    assert "live data" in reading_warnings
