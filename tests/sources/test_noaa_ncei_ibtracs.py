from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "noaa.ncei.ibtracs"
CSV_BASE = (
    "https://www.ncei.noaa.gov/data/international-best-track-archive-for-climate-stewardship-ibtracs"
    "/v04r01/access/csv/"
)
LAST3YEARS_URL = CSV_BASE + "ibtracs.last3years.list.v04r01.csv"
ALL_URL = CSV_BASE + "ibtracs.ALL.list.v04r01.csv"
TABLE_REFS = {
    "tracks_all": "odd.noaa_ibtracs.latest.tracks_all",
    "tracks_last3years": "odd.noaa_ibtracs.latest.tracks_last3years",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_ibtracs_declares_two_versioned_csv_facades() -> None:
    source = _source()
    tables = _tables()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-versioned-csv"
    assert source["release"]["latest"]["url"] == CSV_BASE
    assert source["release"]["pinned"] == {"duckdb_setting": "noaa_ibtracs_version", "example": "v04r01"}
    assert source["discovery"]["namespace"] == "odd.noaa_ibtracs.latest"

    assert set(tables) == set(TABLE_REFS)
    for table_id, table_ref in TABLE_REFS.items():
        table = tables[table_id]
        assert table["ref"] == table_ref
        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        assert validation["id"] == table_ref
        assert validation["source_release"] == "v04r01"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert f"FROM {table_ref}" in validation["odd_sql"]
        assert "header = true, all_varchar = true" in validation["direct_sql"]


def test_ibtracs_validation_pairs_read_the_matching_file() -> None:
    tables = _tables()

    last3 = tables["tracks_last3years"]["validations"][0]
    assert f"read_csv('{LAST3YEARS_URL}'" in last3["direct_sql"]
    # Row 2 of every IBTrACS CSV is a units row with a blank SID; both sides must drop it.
    assert "WHERE SID <> ' '" in last3["direct_sql"]
    assert "WHERE SID <> ' '" in last3["odd_sql"]
    assert last3["order_by"] == ["ISO_TIME DESC", "SID"]

    tracks_all = tables["tracks_all"]["validations"][0]
    assert f"read_csv('{ALL_URL}'" in tracks_all["direct_sql"]
    # The ALL file is ~730k rows; the pair pins one storm so the comparison stays bounded and stable.
    assert "WHERE SID = '2005236N23285'" in tracks_all["direct_sql"]
    assert "WHERE SID = '2005236N23285'" in tracks_all["odd_sql"]
    assert tracks_all["order_by"] == ["ISO_TIME"]


def test_ibtracs_discovery_emits_both_files_with_all_varchar() -> None:
    """Blank IBTrACS values are a single space, so the facade must read every
    column as text exactly like the direct control SQL."""
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'read_csv' AS reader" in discover_sql
    assert "'ibtracs.last3years.list.{release}.csv' AS file_name" in discover_sql
    assert "'ibtracs.ALL.list.{release}.csv' AS file_name" in discover_sql
    assert (
        "'https://www.ncei.noaa.gov/data/international-best-track-archive-for-climate-stewardship-ibtracs/"
        "{release}/access/csv/' || file_name AS path"
    ) in discover_sql

    sql_literal = "'{\"header\":true,\"all_varchar\":true}' AS reader_options"
    assert sql_literal in discover_sql
    assert json.loads('{"header":true,"all_varchar":true}') == {"header": True, "all_varchar": True}


def test_ibtracs_columns_hint_matches_published_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real IBTrACS header token."""
    tables = _tables()
    core_columns = [
        "SID",
        "SEASON",
        "BASIN",
        "NAME",
        "ISO_TIME",
        "NATURE",
        "LAT",
        "LON",
        "WMO_WIND",
        "WMO_PRES",
        "WMO_AGENCY",
        "TRACK_TYPE",
        "USA_SSHS",
        "USA_WIND",
        "USA_PRES",
    ]
    for table in tables.values():
        hints = table["columns_hint"]
        for column in core_columns:
            assert column in hints
        assert all(column == column.upper() for column in hints)

        warnings = "\n".join(table["warnings"]).casefold()
        assert "units row" in warnings
        assert "single space" in warnings
        assert "all_varchar" in warnings
        assert "nullif" in warnings

    last3_hints = tables["tracks_last3years"]["columns_hint"]
    for column in ["NUMBER", "SUBBASIN", "DIST2LAND", "LANDFALL", "USA_R34_NE"]:
        assert column in last3_hints

    all_warnings = "\n".join(tables["tracks_all"]["warnings"]).casefold()
    assert "333 mb" in all_warnings
    assert "tracks_last3years" in all_warnings
