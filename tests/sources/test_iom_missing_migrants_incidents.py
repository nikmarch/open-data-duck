from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "iom_missing_migrants.incidents"
NAMESPACE = "odd.iom_missing_migrants.latest"
REF = f"{NAMESPACE}.incidents"
CSV_URL = (
    "https://data.humdata.org/dataset/fc59785a-31d2-4018-aac7-6b9f619ae8ec/resource/"
    "99078436-9c4a-473b-a073-428304a9cf8a/download/iom-missing-migrants-project-data.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
UPSTREAM_COLUMNS = (
    "web_id, region, reported_date, number_dead, number_missing, total_dead_and_missing,"
    " number_of_survivors, number_of_female, number_of_male, number_of_children, cause_death,"
    " country_of_incident, location_description, unsd_geographic_grouping, location_coodinates,"
    " migration_route, information_source, url, source_quality, region_origin, country_origin"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_iom_missing_migrants_is_a_keyless_attribution_licensed_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("International Organization for Migration (IOM)")
    assert "SDG indicator 10.7.3" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0 / CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["incidents"]


def test_iom_missing_migrants_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("incidents", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path
    assert "CAST(replace(total_dead_and_missing, ',', '') AS INTEGER) AS total_dead_and_missing" in path
    assert "location_coodinates AS location_coordinates" in path


def test_iom_missing_migrants_facade_casts_counts_and_splits_coordinates() -> None:
    path = _discovery_row()[2]
    sample = (
        "(VALUES ('2014.MMP00259', 'South-eastern Asia', '2014-12-31', NULL, '750', '1,022', NULL, NULL, NULL,"
        " '250', 'Mixed or unknown', 'Myanmar', 'Departed from Arakan' || chr(10), 'South-eastern Asia',"
        " '14.60759586, 93.21449103', NULL, 'UNHCR', 'http://bit.ly/1G6YUEZ', '4', 'South-eastern Asia',"
        " 'Unknown'), ('2020.MMP0001', 'Mediterranean', '2020-01-02', '1', '-3', '1', NULL, NULL, NULL, NULL,"
        f" 'Drowning', 'Libya', 'At sea', 'Northern Africa', NULL, 'Central Mediterranean', 'IOM', NULL, '1',"
        f" 'Unknown', 'Unknown')) AS t({UPSTREAM_COLUMNS})"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    rows = duckdb.connect().execute(
        "SELECT reported_date::VARCHAR, number_dead, number_missing, total_dead_and_missing, number_of_children,"
        " location_description, latitude, longitude, source_quality"
        f" FROM ({local_sql}) ORDER BY reported_date"
    ).fetchall()

    assert rows == [
        ("2014-12-31", None, 750, 1022, 250, "Departed from Arakan", 14.60759586, 93.21449103, 4),
        # Negative missing counts are upstream corrections and stay as published.
        ("2020-01-02", 1, -3, 1, None, "At sea", None, None, 1),
    ]


def test_iom_missing_migrants_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    for column in ("web_id", "total_dead_and_missing", "latitude", "longitude", "location_coordinates"):
        assert column in table["columns_hint"]

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["reported_date", "web_id"]
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{CSV_URL}', all_varchar = true)" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    tail = lambda sql: sql[sql.index("ORDER BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_iom_missing_migrants_warnings_cover_data_quality_quirks() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])
    assert "web_id is not unique" in warnings
    assert "negative" in warnings
    assert "minimum estimates" in warnings
    assert "in place every week" in warnings
    assert "ucdp.ged" in warnings
