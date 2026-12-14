from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.hud.fmr"
TABLE_REF = "odd.arcgis_hud_fmr.latest.fair_market_rents"
SERVICE_URL = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/Fair_Market_Rents/FeatureServer/0"
OUT_FIELDS = "outFields=FMR_CODE%2CFMR_AREANAME%2CFMR_0BDR%2CFMR_1BDR%2CFMR_2BDR%2CFMR_3BDR%2CFMR_4BDR"
PAGE_QUERY = (
    f"{SERVICE_URL}/query?f=json&where=1%3D1&{OUT_FIELDS}"
    "&returnGeometry=false&orderByFields=FMR_CODE&resultRecordCount=1000&resultOffset={offset}"
)
VALIDATION_QUERY = (
    f"{SERVICE_URL}/query?f=json&where=FMR_CODE+LIKE+%27METRO11260%25%27+OR+FMR_CODE+LIKE+%27METRO21820%25%27"
    f"&{OUT_FIELDS}&returnGeometry=false&orderByFields=FMR_CODE"
)
SELECTED_COLUMNS = ["fmr_code", "fmr_area_name", "fmr_0br", "fmr_1br", "fmr_2br", "fmr_3br", "fmr_4br"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete", "copy",
    "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_hud_fmr_declares_arcgis_rest_facade() -> None:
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
    assert source["discovery"]["namespace"] == "odd.arcgis_hud_fmr.latest"
    assert table["id"] == "fair_market_rents"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["fmr_code"]
    assert validation["limit"] == 5
    assert f"read_json('{VALIDATION_QUERY}')" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "LOAD httpfs" not in validation["odd_sql"]
    assert "WHERE fmr_code LIKE 'METRO11260%' OR fmr_code LIKE 'METRO21820%'" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY fmr_code" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "fair market rent",
        "housing and urban development",
        "maxrecordcount=1000",
        "returngeometry=false",
        "no fiscal-year column",
        "2025-09-30",
        "1.15",
    ]:
        assert fragment in metadata


def test_hud_fmr_discovery_reads_every_page() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert "'fair_market_rents' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    for offset in (0, 1000, 2000, 3000):
        assert f"''{PAGE_QUERY.format(offset=offset)}''" in discover_sql
    assert "ORDER BY fmr_code' AS path" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert "outFields=*" not in discover_sql
    for column in SELECTED_COLUMNS:
        assert f" AS {column}" in discover_sql


def test_hud_fmr_source_sql_avoids_native_blocked_tokens() -> None:
    source = _load_source()
    tokens = set(re.findall(r"[A-Za-z0-9_]+", source["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS


def test_hud_fmr_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    assert list(source["tables"][0]["columns_hint"]) == SELECTED_COLUMNS
