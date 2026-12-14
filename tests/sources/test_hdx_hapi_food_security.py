from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.food_security"
NAMESPACE = "odd.hdx_hapi.latest"
CSV_URL = (
    "https://data.humdata.org/dataset/edc1e30d-4cd6-4c1c-bda7-677ae3ab8928/resource/"
    "3cb5fb17-7b62-45cc-84da-30bb45594565/download/hdx_hapi_food_security_global.csv"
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


def test_hdx_hapi_food_security_is_a_cc_by_rolling_global_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY" in source["attribution"]
    assert "IPC" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["food_security"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_food_security_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    options = json.loads(_discovery_rows()[0][4])

    assert table["ref"] == f"{NAMESPACE}.food_security"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["location_code", "ipc_phase"]
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "quote = '\"'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "error IS NULL" in sql
        assert "ipc_phase IN ('3+', '5')" in sql
        # Pinned to a past analysis period so the rolling file stays stable.
        assert "reference_period_start = DATE '2025-09-01'" in sql
    for column, column_type in options["columns"].items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_food_security_discovery_row_is_safe_and_pins_quote_and_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("food_security", "read_csv", CSV_URL, None)
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql
    options = json.loads(reader_options)
    assert options["header"] is True
    # Without an explicit quote the sniffer fails on quoted admin names with commas.
    assert options["quote"] == '"'
    columns = options["columns"]
    assert len(columns) == 20
    assert columns["ipc_phase"] == "VARCHAR"
    assert columns["admin_level"] == "BIGINT"
    assert columns["population_in_phase"] == "BIGINT"
    assert columns["population_fraction_in_phase"] == "DOUBLE"
    assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")


def test_hdx_hapi_food_security_reader_options_parse_a_quoted_comma_row(tmp_path: Path) -> None:
    options = json.loads(_discovery_rows()[0][4])
    header = ",".join(options["columns"])
    row = (
        'DOM,N,N,"Elias Piña, Independencia y Pedernales",,DO07,Elias Piña,,,1,3+,current,'
        "12345,0.1,2025-09-01,2026-02-28,a,b,,"
    )
    path = tmp_path / "food_security.csv"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")
    columns_sql = "{" + ", ".join(f"'{k}': '{v}'" for k, v in options["columns"].items()) + "}"
    result = duckdb.connect().execute(
        f"SELECT provider_admin1_name, ipc_phase, population_in_phase "
        f"FROM read_csv('{path}', header = true, quote = '{options['quote']}', columns = {columns_sql})"
    ).fetchall()
    assert result == [("Elias Piña, Independencia y Pedernales", "3+", 12345)]


def test_hdx_hapi_food_security_columns_hint_matches_reader_and_warns_about_overlap() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "error is null" in warnings
    assert "never sum across ipc_phase" in warnings
    assert "varchar" in warnings
    assert "signed s3" in warnings
