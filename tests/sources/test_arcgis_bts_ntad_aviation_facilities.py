from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.aviation-facilities"
LAYER_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_Aviation_Facilities/FeatureServer/0"
)
QUERY_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1"
    "&outFields=OBJECTID%2CSITE_NO%2CARPT_ID%2CARPT_NAME%2CSITE_TYPE_CODE%2CSTATE_CODE%2CCITY%2CLAT_DECIMAL%2CLONG_DECIMAL"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=5"
)
SELECTED_COLUMNS = [
    "objectid",
    "site_no",
    "arpt_id",
    "arpt_name",
    "site_type_code",
    "state_code",
    "city",
    "lat_decimal",
    "long_decimal",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_aviation_facilities_uses_bounded_arcgis_rest_facade() -> None:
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
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::aviation-facilities"
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": LAYER_URL}
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json(''{QUERY_URL}'')" in source["discovery"]["discover_sql"]
    assert "ORDER BY objectid' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "aviation_facilities"
    assert table["ref"] == "odd.bts_ntad.latest.aviation_facilities"
    assert any("attributes only" in item for item in table["ask_for"])
    assert any("SITE_TYPE_CODE" in item for item in table["ask_for"])
    assert any("returnGeometry=false" in warning for warning in table["warnings"])
    assert any("resultOffset" in warning and "maxRecordCount=2000" in warning for warning in table["warnings"])
    assert any("28-day" in warning for warning in table["warnings"])
    assert any("flight planning" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert f"read_json('{QUERY_URL}')" in validation["direct_sql"]
    assert "returnGeometry=false" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert "FROM odd.bts_ntad.latest.aviation_facilities" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national transportation atlas database",
        "faa",
        "nasr",
        "heliport",
        "arpt_id",
        "site_type_code",
        "lat_decimal",
    ]:
        assert fragment in metadata


def test_bts_ntad_aviation_facilities_discover_sql_nested_path_has_no_semicolons() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    # The outer discovery query is one statement; the nested SQL path it returns
    # must not contain a statement delimiter or the source SQL validator rejects it.
    assert discover_sql.rstrip().count(";") <= 1
    nested_path = discover_sql[discover_sql.index("'WITH raw AS") : discover_sql.index("' AS path")]
    assert ";" not in nested_path
    assert nested_path.count("read_json(''") == 1
    assert nested_path.count("'')") == 1


def test_bts_ntad_aviation_facilities_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert columns_hint["site_type_code"].startswith("Facility type code")
    for code in ("A airport", "H heliport", "S seaplane base", "G gliderport", "B balloonport", "U ultralight"):
        assert code in columns_hint["site_type_code"]
