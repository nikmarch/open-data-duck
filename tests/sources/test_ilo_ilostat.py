from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ilo.ilostat"
NAMESPACE = "odd.ilostat.latest"
CATALOG_URL = "https://rplumber.ilo.org/metadata/toc/indicator/?lang=en&format=.csv"
UNEMPLOYMENT_URL = (
    "https://rplumber.ilo.org/data/indicator/?id=UNE_DEAP_SEX_AGE_RT_A"
    "&ref_area=USA+DEU+JPN&timefrom=2022&timeto=2024&format=.csv"
)
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_ilostat_is_a_cc_by_latest_api_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.ilo.org/rights-and-permissions"
    assert "International Labour Organization" in source["authority"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["indicator_catalog", "unemployment_rate_annual"]


def test_ilostat_tables_have_matching_validation_pairs() -> None:
    expectations = {
        "indicator_catalog": (CATALOG_URL, ["id"], 5),
        "unemployment_rate_annual": (UNEMPLOYMENT_URL, ["ref_area", "time"], 10),
    }
    for table_id, (url, order_by, limit) in expectations.items():
        table = _table(table_id)
        validation = table["validations"][0]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit
        assert f"read_csv('{url}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert f"ORDER BY {', '.join(order_by)}" in validation[sql_field]
            assert f"LIMIT {limit}" in validation[sql_field]


def test_ilostat_catalog_validation_avoids_daily_drift_columns() -> None:
    validation = _table("indicator_catalog")["validations"][0]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "n.records" not in validation[sql_field]
        assert "last.update" not in validation[sql_field]


def test_ilostat_discovery_reads_both_api_urls_without_blocked_tokens() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert f"'{CATALOG_URL}' AS path" in discover_sql
    assert f"'{UNEMPLOYMENT_URL}' AS path" in discover_sql
    assert discover_sql.count("'read_csv' AS reader") == 2
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_ilostat_warnings_cover_dotted_columns_fixed_sample_and_head_405() -> None:
    catalog_warnings = "\n".join(_table("indicator_catalog")["warnings"])
    sample = _table("unemployment_rate_annual")
    sample_warnings = "\n".join(sample["warnings"])

    assert '"indicator.label"' in catalog_warnings
    assert "HTTP 405" in catalog_warnings and "HTTP 405" in sample_warnings
    assert "Fixed facade sample" in sample_warnings
    assert "classif1" in sample_warnings
    assert {"ref_area", "sex", "classif1", "time", "obs_value"} <= set(sample["columns_hint"])
