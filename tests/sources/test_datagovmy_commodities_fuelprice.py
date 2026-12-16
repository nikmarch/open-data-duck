from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "datagovmy.commodities.fuelprice"
NAMESPACE = "odd.datagovmy.latest"
TABLE_REF = f"{NAMESPACE}.fuelprice"
PARQUET_URL = "https://storage.data.gov.my/commodities/fuelprice.parquet"
EXPECTED_COLUMNS = {
    "series_type", "date", "ron95", "ron97", "diesel", "diesel_eastmsia",
    "ron95_budi95", "ron95_skps", "diesel_skds", "diesel_budi",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fuelprice_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Ministry of Finance Malaysia" in source["authority"]
    assert "data.gov.my" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["fuelprice"]


def test_fuelprice_discovery_reads_the_official_storage_parquet() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'fuelprice' AS name" in discover_sql
    assert "'read_parquet' AS reader" in discover_sql
    assert f"'{PARQUET_URL}' AS path" in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_fuelprice_validation_pair_is_pinned_and_filters_series_type() -> None:
    [table] = _source()["tables"]
    assert table["ref"] == TABLE_REF
    [validation] = table["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"read_parquet('{PARQUET_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "series_type = 'level'" in sql
        # Both ends of the date range are pinned so weekly refreshes do not change the result.
        assert "date BETWEEN DATE '2026-11-01' AND DATE '2026-12-10'" in sql
        assert "ORDER BY date DESC" in sql
        assert "LIMIT 5" in sql


def test_fuelprice_hints_cover_every_column_and_warn_about_series_type() -> None:
    [table] = _source()["tables"]
    assert set(table["columns_hint"]) == EXPECTED_COLUMNS
    warnings = "\n".join(table["warnings"])
    assert "series_type" in warnings
    assert "NULL before" in warnings
    assert any("series_type" in item or "price level" in item for item in table["ask_for"])
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
