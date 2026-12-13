from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "usgs.mrds.deposits"
NAMESPACE = "odd.usgs_mrds.latest"
ZIP_URL = "https://mrdata.usgs.gov/mrds/mrds-csv.zip"
CSV_PATH = f"zip://{ZIP_URL}/mrds.csv"
LICENSE_URL = "https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits"
SELECT_COLUMNS = "SELECT dep_id, site_name, state, county, latitude, longitude, commod1, dev_stat"
BLOCKED_SQL_TOKENS = {
    "attach", "load", "install", "create", "update", "delete", "insert", "drop", "alter",
    "call", "set", "copy", "pragma", "export", "import", "detach",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _only_table(source: dict) -> dict:
    assert len(source["tables"]) == 1
    return source["tables"][0]


def test_mrds_is_a_public_domain_latest_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == LICENSE_URL
    assert "public domain" in source["attribution"]
    assert "https://mrdata.usgs.gov/mrds/" in source["attribution"]
    assert {"name": "zipfs", "repository": "community"} in source["requirements"]["duckdb_extensions"]
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert "pinned" not in source["release"]


def test_mrds_discovery_exposes_one_read_csv_auto_table_over_the_zip_member() -> None:
    discovery = _source()["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    assert "'deposits' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{CSV_PATH}' AS path" in discover_sql
    assert discover_sql.count(";") == 1
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_mrds_deposits_facade_matches_issue_validation_pair() -> None:
    table = _only_table(_source())
    validation = table["validations"][0]

    assert table["id"] == "deposits"
    assert table["ref"] == f"{NAMESPACE}.deposits"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["dep_id"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{CSV_PATH}', header = true)" in validation["direct_sql"]
    assert "LOAD zipfs;" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert SELECT_COLUMNS in validation[sql_field]
        assert "WHERE state = 'Nevada' AND commod1 LIKE 'Gold%'" in validation[sql_field]
        assert "ORDER BY dep_id" in validation[sql_field]
        assert "LIMIT 5" in validation[sql_field]


def test_mrds_table_metadata_flags_legacy_free_text_commodities() -> None:
    table = _only_table(_source())

    for column in ("dep_id", "latitude", "longitude", "state", "county", "commod1", "dev_stat", "score"):
        assert column in table["columns_hint"]
    warnings = " ".join(table["warnings"])
    assert "2011" in warnings
    assert "LIKE" in warnings
    assert "FIPS" in warnings
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
