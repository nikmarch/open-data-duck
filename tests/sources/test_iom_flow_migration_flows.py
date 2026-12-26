from __future__ import annotations

import json
import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "iom.flow.migration-flows"
NAMESPACE = "odd.iom_flow.v1_0"
TABLE_REF = f"{NAMESPACE}.flows"
# HDX dataset 5fea4646-..., resource Annual_flow_estimates_v1.0.csv (FLOW v1.0).
RESOURCE_URL = (
    "https://data.humdata.org/dataset/5fea4646-73dc-4355-a76f-f222f23cc8e1"
    "/resource/63b084a3-3281-47bf-a93b-bdb00aed609a/download/annual_flow_estimates_v1.0.csv"
)
COLUMNS = {"Origin": "VARCHAR", "Destination": "VARCHAR", "Sex": "VARCHAR", "Year": "BIGINT", "Flow_estimate": "DOUBLE"}
# Mirrors the native ValidateSourceControlledSql blocklist (alphanumeric tokenizer).
NATIVE_BLOCKED_TOKENS = {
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


def test_iom_flow_is_a_pinned_cc_by_hdx_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["demographics", "conflict-humanitarian"]
    assert source["geography"] == [{"level": "global"}]
    assert source["authority"].startswith("International Organization for Migration (IOM)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Beyer RM, Schewe J, Abel GJ, Warner K, Campo SR (2026)" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "data.humdata.org/faqs/terms" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["release"]["latest"]["source_release"] == "1.0"
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["flows"]


def test_iom_flow_discover_sql_types_the_single_csv() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    assert "http://" not in discover_sql

    [(name, reader, path, layer, options)] = duckdb.connect().execute(discover_sql).fetchall()
    assert name == "flows"
    assert reader == "read_csv"
    assert path == RESOURCE_URL
    assert layer is None
    assert json.loads(options) == {"header": True, "columns": COLUMNS}


def test_iom_flow_columns_hint_match_facade_columns() -> None:
    table = _table()

    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == list(COLUMNS)
    assert table["key_columns"] == list(COLUMNS)
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 4_000_000
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert "BIGINT" in table["columns_hint"]["Year"]
    assert "DOUBLE" in table["columns_hint"]["Flow_estimate"]
    assert "no evidence of migration" in table["columns_hint"]["Flow_estimate"]


def test_iom_flow_validation_pair_pins_v1_0() -> None:
    table = _table()
    [validation] = table["validations"]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "v1_0"
    assert "source_release_floats" not in validation
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Year", "Sex"]
    assert validation["limit"] == 10
    assert f"read_csv('{RESOURCE_URL}'" in validation["direct_sql"]
    assert "'Year': 'BIGINT'" in validation["direct_sql"]
    assert "'Flow_estimate': 'DOUBLE'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "humdata" not in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE Origin = 'UKR' AND Destination = 'POL' AND Year BETWEEN 2020 AND 2024" in validation[sql_field]
        assert "ORDER BY Year, Sex" in validation[sql_field]
        assert "LIMIT 10" in validation[sql_field]


def test_iom_flow_warns_that_estimates_are_modelled_and_large() -> None:
    table = _table()
    description = table["description"]
    assert "model" in description.lower()
    assert "not observed counts" in description

    warnings = "\n".join(table["warnings"])
    for fragment in ["model-based estimates", "absence of evidence", "least suitable", "single-corridor",
                     "119 MB", "4.87M", "always filter", "signed S3", "v1.0", "registry refresh",
                     "unhcr.population-statistics", "hdx_hapi.refugees", "iom_missing_migrants.incidents",
                     "281,901.3", "29.74M"]:
        assert fragment in warnings, fragment
    ask_for = " ".join(table["ask_for"])
    assert "ISO3" in ask_for
    assert "year" in ask_for
    assert "sum" in ask_for


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live 119 MB FLOW v1.0 CSV from HDX",
)
def test_iom_flow_live_csv_matches_documented_schema_and_smoke_values() -> None:
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs;")
    [(_, _, path, _, options)] = connection.execute(_source()["discovery"]["discover_sql"]).fetchall()
    parsed = json.loads(options)
    columns_sql = ", ".join(f"'{name}': '{type_}'" for name, type_ in parsed["columns"].items())
    relation = f"read_csv('{path}', header = true, columns = {{{columns_sql}}})"

    described = connection.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
    assert [(row[0], row[1]) for row in described] == list(COLUMNS.items())

    rows = connection.execute(
        f"SELECT Sex, Year, Flow_estimate FROM {relation} "
        "WHERE Origin = 'UKR' AND Destination = 'POL' AND Year BETWEEN 2020 AND 2024 ORDER BY Year, Sex"
    ).fetchall()
    assert rows == [
        ("female", 2020, 55645.6), ("male", 2020, 34571.4),
        ("female", 2021, 156946.5), ("male", 2021, 101597.6),
        ("female", 2022, 281901.3), ("male", 2022, 188763.9),
        ("female", 2023, 172458.5), ("male", 2023, 106288.0),
        ("female", 2024, 65474.8), ("male", 2024, 31769.5),
    ]

    # v1.0 is a static research release, so the shape is stable.
    [(count, origins, destinations, first_year, last_year, sexes)] = connection.execute(
        f"SELECT count(*), count(DISTINCT Origin), count(DISTINCT Destination), min(Year), max(Year), "
        f"string_agg(DISTINCT Sex, ',' ORDER BY Sex) FROM {relation}"
    ).fetchall()
    assert (count, origins, destinations, first_year, last_year, sexes) == (4867460, 194, 194, 1960, 2024, "female,male")
