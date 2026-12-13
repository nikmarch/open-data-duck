from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.gazetteer"
NAMESPACE = "odd.census_gazetteer.latest"
BASE_URL = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2026_Gazetteer/"
MEMBERS = {
    "counties": "2026_Gaz_counties_national",
    "places": "2026_Gaz_place_national",
    "zctas": "2026_Gaz_zcta_national",
}
AREA_POINT_COLUMNS = {
    "ALAND": "BIGINT",
    "AWATER": "BIGINT",
    "ALAND_SQMI": "DOUBLE",
    "AWATER_SQMI": "DOUBLE",
    "INTPTLAT": "DOUBLE",
    "INTPTLONG": "DOUBLE",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _member_path(table_id: str) -> str:
    member = MEMBERS[table_id]
    return f"zip://{BASE_URL}{member}.zip/{member}.txt"


def test_census_gazetteer_is_a_pinned_2026_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.census.gov/about/policies/open-gov/open-data.html"
    assert "2026 Gazetteer Files" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["counties", "places", "zctas"]


def test_census_gazetteer_validation_pairs_use_pipe_delim_and_facades() -> None:
    for table in _source()["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["source_release"] == "2026"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 3
        assert f"'{_member_path(table['id'])}'" in validation["direct_sql"]
        assert "delim = '|'" in validation["direct_sql"]
        assert "'INTPTLONG': 'DOUBLE'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "LIMIT 3" in validation["odd_sql"]


def test_census_gazetteer_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == ["counties", "places", "zctas"]
    for name, reader, path, layer, reader_options in rows:
        assert (reader, path, layer) == ("read_csv", _member_path(name), None)
        options = json.loads(reader_options)
        assert options["delim"] == "|"
        assert options["header"] is True
        columns = options["columns"]
        assert columns["GEOID"] == "VARCHAR"
        for column, column_type in AREA_POINT_COLUMNS.items():
            assert columns[column] == column_type


def test_census_gazetteer_columns_hint_matches_reader_columns() -> None:
    source = _source()
    rows = duckdb.connect().execute(source["discovery"]["discover_sql"].rstrip().rstrip(";")).fetchall()
    columns_by_table = {row[0]: list(json.loads(row[4])["columns"]) for row in rows}

    for table in source["tables"]:
        assert list(table["columns_hint"]) == columns_by_table[table["id"]]
        warnings = "\n".join(table["warnings"]).casefold()
        assert "pipe-delimited" in warnings
        assert "not centroids" in warnings
