from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.population"
NAMESPACE = "odd.hdx_hapi.latest"
BASE_URL = "https://data.humdata.org/dataset/9b2e1d5b-0d0b-49a7-9668-c8f5e2ee9081/resource/"
CSV_URLS = {
    "population_hrp": BASE_URL + "7c19c43f-c9ee-4039-a0cd-99b3914eff1b/download/hdx_hapi_population_global_hrp.csv",
    "population_non_hrp": BASE_URL + "dc73bc7d-5487-45a7-b614-bd17dec75569/download/hdx_hapi_population_global_non_hrp.csv",
}
COUNTRIES = {"population_hrp": "SDN", "population_non_hrp": "KEN"}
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


def test_hdx_hapi_population_is_a_cc_by_cod_ps_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/legalcode"
    assert "CC BY 4.0" in source["attribution"]
    assert "COD-PS" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URLS["population_hrp"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(CSV_URLS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_population_discovery_rows_are_safe_and_pin_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql

    rows = _discovery_rows()
    assert [(name, reader, path, layer) for name, reader, path, layer, _ in rows] == [
        (name, "read_csv", url, None) for name, url in CSV_URLS.items()
    ]
    for *_, reader_options in rows:
        options = json.loads(reader_options)
        assert options["header"] is True
        # Without explicit quote/escape the sniffer fails on quoted admin names.
        assert (options["quote"], options["escape"]) == ('"', '"')
        columns = options["columns"]
        assert len(columns) == 21
        assert columns["population"] == "BIGINT"
        assert columns["admin_level"] == "BIGINT"
        assert (columns["min_age"], columns["max_age"]) == ("BIGINT", "BIGINT")
        assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")
        assert (columns["warning"], columns["error"]) == ("VARCHAR", "VARCHAR")


def test_hdx_hapi_population_validation_pairs_read_the_same_csv_as_the_facade() -> None:
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    for table in _source()["tables"]:
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert validation["order_by"] == ["admin1_code"]
        assert f"'{CSV_URLS[table['id']]}'" in validation["direct_sql"]
        assert "quote = '\"'" in validation["direct_sql"]
        assert "escape = '\"'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"location_code = '{COUNTRIES[table['id']]}' AND admin_level = 1" in sql
            assert "gender = 'all' AND age_range = 'all'" in sql
            assert "error IS NULL" in sql
        for column, column_type in columns.items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_population_columns_hint_matches_reader_and_warns_about_partitions() -> None:
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    for table in _source()["tables"]:
        assert list(table["columns_hint"]) == list(columns)
        warnings = "\n".join(table["warnings"]).casefold()
        assert "always filter admin_level" in warnings
        assert "never sum" in warnings
        assert "error is null" in warnings
        assert "age bands are not harmonised" in warnings
        assert "undesa.wpp" in warnings
        assert "signed s3" in warnings
