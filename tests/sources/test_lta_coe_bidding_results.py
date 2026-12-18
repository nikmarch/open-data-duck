from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "lta.coe.bidding-results"
NAMESPACE = "odd.lta.latest"
TABLE_REF = f"{NAMESPACE}.coe_bidding_results"
API_URL = (
    "https://data.gov.sg/api/action/datastore_search"
    "?resource_id=d_69b3380ad7e51aff3a7dcc84eba52b8a&limit=10000"
)
EXPECTED_COLUMNS = {
    "_id", "month", "bidding_no", "vehicle_class",
    "quota", "bids_success", "bids_received", "premium",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_coe_is_a_singapore_open_data_licence_datastore_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["license_url"] == "https://data.gov.sg/open-data-licence"
    assert "Land Transport Authority" in source["authority"]
    assert "Singapore Open Data Licence version 1.0" in source["attribution"]
    assert "data.gov.sg" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["coe_bidding_results"]


def test_coe_discovery_reads_the_whole_resource_and_casts_counts() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'coe_bidding_results' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_json_auto(''{API_URL}'')" in discover_sql
    assert "unnest(result.records, recursive := true)" in discover_sql
    # Upstream writes some counts with thousands separators; strip them before casting.
    for column in ("quota", "bids_success", "bids_received", "premium"):
        assert f"CAST(replace({column}, '','', '''') AS INTEGER) AS {column}" in discover_sql
    # The native source-SQL validator rejects semicolons, even inside string literals.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_coe_validation_pair_is_pinned_to_a_published_exercise() -> None:
    [table] = _source()["tables"]
    assert table["ref"] == TABLE_REF
    [validation] = table["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"read_json_auto('{API_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "month = '2024-01'" in sql
        assert "ORDER BY vehicle_class" in sql
        assert "LIMIT 5" in sql


def test_coe_hints_cover_every_column_and_warn_about_categories() -> None:
    [table] = _source()["tables"]
    assert set(table["columns_hint"]) == EXPECTED_COLUMNS
    warnings = "\n".join(table["warnings"])
    assert "across categories" in warnings
    assert "May 2022" in warnings
    assert "thousands separators" in warnings
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
