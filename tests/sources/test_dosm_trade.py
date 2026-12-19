from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dosm.trade"
NAMESPACE = "odd.dosm.latest"
BASE_URL = "https://storage.dosm.gov.my/trade/"
# Tables whose Parquet stores date as TIMESTAMP_NS go through the sql reader so the
# facade exposes DATE; the index tables already store DATE and use read_parquet.
SQL_TABLES = {
    "trade_sitc_1d": ["date", "section", "exports", "imports"],
    "trade_headline": [
        "series", "date", "exports", "exports_domestic", "re_exports",
        "imports", "imports_retained", "total", "balance",
    ],
}
PARQUET_TABLES = {
    "tradeidx": [
        "date", "section", "exports_unit_value", "exports_volume",
        "imports_unit_value", "imports_volume", "terms_of_trade",
    ],
    "tradeidx_annual": [
        "date", "section", "exports_unit_value", "exports_volume",
        "imports_unit_value", "imports_volume", "terms_of_trade",
    ],
    "tradeidx_sa": ["date", "exports_volume_sa", "imports_volume_sa"],
}
ALL_TABLES = {**SQL_TABLES, **PARQUET_TABLES}
VALIDATION_SHAPES = {
    "trade_sitc_1d": (["date DESC", "section"], 12, "WHERE date >= DATE '2026-10-01'"),
    "trade_headline": (["date DESC", "series"], 9, "WHERE date >= DATE '2026-09-01'"),
    "tradeidx": (["date DESC", "section"], 12, "WHERE date >= DATE '2026-09-01'"),
    "tradeidx_annual": (["date DESC"], 6, "WHERE section = 'overall' AND date >= DATE '2020-01-01'"),
    "tradeidx_sa": (["date DESC"], 6, "WHERE date >= DATE '2025-07-01'"),
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_dosm_trade_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Department of Statistics Malaysia" in source["authority"]
    assert "OpenDOSM" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "open.dosm.gov.my/data-catalogue/trade_sitc_1d" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-parquet", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(ALL_TABLES)


def test_dosm_trade_discovery_reads_official_parquet_urls() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    for table_id in ALL_TABLES:
        assert f"SELECT '{table_id}' AS name" in discover_sql
        assert f"{BASE_URL}{table_id}.parquet" in discover_sql
    for table_id in SQL_TABLES:
        assert f"read_parquet(''{BASE_URL}{table_id}.parquet'')" in discover_sql
    for table_id in PARQUET_TABLES:
        assert f"'{BASE_URL}{table_id}.parquet' AS path" in discover_sql
    assert discover_sql.count("'sql' AS reader") == len(SQL_TABLES)
    assert discover_sql.count("'read_parquet' AS reader") == len(PARQUET_TABLES)
    # The TIMESTAMP_NS tables are cast to DATE so the facade is DATE everywhere.
    assert discover_sql.count("date::DATE AS date") == len(SQL_TABLES)
    assert discover_sql.count(";") == 1
    assert "storage.dosm.gov.my/trade/" in discover_sql
    assert "http://" not in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_dosm_trade_columns_hint_match_facade_columns() -> None:
    for table_id, columns in ALL_TABLES.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == columns
        assert table["columns_hint"]["date"].startswith("DATE ")
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0


def test_dosm_trade_validation_pairs_match_issue() -> None:
    for table_id, (order_by, limit, where) in VALIDATION_SHAPES.items():
        table = _table(table_id)
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit
        assert f"read_parquet('{BASE_URL}{table_id}.parquet')" in validation["direct_sql"]
        assert "LOAD httpfs;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_parquet" not in validation["odd_sql"]
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert where in validation[sql_field]
            assert f"ORDER BY {', '.join(order_by)}" in validation[sql_field]
            assert f"LIMIT {limit}" in validation[sql_field]

    # The direct side casts TIMESTAMP_NS to DATE to match the facade; the facade does not.
    for table_id in SQL_TABLES:
        [validation] = _table(table_id)["validations"]
        assert "date::DATE AS date" in validation["direct_sql"]
        assert "::DATE" not in validation["odd_sql"]
    for table_id in PARQUET_TABLES:
        [validation] = _table(table_id)["validations"]
        assert "::DATE" not in validation["direct_sql"]


def test_dosm_trade_warns_about_units_sections_and_series() -> None:
    sitc = _table("trade_sitc_1d")
    sitc_warnings = "\n".join(sitc["warnings"])
    assert "double-counts" in sitc_warnings
    assert "plain ringgit" in sitc_warnings
    assert "refreshed in place" in sitc_warnings
    for label in ("0 Food", "3 Mineral fuels", "7 Machinery and transport equipment", "overall"):
        assert label in sitc["columns_hint"]["section"]
    assert "RM, not RM million" in sitc["columns_hint"]["exports"]

    headline = _table("trade_headline")
    headline_warnings = "\n".join(headline["warnings"])
    assert "filter series" in headline_warnings
    assert "growth_mom starts in February 1990" in headline_warnings
    assert "balance" in headline_warnings
    for code in ("abs", "growth_mom", "growth_yoy"):
        assert code in headline["columns_hint"]["series"]
    assert "exports_domestic + re_exports" in headline["columns_hint"]["exports"]
    assert "imports_retained + re_exports" in headline["columns_hint"]["imports"]

    for table_id in ("tradeidx", "tradeidx_annual"):
        warnings = "\n".join(_table(table_id)["warnings"])
        assert "2015 = 100" in warnings
        assert "do not sum" in warnings
    assert "no section column" in "\n".join(_table("tradeidx_sa")["warnings"])
