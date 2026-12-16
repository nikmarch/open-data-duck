from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ices_sag.stock-assessments"
NAMESPACE = "odd.ices_sag.latest"
STOCK_LIST_URL = "https://sag.ices.dk/SAG_API/api/StockList?year=2024"
SUMMARY_URL = "https://sag.ices.dk/SAG_API/api/SummaryTable?assessmentKey=18515"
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


def test_ices_sag_is_a_cc_by_json_api_source_in_its_own_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.ices.dk/data/guidelines-and-policy/Pages/ICES-data-policy.aspx"
    assert "CC BY 4.0" in source["attribution"]
    assert "standardgraphs.ices.dk" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["stock_list_2024", "summary_table_sample"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ices_sag_tables_have_matching_validation_pairs() -> None:
    for table in _source()["tables"]:
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "LIMIT 5;" in validation["direct_sql"] and "LIMIT 5;" in validation["odd_sql"]

    stock_list = _table("stock_list_2024")["validations"][0]
    assert f"read_json_auto('{STOCK_LIST_URL}')" in stock_list["direct_sql"]
    for sql in (stock_list["direct_sql"], stock_list["odd_sql"]):
        assert "WHERE StockKeyLabel LIKE 'cod.%' AND Purpose = 'Advice'" in sql
        assert "ORDER BY AssessmentKey" in sql

    summary = _table("summary_table_sample")["validations"][0]
    assert f"read_json_auto('{SUMMARY_URL}')" in summary["direct_sql"]
    assert "unnest(Lines)" in summary["direct_sql"]
    for sql in (summary["direct_sql"], summary["odd_sql"]):
        assert "BETWEEN 2019 AND 2023" in sql
        assert "ORDER BY year" in sql


def test_ices_sag_hints_are_real_columns_and_warnings_name_caveats() -> None:
    stock_list = _table("stock_list_2024")
    summary = _table("summary_table_sample")
    for column in ("AssessmentKey", "StockKeyLabel", "Purpose", "Status", "LinkToAdvice"):
        assert column in stock_list["columns_hint"]
    for column in ("FishStock", "Year", "SSB", "F", "Recruitment", "Catches", "StockSizeUnits"):
        assert column in summary["columns_hint"]
    for table in (stock_list, summary):
        assert all("<" not in key and " " not in key for key in table["columns_hint"])
        warnings = "\n".join(table["warnings"])
        assert "405" in warnings
        assert "fixed" in warnings
    assert "trim(Status)" in "\n".join(stock_list["warnings"])
    assert "Purpose = 'Advice'" in "\n".join(stock_list["warnings"])
    assert "StockSizeUnits" in "\n".join(summary["warnings"])


def test_ices_sag_discovery_sql_is_safe_and_points_at_fixed_samples() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert "'stock_list_2024' AS name" in discover_sql
    assert "'summary_table_sample' AS name" in discover_sql
    assert f"'{STOCK_LIST_URL}' AS path" in discover_sql
    assert f"read_json_auto(''{SUMMARY_URL}'')" in discover_sql
    assert "unnest(Lines) AS l" in discover_sql
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
