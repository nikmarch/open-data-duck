from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.dams"
LAYER_URL = "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_Dams/FeatureServer/0"
QUERY_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1"
    "&outFields=OBJECTID%2CfederalId%2Cname%2Cstate%2CriverName%2CyearCompleted%2CnidHeight%2CnidStorage%2Clatitude%2Clongitude"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=5"
)
SELECTED_COLUMNS = [
    "objectid",
    "federal_id",
    "name",
    "state",
    "river_name",
    "year_completed",
    "nid_height",
    "nid_storage",
    "latitude",
    "longitude",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_dams_uses_bounded_arcgis_rest_facade() -> None:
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
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "arcgis"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::dams"
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": LAYER_URL}
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json(''{QUERY_URL}'')" in source["discovery"]["discover_sql"]
    assert "ORDER BY objectid' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "dams"
    assert table["ref"] == "odd.bts_ntad.latest.dams"
    assert any("attributes only" in item for item in table["ask_for"])
    assert any("publicHazardId" in item for item in table["ask_for"])
    assert any("returnGeometry=false" in warning for warning in table["warnings"])
    assert any("resultOffset" in warning and "maxRecordCount=2000" in warning for warning in table["warnings"])
    assert any("coded ids" in warning for warning in table["warnings"])
    assert any("acre-feet" in warning for warning in table["warnings"])
    assert any("dataUpdated" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert f"read_json('{QUERY_URL}')" in validation["direct_sql"]
    assert "returnGeometry=false" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert "FROM odd.bts_ntad.latest.dams" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    # The gate runs direct_sql on a bare runner, so the control query installs httpfs itself.
    assert validation["direct_sql"].lstrip().startswith("INSTALL httpfs;\nLOAD httpfs;")
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national transportation atlas database",
        "usace",
        "national inventory of dams",
        "federal_id",
        "nid_height",
        "nid_storage",
        "acre-feet",
    ]:
        assert fragment in metadata


def test_bts_ntad_dams_discover_sql_nested_path_has_no_semicolons() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    # The outer discovery query is one statement; the nested SQL path it returns
    # must not contain a statement delimiter or the source SQL validator rejects it.
    assert discover_sql.rstrip().count(";") <= 1
    nested_path = discover_sql[discover_sql.index("'WITH raw AS") : discover_sql.index("' AS path")]
    assert ";" not in nested_path
    assert nested_path.count("read_json(''") == 1
    assert nested_path.count("'')") == 1


def test_bts_ntad_dams_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert columns_hint["federal_id"].startswith("NID ID")
    assert "feet" in columns_hint["nid_height"]
    assert "acre-feet" in columns_hint["nid_storage"]
