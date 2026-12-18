from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdb.resale_flat_prices"
NAMESPACE = "odd.hdb.latest"
TABLE_REF = f"{NAMESPACE}.resale_flat_prices"
API_URL = (
    "https://data.gov.sg/api/action/datastore_search"
    "?resource_id=d_8b84c4ee58e3cfc0ece0d773c8ca6abc&limit=10000&sort=month%20desc%2C_id%20desc"
)
EXPECTED_COLUMNS = {
    "_id", "month", "town", "flat_type", "block", "street_name", "storey_range",
    "floor_area_sqm", "flat_model", "lease_commence_date", "remaining_lease", "resale_price",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_hdb_is_a_singapore_open_data_licence_datastore_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["license_url"] == "https://data.gov.sg/open-data-licence"
    assert "Housing & Development Board" in source["authority"]
    assert "Singapore Open Data Licence version 1.0" in source["attribution"]
    assert "Resale Flat Prices" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["resale_flat_prices"]


def test_hdb_discovery_reads_the_newest_bounded_slice() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'resale_flat_prices' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_json_auto(''{API_URL}'')" in discover_sql
    assert "unnest(result.records, recursive := true)" in discover_sql
    # data.gov.sg returns HTTP 413 above limit=10000.
    assert "limit=10000" in discover_sql
    for column in EXPECTED_COLUMNS:
        assert re.search(rf"\b{column}\b", discover_sql), column
    # The native source-SQL validator rejects semicolons, even inside string literals.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_hdb_discovery_path_parses_in_duckdb() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    con = duckdb.connect()
    [(name, reader, path)] = con.execute(discover_sql).fetchall()
    assert (name, reader) == ("resale_flat_prices", "sql")
    assert API_URL in path
    # Parse only; binding would hit the network.
    con.extract_statements(path)


def test_hdb_validation_pair_compares_the_newest_rows() -> None:
    [table] = _source()["tables"]
    assert table["ref"] == TABLE_REF
    assert table["rows_basis"] == "sample"
    [validation] = table["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"read_json_auto('{API_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "ORDER BY month DESC, _id DESC" in sql
        assert "LIMIT 5" in sql


def test_hdb_hints_cover_every_column_and_warn_about_the_slice() -> None:
    [table] = _source()["tables"]
    assert set(table["columns_hint"]) == EXPECTED_COLUMNS
    warnings = "\n".join(table["warnings"])
    assert "10,000" in warnings
    assert "HTTP 413" in warnings
    assert "not full history" in warnings
    assert "HTTP 429" in warnings
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
