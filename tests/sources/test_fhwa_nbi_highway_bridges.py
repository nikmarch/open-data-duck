from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fhwa.nbi.highway-bridges"
TABLE_REF = "odd.fhwa_nbi.latest.highway_bridges"
AK25_URL = "https://www.fhwa.dot.gov/bridge/nbi/2025/delimited/AK25.txt"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fhwa_nbi_declares_fixed_alaska_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-current-year-csv"
    assert source["release"]["latest"]["url"] == AK25_URL
    assert source["release"]["pinned"] == {"duckdb_setting": "fhwa_nbi_data_year", "example": "2025"}
    assert source["discovery"]["namespace"] == "odd.fhwa_nbi.latest"

    assert table["id"] == "highway_bridges"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["structure_number"]
    assert validation["limit"] == 5
    assert f"read_csv('{AK25_URL}', header = true, quote = '''', all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "WHERE BRIDGE_CONDITION = 'P'" in validation["direct_sql"]
    assert "WHERE BRIDGE_CONDITION = 'P'" in validation["odd_sql"]


def test_fhwa_nbi_discovery_passes_single_quote_text_qualifier() -> None:
    """NBI delimited files use a single quote as the text qualifier. The facade
    must carry that through `reader_options` so the replacement scan binds the
    same `quote` / `all_varchar` / `header` options as the direct control SQL."""
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'read_csv' AS reader" in discover_sql
    assert "'https://www.fhwa.dot.gov/bridge/nbi/' || data_year || '/delimited/AK' || data_year_short || '.txt' AS path" in discover_sql

    # The reader_options JSON literal is embedded in SQL with a doubled single
    # quote; once the SQL string is evaluated it must parse to a single quote.
    sql_literal = "'{\"header\":true,\"quote\":\"''\",\"all_varchar\":true}' AS reader_options"
    assert sql_literal in discover_sql
    evaluated = json.loads('{"header":true,"quote":"\'","all_varchar":true}')
    assert evaluated == {"header": True, "quote": "'", "all_varchar": True}


def test_fhwa_nbi_columns_hint_matches_published_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real NBI header token."""
    source = _source()
    table = source["tables"][0]
    hints = table["columns_hint"]

    for column in [
        "STATE_CODE_001",
        "STRUCTURE_NUMBER_008",
        "FACILITY_CARRIED_007",
        "LAT_016",
        "LONG_017",
        "YEAR_BUILT_027",
        "ADT_029",
        "DECK_COND_058",
        "SUPERSTRUCTURE_COND_059",
        "SUBSTRUCTURE_COND_060",
        "CULVERT_COND_062",
        "BRIDGE_CONDITION",
        "LOWEST_RATING",
        "DECK_AREA",
    ]:
        assert column in hints
    assert all(column == column.upper() for column in hints)

    warnings = "\n".join(table["warnings"]).casefold()
    assert "alaska 2025" in warnings
    assert "all_varchar" in warnings
    assert "single quote" in warnings
    assert "ddmmssss" in warnings
    assert "zip-only" in warnings
