from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.national-transit-map-stops"
TABLE_REF = "odd.bts_ntad.latest.national_transit_map_stops"
LAYER_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
    "NTAD_National_Transit_Map_Stops/FeatureServer/0"
)
OUT_FIELDS = [
    "OBJECTID",
    "ntd_id",
    "feed_id",
    "stop_id",
    "stop_name",
    "stop_desc",
    "stop_lat",
    "stop_lon",
    "zone_id",
    "stop_url",
    "stop_code",
    "location_type",
    "parent_station",
    "stop_timezone",
    "wheelchair_boarding",
    "level_id",
    "platform_code",
    "stop_type",
    "stop_type_text",
    "download_date",
]
SAMPLE_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1&outFields={'%2C'.join(OUT_FIELDS)}"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=10"
)
FACADE_COLUMNS = [field.lower() for field in OUT_FIELDS]
COMPARED_COLUMNS = (
    "objectid, ntd_id, feed_id, stop_id, stop_name, stop_lat, stop_lon, "
    "location_type, wheelchair_boarding, download_date"
)
# Mirrors ValidateSourceControlledSql in src/open_data_duck_extension.cpp.
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter",
    "insert", "update", "delete", "copy", "export", "import", "call",
    "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_national_transit_map_stops_declares_bounded_arcgis_facade() -> None:
    source = _load_source()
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
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "arcgis"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::national-transit-map-stops"
    assert source["release"]["latest"]["method"] == "static-arcgis-rest-query"
    assert source["release"]["latest"]["url"] == LAYER_URL
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert len(source["tables"]) == 1
    assert table["id"] == "national_transit_map_stops"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert validation["direct_sql"].startswith("INSTALL httpfs;\nLOAD httpfs;\n")
    assert f"read_json('{SAMPLE_URL}')" in validation["direct_sql"]
    assert "returnGeometry=false" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "LOAD httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert COMPARED_COLUMNS in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national transit database",
        "gtfs",
        "cc-by-3.0",
        "attribution required",
        "returngeometry=false",
        "673,000",
        "unique only within a feed_id",
    ]:
        assert fragment in metadata


def test_bts_ntad_national_transit_map_stops_discovery_is_sql_reader_with_escaped_url() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert "'national_transit_map_stops' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_json(''{SAMPLE_URL}'')" in discover_sql
    assert "ORDER BY objectid' AS path" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")


def test_bts_ntad_national_transit_map_stops_discovery_avoids_native_blocked_tokens() -> None:
    source = _load_source()
    tokens = set(re.findall(r"[a-z0-9_]+", source["discovery"]["discover_sql"].lower()))
    assert tokens.isdisjoint(NATIVE_BLOCKED_TOKENS)


def test_bts_ntad_national_transit_map_stops_discovery_path_parses_offline() -> None:
    source = _load_source()
    con = duckdb.connect()
    rows = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert len(rows) == 1
    name, reader, path = rows[0]
    assert name == "national_transit_map_stops"
    assert reader == "sql"
    assert path.count("'") == 2
    assert SAMPLE_URL in path
    for column in FACADE_COLUMNS:
        assert f" AS {column}" in path
    # Replace the remote reader with a local literal so the SELECT shape parses without network access.
    offline_path = path.replace(
        f"read_json('{SAMPLE_URL}')",
        "(SELECT [{'attributes': {"
        + ", ".join(f"'{field}': NULL" for field in OUT_FIELDS)
        + "}}] AS features)",
    )
    columns = [row[0] for row in con.execute(f"DESCRIBE {offline_path}").fetchall()]
    assert columns == FACADE_COLUMNS


def test_bts_ntad_national_transit_map_stops_columns_hint_cover_facade_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == FACADE_COLUMNS
