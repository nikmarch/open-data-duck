from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.humanitarian_needs"
NAMESPACE = "odd.hdx_hapi.x2025"
CSV_URL = (
    "https://data.humdata.org/dataset/5ebd91f3-91e0-4ebf-828f-7d93b26977c1/resource/"
    "45036735-305b-42ae-9aef-b941d6dcb6d6/download/global-affected-people-humanitarian-needs-2025.csv"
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


def test_hdx_hapi_humanitarian_needs_is_a_pinned_2025_cc_by_igo_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO" in source["attribution"]
    assert "HPC Tools" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["humanitarian_needs"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert table["ref"] == f"{NAMESPACE}.humanitarian_needs"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 10
    assert validation["order_by"] == ["location_code", "population_status"]
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "sector_code = 'Intersectoral'" in sql
        assert "category IS NULL" in sql
        assert "error IS NULL" in sql
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_discovery_row_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("humanitarian_needs", "read_csv", CSV_URL, None)
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql
    options = json.loads(reader_options)
    assert options["header"] is True
    columns = options["columns"]
    assert len(columns) == 21
    assert columns["population"] == "BIGINT"
    assert columns["admin_level"] == "BIGINT"
    assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")
    assert (columns["warning"], columns["error"]) == ("VARCHAR", "VARCHAR")


def test_hdx_hapi_columns_hint_matches_reader_and_warns_about_overlap() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "never sum" in warnings
    assert "error is null" in warnings
    assert "22 countries" in warnings
    assert "signed s3" in warnings
