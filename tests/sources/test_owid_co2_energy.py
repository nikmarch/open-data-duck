from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "owid.co2-energy"
NAMESPACE = "odd.owid.latest"
CO2_URL = "https://catalog.ourworldindata.org/emissions/owid_co2/owid_co2.parquet"
ENERGY_URL = "https://catalog.ourworldindata.org/energy/owid_energy/owid_energy.parquet"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_owid_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Our World in Data" in source["authority"]
    assert "Global Carbon Budget" in source["attribution"]
    assert "Energy Institute" in source["attribution"]
    assert "third-party" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["co2_emissions", "energy"]


def test_owid_discovery_reads_catalog_parquet_not_frozen_github_csv() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert f"'{CO2_URL}' AS path" in discover_sql
    assert f"'{ENERGY_URL}' AS path" in discover_sql
    assert discover_sql.count("'read_parquet' AS reader") == 2
    assert "github" not in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_owid_validation_pairs_match_issue() -> None:
    for table_id, url, iso in [("co2_emissions", CO2_URL, "USA"), ("energy", ENERGY_URL, "DEU")]:
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["year"]
        assert validation["limit"] == 5
        assert f"read_parquet('{url}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_parquet" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert f"iso_code = '{iso}'" in validation[sql_field]
            assert "year BETWEEN 2020 AND 2024" in validation[sql_field]
            assert "ORDER BY year" in validation[sql_field]
            assert "LIMIT 5" in validation[sql_field]


def test_owid_tables_warn_about_aggregates_and_frozen_github_releases() -> None:
    for table_id in ("co2_emissions", "energy"):
        table = _table(table_id)
        hints = table["columns_hint"]
        for column in ("country", "year", "iso_code", "population", "gdp"):
            assert column in hints
        warnings = "\n".join(table["warnings"])
        assert "iso_code IS NOT NULL" in warnings
        assert "github.com/owid" in warnings

    assert "total_energy_supply" in _table("co2_emissions")["columns_hint"]
    assert "primary_energy_consumption" not in _table("co2_emissions")["columns_hint"]
    assert "electricity_carbon_intensity_gco2eq_per_kwh" in _table("energy")["columns_hint"]
