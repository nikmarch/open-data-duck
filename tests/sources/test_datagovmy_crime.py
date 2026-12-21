from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "datagovmy.crime"
NAMESPACE = "odd.datagovmy.latest"
TABLE_REF = f"{NAMESPACE}.crime_district"
PARQUET_URL = "https://storage.data.gov.my/publicsafety/crime_district.parquet"
EXPECTED_COLUMNS = {"state", "district", "category", "type", "date", "crimes"}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_crime_is_a_cc_by_latest_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Royal Malaysia Police" in source["authority"]
    assert "Department of Statistics Malaysia" in source["authority"]
    assert "data.gov.my" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["crime_district"]


def test_crime_shares_the_datagovmy_namespace_without_table_collisions() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [
        source for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
    ]
    assert {source["id"] for source in siblings} >= {SOURCE_ID, "datagovmy.commodities.fuelprice"}
    table_ids = [table["id"] for source in siblings for table in source["tables"]]
    assert len(table_ids) == len(set(table_ids))


def test_crime_discovery_reads_the_official_storage_parquet() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'crime_district' AS name" in discover_sql
    assert "'read_parquet' AS reader" in discover_sql
    assert f"'{PARQUET_URL}' AS path" in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_crime_validation_pair_is_pinned_and_excludes_subtotals() -> None:
    [table] = _source()["tables"]
    assert table["ref"] == TABLE_REF
    [validation] = table["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 6
    assert validation["order_by"] == ["district", "category", "type"]
    assert f"read_parquet('{PARQUET_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        # A fixed year, named districts and specific types keep the pair away from the 'All'/'all' subtotals.
        assert "date = DATE '2023-01-01'" in sql
        assert "state = 'Selangor'" in sql
        assert "district IN ('Petaling Jaya', 'Shah Alam')" in sql
        assert "type IN ('murder', 'break_in', 'theft_vehicle_motorcycle')" in sql
        assert "ORDER BY district, category, type" in sql
        assert "LIMIT 6" in sql


def test_crime_hints_cover_every_column_and_warn_about_subtotals() -> None:
    [table] = _source()["tables"]
    assert set(table["columns_hint"]) == EXPECTED_COLUMNS
    assert "police district" in table["columns_hint"]["district"].lower()
    warnings = "\n".join(table["warnings"])
    assert "type = 'all'" in warnings
    assert "district = 'All'" in warnings
    assert "state = 'Malaysia'" in warnings
    assert "2020 and 2021" in warnings
    assert "conviction" in warnings
    assert "Index crimes only" in warnings
    assert any("district" in item for item in table["ask_for"])
    assert any("year" in item for item in table["ask_for"])
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
