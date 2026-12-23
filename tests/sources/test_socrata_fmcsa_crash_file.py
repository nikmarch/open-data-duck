from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.fmcsa.crash-file"
NAMESPACE = "odd.fmcsa.latest"
TABLE_REF = f"{NAMESPACE}.crashes"
SELECTED_COLUMNS = [
    "crash_id",
    "report_state",
    "report_number",
    "report_seq_no",
    "report_date",
    "dot_number",
    "city",
    "state",
    "truck_bus_ind",
    "vehicles_in_accident",
    "fatalities",
    "injuries",
    "tow_away",
    "hazmat_released",
    "federal_recordable",
    "crash_carrier_name",
    "crash_carrier_state",
]
SAMPLE_URL = (
    "https://data.transportation.gov/resource/aayw-vxb3.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=report_date%20between%20%2720240101%27%20and%20%2720240131%27"
    "&$order=crash_id&$limit=50000"
)
VEHICLE_IDENTIFIERS = ("vehicle_identification_number", "vehicle_license_number", "vehicle_lic_state")
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fmcsa_crash_file_is_a_public_socrata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.transportation.gov/web-policies"
    assert "Federal Motor Carrier Safety Administration" in source["attribution"]
    assert "aayw-vxb3" in source["attribution"]
    assert source["release"]["latest"] == {
        "method": "static-soda-export",
        "url": "https://data.transportation.gov/resource/aayw-vxb3.csv",
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_fmcsa_crash_file_discover_sql_yields_one_bounded_facade_row() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert rows == [("crashes", "read_csv_auto", SAMPLE_URL, None, '{"header":true,"all_varchar":true}')]
    assert json.loads(rows[0][4]) == {"header": True, "all_varchar": True}


def test_fmcsa_crash_file_facade_omits_vehicle_identifiers() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    table = _source()["tables"][0]
    for column in VEHICLE_IDENTIFIERS:
        assert column not in SAMPLE_URL
        assert column not in table["columns_hint"]
        for validation in table["validations"]:
            assert column not in validation["direct_sql"]
    assert "vehicle_identification_number" not in discover_sql


def test_fmcsa_crash_file_validation_pair_matches_facade_sample() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["rows_basis"] == "sample"
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["crash_id", "report_number"]
    assert validation["limit"] == 10
    assert f"read_csv_auto('{SAMPLE_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT crash_id, report_number, report_date, dot_number, fatalities, injuries" in sql
        assert "WHERE report_state = 'AK'" in sql
        assert "ORDER BY crash_id, report_number" in sql
        assert "LIMIT 10" in sql


def test_fmcsa_crash_file_columns_hint_are_selected_columns() -> None:
    """The source-contract canary checks every columns_hint key as a real column name."""
    columns_hint = _source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_fmcsa_crash_file_warnings_are_strings_and_cover_traps() -> None:
    table = _source()["tables"][0]
    for key in ("ask_for", "warnings"):
        assert all(isinstance(item, str) and len(item) > 20 for item in table[key]), key
    warnings = "\n".join(table["warnings"]).casefold()
    assert "double counts" in warnings
    assert "vehicle_identification_number" in warnings
    assert "lag" in warnings
    assert "parameterized socrata paging" in warnings
    assert "row_count=17369" in warnings


def test_fmcsa_crash_file_shares_fmcsa_namespace_without_table_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source.get("tables", [])
    ]
    assert TABLE_REF in refs
    assert len(refs) == len(set(refs))


def test_fmcsa_crash_file_is_classified_as_us_transport() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("transport", "us-national")
