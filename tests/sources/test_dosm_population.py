from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dosm.population.state-district"
NAMESPACE = "odd.dosm.latest"
BASE = "https://storage.dosm.gov.my/population/"
TABLE_IDS = ["population_malaysia", "population_state", "population_district"]

BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_dosm_population_is_a_cc_by_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert "Department of Statistics Malaysia" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_dosm_population_discovery_reads_the_three_parquet_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert sorted(rows) == sorted((name, "read_parquet", f"{BASE}{name}.parquet") for name in TABLE_IDS)


def test_dosm_population_tables_have_matching_validation_pairs() -> None:
    tables = _tables()
    assert list(tables) == TABLE_IDS

    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert {"date", "sex", "age", "ethnicity", "population"} <= set(table["columns_hint"])
        assert "THOUSANDS" in table["columns_hint"]["population"]
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert f"{BASE}{table_id}.parquet" in direct_sql
        # Totals must pin every dimension to its total member.
        assert "sex = 'both' AND age = 'overall' AND ethnicity = 'overall'" in odd_sql
        assert direct_sql[direct_sql.index("WHERE") :] == odd_sql[odd_sql.index("WHERE") :]


def test_dosm_population_warnings_cover_totals_and_units() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "double count" in warnings
        assert "thousands of persons" in warnings
    assert "2020" in "\n".join(_tables()["population_district"]["warnings"])
