from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.refugees"
NAMESPACE = "odd.hdx_hapi.x2025"
CSV_URL = (
    "https://data.humdata.org/dataset/40fe624f-bd3e-4a25-b26c-e1528ca98d93/resource/"
    "d0ae9010-50bd-4ee1-9dd4-076636451882/download/hdx_hapi_refugees_global_2025_2029.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_hdx_hapi_refugees_is_a_pinned_cc_by_unhcr_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/legalcode"
    assert "CC BY" in source["attribution"]
    assert "UNHCR" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["release"]["latest"]["source_release"] == "2025-2029"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["refugees"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_refugees_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert table["ref"] == f"{NAMESPACE}.refugees"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025-2029"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 10
    assert validation["order_by"] == ["origin_location_code", "asylum_location_code", "population_group"]
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        # The 2025-2029 file grows each year; pin the year so the pair stays stable.
        assert "reference_period_start = DATE '2025-01-01'" in sql
        assert "gender = 'all' AND age_range = 'all'" in sql
        assert "error IS NULL" in sql
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_refugees_discovery_row_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("refugees", "read_csv", CSV_URL, None)
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql
    options = json.loads(reader_options)
    assert options["header"] is True
    columns = options["columns"]
    assert len(columns) == 18
    assert columns["population"] == "BIGINT"
    assert (columns["min_age"], columns["max_age"]) == ("BIGINT", "BIGINT")
    assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")
    assert (columns["warning"], columns["error"]) == ("VARCHAR", "VARCHAR")


def test_hdx_hapi_refugees_columns_hint_matches_reader_and_warns_about_totals() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "never sum" in warnings
    assert "error is null" in warnings
    assert "population_group" in warnings
    assert "unhcr.population-statistics" in warnings
    assert "signed s3" in warnings
