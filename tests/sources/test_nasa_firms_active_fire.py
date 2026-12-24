from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nasa.firms.active-fire"
NAMESPACE = "odd.nasa_firms.latest"
BASE = "https://firms.modaps.eosdis.nasa.gov/data/active_fire"
VIIRS_COLUMNS = {
    "latitude": "DOUBLE",
    "longitude": "DOUBLE",
    "bright_ti4": "DOUBLE",
    "scan": "DOUBLE",
    "track": "DOUBLE",
    "acq_date": "DATE",
    "acq_time": "VARCHAR",
    "satellite": "VARCHAR",
    "confidence": "VARCHAR",
    "version": "VARCHAR",
    "bright_ti5": "DOUBLE",
    "frp": "DOUBLE",
    "daynight": "VARCHAR",
}
MODIS_COLUMNS = {
    "latitude": "DOUBLE",
    "longitude": "DOUBLE",
    "brightness": "DOUBLE",
    "scan": "DOUBLE",
    "track": "DOUBLE",
    "acq_date": "DATE",
    "acq_time": "VARCHAR",
    "satellite": "VARCHAR",
    "confidence": "BIGINT",
    "version": "VARCHAR",
    "bright_t31": "DOUBLE",
    "frp": "DOUBLE",
    "daynight": "VARCHAR",
}
TABLES = {
    "viirs_noaa20_7d": {
        "url": f"{BASE}/noaa-20-viirs-c2/csv/J1_VIIRS_C2_Global_7d.csv",
        "columns": VIIRS_COLUMNS,
        "order_by": ["confidence"],
    },
    "viirs_noaa21_7d": {
        "url": f"{BASE}/noaa-21-viirs-c2/csv/J2_VIIRS_C2_Global_7d.csv",
        "columns": VIIRS_COLUMNS,
        "order_by": ["daynight"],
    },
    "modis_7d": {
        "url": f"{BASE}/modis-c6.1/csv/MODIS_C6_1_Global_7d.csv",
        "columns": MODIS_COLUMNS,
        "order_by": ["satellite"],
    },
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discover_rows() -> dict[str, tuple[str, str, dict]]:
    """Parse the static discover_sql UNION into name -> (reader, path, options)."""
    discover_sql = _source()["discovery"]["discover_sql"]
    pattern = re.compile(
        r"SELECT '(?P<name>[a-z0-9_]+)' AS name,\s+'(?P<reader>[a-z_]+)' AS reader,\s+"
        r"'(?P<path>[^']+)' AS path,\s+NULL AS layer,\s+'(?P<options>\{.*?\}\})' AS reader_options",
        re.S,
    )
    return {
        match["name"]: (match["reader"], match["path"], json.loads(match["options"]))
        for match in pattern.finditer(discover_sql)
    }


def test_nasa_firms_declares_three_keyless_rolling_csv_facades() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"][0] == "weather-climate-hazards"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "earthdata.nasa.gov" in source["license_url"]
    assert "NASA LANCE FIRMS" in source["attribution"]
    assert source["release"]["latest"]["url"] == TABLES["viirs_noaa20_7d"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_nasa_firms_discovery_pins_types_and_keeps_acq_time_text() -> None:
    rows = _discover_rows()

    assert list(rows) == list(TABLES)
    for table_id, expected in TABLES.items():
        reader, path, options = rows[table_id]
        assert reader == "read_csv"
        assert path == expected["url"]
        assert options["header"] is True
        assert options["columns"] == expected["columns"]
        assert options["columns"]["acq_time"] == "VARCHAR"
        assert "MAP_KEY" not in path


def test_nasa_firms_columns_hint_matches_published_header() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so hints must list the published FIRMS CSV columns in file order."""
    for table_id, table in _tables().items():
        assert list(table["columns_hint"]) == list(TABLES[table_id]["columns"])


def test_nasa_firms_validations_are_floating_shape_checks() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert f"read_csv('{expected['url']}')" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "LOAD open_data_duck;" in validation["odd_sql"]

        # Rolling files: compare booleans and class labels, never raw counts.
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            select = sql.split("SELECT", 1)[1].split("FROM", 1)[0]
            assert "count(*) > 0" in select
            assert re.search(r"count\(\*\)\s+AS", select) is None
            assert f"GROUP BY {expected['order_by'][0]}" in sql


def test_nasa_firms_warnings_cover_pixels_static_sources_and_rolling_window() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"]).casefold()
        assert "pixel detections, not fires" in warnings
        assert "gas flares" in warnings
        assert "rolling" in warnings
        assert "acq_time" in warnings

    noaa20 = "\n".join(_tables()["viirs_noaa20_7d"]["warnings"]).casefold()
    assert "map_key" in noaa20
    assert "suomi-npp" in noaa20

    modis = "\n".join(_tables()["modis_7d"]["warnings"]).casefold()
    assert "0-100" in modis
    assert "1 km" in modis
