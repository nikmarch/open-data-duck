from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.hud.lihtc-properties"
TABLE_REF = "odd.arcgis_hud_lihtc.latest.lihtc_properties"
SERVICE_URL = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/LIHTC/FeatureServer/0"
SAMPLE_QUERY = (
    f"{SERVICE_URL}/query?f=json&where=PROJ_ST%3D%27AK%27"
    "&outFields=HUD_ID%2CPROJECT%2CPROJ_CTY%2CPROJ_ST%2CPROJ_ZIP%2CN_UNITS%2CLI_UNITS%2CYR_PIS%2CYR_ALLOC"
    "&returnGeometry=false&orderByFields=HUD_ID&resultRecordCount=25"
)
SELECTED_COLUMNS = [
    "hud_id",
    "project",
    "project_city",
    "project_state",
    "project_zip",
    "total_units",
    "low_income_units",
    "year_placed_in_service",
    "year_allocated",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_hud_lihtc_declares_bounded_arcgis_rest_facade() -> None:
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
    assert source["license_url"] == "https://www.hud.gov/program_offices/open_government"
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": SERVICE_URL}
    assert source["discovery"]["namespace"] == "odd.arcgis_hud_lihtc.latest"
    assert table["id"] == "lihtc_properties"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["hud_id"]
    assert validation["limit"] == 5
    assert f"read_json('{SAMPLE_QUERY}')" in validation["direct_sql"]
    assert "returnGeometry=false" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "LOAD httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY hud_id" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "low-income housing tax credit",
        "housing and urban development",
        "8888",
        "9999",
        "maxrecordcount=2000",
        "returngeometry=false",
        "proj_st='ak'",
    ]:
        assert fragment in metadata


def test_hud_lihtc_discovery_row_is_escaped_sql_reader() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert "'lihtc_properties' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_json(''{SAMPLE_QUERY}'')" in discover_sql
    assert "ORDER BY hud_id' AS path" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    for column in SELECTED_COLUMNS:
        assert f" AS {column}" in discover_sql


def test_hud_lihtc_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert "8888" in columns_hint["year_placed_in_service"]
    assert "9999" in columns_hint["year_allocated"]
