from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.faf5-network-links"
LAYER_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
    "NTAD_Freight_Analysis_Framework_Network_Links/FeatureServer/0"
)
QUERY_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1"
    "&outFields=OBJECTID%2CID%2CLENGTH%2CClass_Description%2CRoad_Name%2CSTATE%2CSTFIPS%2CCounty_Name"
    "%2CFAFZONE%2CF_Class%2CFacility_Type%2CNHS%2CNHFN%2CAB_Lanes%2CSpeed_Limit%2CVERSION"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=5"
)
SELECTED_COLUMNS = [
    "objectid",
    "link_id",
    "length_miles",
    "class_description",
    "road_name",
    "state",
    "stfips",
    "county_name",
    "fafzone",
    "f_class",
    "facility_type",
    "nhs",
    "nhfn",
    "ab_lanes",
    "speed_limit",
    "version",
]
CODED_INTEGER_COLUMNS = ["fafzone", "f_class", "facility_type", "nhs", "nhfn", "ab_lanes", "speed_limit"]
# Mirrors the native ValidateSourceControlledSql blocklist (alphanumeric tokenizer).
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_faf5_network_links_uses_bounded_arcgis_rest_facade() -> None:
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
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::freight-analysis-framework-faf5-network-links"
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": LAYER_URL}
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json(''{QUERY_URL}'')" in source["discovery"]["discover_sql"]
    assert "ORDER BY objectid' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "faf5_network_links"
    assert table["ref"] == "odd.bts_ntad.latest.faf5_network_links"
    assert any("attributes only" in item for item in table["ask_for"])
    assert any("NHFN" in item for item in table["ask_for"])
    assert any("returnGeometry=false" in warning for warning in table["warnings"])
    assert any("resultOffset" in warning and "maxRecordCount=2000" in warning for warning in table["warnings"])
    assert any("487,394" in warning for warning in table["warnings"])
    assert any("network only" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert f"read_json('{QUERY_URL}')" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert "FROM odd.bts_ntad.latest.faf5_network_links" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert validation["direct_sql"].lstrip().startswith("INSTALL httpfs;\nLOAD httpfs;")
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in ["freight analysis framework", "fhwa", "national transportation atlas database", "link_id", "miles"]:
        assert fragment in metadata


def test_bts_ntad_faf5_coded_columns_are_cast_on_both_sides() -> None:
    # All-null coded columns in a 5-row sample otherwise get DuckDB type "NULL";
    # the facade and the control query must cast them identically.
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    direct_sql = source["tables"][0]["validations"][0]["direct_sql"]
    for column in CODED_INTEGER_COLUMNS:
        pattern = rf"CAST\(feature\.attributes\.\w+ AS INTEGER\) AS {column},?\n"
        assert re.search(pattern, discover_sql), column
        assert re.search(pattern, direct_sql), column


def test_bts_ntad_faf5_discover_sql_passes_native_sandbox() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.rstrip().count(";") <= 1
    nested_path = discover_sql[discover_sql.index("'WITH raw AS") : discover_sql.index("' AS path")]
    assert ";" not in nested_path
    assert nested_path.count("read_json(''") == 1
    assert nested_path.count("'')") == 1
    tokens = set(re.findall(r"[a-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS


def test_bts_ntad_faf5_columns_hint_cover_selected_columns() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert "FAF5 link-level flow" in columns_hint["link_id"]
    assert "miles" in columns_hint["length_miles"]
