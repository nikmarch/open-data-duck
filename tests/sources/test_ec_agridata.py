from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ec_agridata.cereal_prices"
NAMESPACE = "odd.ec_agridata.latest"
API = "https://api.tech.ec.europa.eu/agrifood/api/cereal/prices"
FACADE_URL = f"{API}?beginDate=01/01/2025&endDate=31/03/2025"
DIRECT_URL = f"{API}?memberStateCodes=FR&beginDate=01/01/2025&endDate=31/01/2025"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def test_ec_agridata_is_a_cc_by_json_api_source_in_its_own_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://commission.europa.eu/legal-notice_en"
    assert "CC BY 4.0" in source["attribution"]
    assert "agridata.ec.europa.eu" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert _table()["id"] == "cereal_prices"
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ec_agridata_validation_pair_matches_the_issue_query() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == f"{NAMESPACE}.cereal_prices"
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert f"read_json_auto('{DIRECT_URL}', hive_partitioning=false)" in validation["direct_sql"]
    assert "TRY_CAST(replace(replace(price, '€', ''), ',', '.') AS DOUBLE) AS price_eur" in validation["direct_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "productName = 'Durum wheat'" in sql
        assert "ORDER BY strptime(beginDate, '%d/%m/%Y'), marketName" in sql
        assert "LIMIT 5;" in sql


def test_ec_agridata_hints_are_real_columns_and_warnings_name_caveats() -> None:
    table = _table()
    for column in (
        "memberStateCode", "beginDate", "endDate", "price", "price_eur", "unit",
        "weekNumber", "productName", "marketName", "stageName",
    ):
        assert column in table["columns_hint"]
    assert all("<" not in key and " " not in key for key in table["columns_hint"])
    warnings = "\n".join(table["warnings"])
    for caveat in ("fixed window", "€217,58", "strptime", "EU+UK", "marketing-year", "hive_partitioning=false", "405"):
        assert caveat in warnings


def test_ec_agridata_discovery_sql_is_safe_and_points_at_fixed_window() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert "'cereal_prices' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_json_auto(''{FACADE_URL}'', hive_partitioning = false)" in discover_sql
    assert "AS price_eur" in discover_sql
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
