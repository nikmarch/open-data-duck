from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ember.electricity"
NAMESPACE = "odd.ember.latest"
BASE_URL = "https://files.ember-energy.org/public-downloads/generation/outputs/"
YEARLY_URL = BASE_URL + "release_generation_yearly_global.csv"
MONTHLY_URL = BASE_URL + "release_generation_monthly_global.csv"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_ember_is_a_cc_by_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Ember" in source["authority"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["generation_yearly", "generation_monthly"]


def test_ember_discovery_reads_stable_global_csvs() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert f"'{YEARLY_URL}' AS path" in discover_sql
    assert f"'{MONTHLY_URL}' AS path" in discover_sql
    assert discover_sql.count("'read_csv' AS reader") == 2
    assert "_lower.csv" not in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_ember_validation_pairs_match_issue() -> None:
    cases = [
        ("generation_yearly", YEARLY_URL, ["ISO 3 code", "Electricity source"], "Year = 2023"),
        ("generation_monthly", MONTHLY_URL, ["Date", "Electricity source"], "Date BETWEEN DATE '2024-01-01' AND DATE '2024-02-01'"),
    ]
    for table_id, url, order_by, period_filter in cases:
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == 6
        assert f"read_csv('{url}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert period_filter in sql
            assert "\"Electricity source\" IN ('Coal', 'Solar', 'Wind')" in sql
            assert "LIMIT 6" in sql


def test_ember_columns_hint_keys_are_literal_csv_headers() -> None:
    shared = {
        "Area", "ISO 3 code", "Area type", "Electricity source", "Is aggregated source",
        "Generation (TWh)", "Share of generation (%)", "Emissions (MtCO2e)",
        "Emissions intensity (gCO2e/kWh)", "Continent", "Ember region", "EU member",
    }
    yearly = set(_table("generation_yearly")["columns_hint"])
    monthly = set(_table("generation_monthly")["columns_hint"])

    assert yearly == shared | {"Year", "Capacity (GW)"}
    assert monthly == shared | {"Date"}


def test_ember_tables_warn_about_aggregate_double_counting() -> None:
    for table_id in ("generation_yearly", "generation_monthly"):
        table = _table(table_id)
        assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
        warnings = "\n".join(table["warnings"])
        assert "\"Is aggregated source\" = false" in warnings
        assert "'Country or economy'" in warnings
        assert "double-quote" in warnings
