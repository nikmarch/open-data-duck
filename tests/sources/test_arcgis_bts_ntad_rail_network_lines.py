from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.rail-network-lines"
LAYER_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
    "NTAD_North_American_Rail_Network_Lines/FeatureServer/0"
)
QUERY_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1"
    "&outFields=OBJECTID%2CFRAARCID%2CFRFRANODE%2CTOFRANODE%2CSTFIPS%2CCNTYFIPS%2CSTATEAB%2CCOUNTRY"
    "%2CRROWNER1%2CSUBDIV%2CTRACKS%2CNET%2CMILES%2CKM"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=5"
)
SELECTED_COLUMNS = [
    "objectid",
    "fraarcid",
    "frfranode",
    "tofranode",
    "stfips",
    "cntyfips",
    "stateab",
    "country",
    "rrowner1",
    "subdiv",
    "tracks",
    "net",
    "miles",
    "km",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_rail_network_lines_uses_bounded_arcgis_rest_facade() -> None:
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
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::north-american-rail-network-lines"
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": LAYER_URL}
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json(''{QUERY_URL}'')" in source["discovery"]["discover_sql"]
    assert "ORDER BY objectid' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "rail_network_lines"
    assert table["ref"] == "odd.bts_ntad.latest.rail_network_lines"
    assert any("attributes only" in item for item in table["ask_for"])
    assert any("NET = 'M'" in item for item in table["ask_for"])
    assert any("returnGeometry=false" in warning for warning in table["warnings"])
    assert any("resultOffset" in warning and "maxRecordCount=2000" in warning for warning in table["warnings"])
    assert any("per-arc" in warning for warning in table["warnings"])
    assert any("geometry" in warning.casefold() for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert f"read_json('{QUERY_URL}')" in validation["direct_sql"]
    assert "returnGeometry=false" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert "FROM odd.bts_ntad.latest.rail_network_lines" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national transportation atlas database",
        "federal railroad administration",
        "north american rail network",
        "fraarcid",
        "rrowner1",
        "subdiv",
        "main line",
    ]:
        assert fragment in metadata


def test_bts_ntad_rail_network_lines_discover_sql_is_single_statement_with_no_semicolons() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"].strip()
    assert discover_sql.endswith("' AS path;")
    assert ";" not in discover_sql.rstrip(";")
    assert discover_sql.count("read_json(''") == 1
    # The nested SQL string parses as one statement once DuckDB evaluates the outer discovery query.
    con = duckdb.connect()
    name, reader, path = con.execute(discover_sql).fetchone()
    assert name == "rail_network_lines"
    assert reader == "sql"
    assert path.count(";") == 0
    assert path.startswith("WITH raw AS (")
    assert path.rstrip().endswith("ORDER BY objectid")
    assert f"read_json('{QUERY_URL}')" in path


def test_bts_ntad_rail_network_lines_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert columns_hint["net"].startswith("Network class code")
    for code in ("M main line", "I industrial", "O other"):
        assert code in columns_hint["net"]
    assert "per arc" in columns_hint["miles"]
    assert "per arc" in columns_hint["km"]
