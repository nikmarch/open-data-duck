from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.national-tunnel-inventory"
LAYER_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_National_Tunnel_Inventory/FeatureServer/0"
)
QUERY_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1"
    "&outFields=OBJECTID%2Ctunnel_number_i1%2Ctunnel_name_i2%2Cstate_code_i3%2Cyear%2Cyear_built_a1"
    "%2Ctunnel_length_g1%2Cadt_a4%2Cportal_latitude_i13%2Cportal_longitude_i14"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=5"
)
SELECTED_COLUMNS = [
    "objectid",
    "tunnel_number",
    "tunnel_name",
    "state_code",
    "data_year",
    "year_built",
    "tunnel_length_ft",
    "adt",
    "portal_latitude",
    "portal_longitude",
]
# Mirrors the native source-controlled SQL validator token blocklist.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete", "copy",
    "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_national_tunnel_inventory_uses_bounded_arcgis_rest_facade() -> None:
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
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::national-tunnel-inventory"
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": LAYER_URL}
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json(''{QUERY_URL}'')" in source["discovery"]["discover_sql"]
    assert "ORDER BY objectid' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "national_tunnel_inventory"
    assert table["ref"] == "odd.bts_ntad.latest.national_tunnel_inventory"
    assert any("attributes only" in item for item in table["ask_for"])
    assert any("state FIPS" in item for item in table["ask_for"])
    assert any("returnGeometry=false" in warning for warning in table["warnings"])
    assert any("580 features" in warning and "maxRecordCount=2000" in warning for warning in table["warnings"])
    assert any("truncated at 31 characters" in warning for warning in table["warnings"])
    assert any("coding guide" in warning for warning in table["warnings"])
    assert any("federal_agency" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert f"read_json('{QUERY_URL}')" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert "FROM odd.bts_ntad.latest.national_tunnel_inventory" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert validation["direct_sql"].lstrip().startswith("INSTALL httpfs;\nLOAD httpfs;")
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "federal highway administration",
        "national tunnel inventory",
        "national transportation atlas database",
        "tunnel_number",
        "fips",
        "feet",
    ]:
        assert fragment in metadata


def test_bts_ntad_national_tunnel_inventory_discover_sql_is_validator_safe() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.rstrip().count(";") <= 1
    nested_path = discover_sql[discover_sql.index("'WITH raw AS") : discover_sql.index("' AS path")]
    assert ";" not in nested_path
    assert nested_path.count("read_json(''") == 1
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS


def test_bts_ntad_national_tunnel_inventory_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert "FIPS" in columns_hint["state_code"]
    assert "feet" in columns_hint["tunnel_length_ft"]
