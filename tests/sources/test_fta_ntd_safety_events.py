from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fta.ntd.safety-events"
NAMESPACE = "odd.fta_ntd.latest"
TABLE_REF = f"{NAMESPACE}.major_safety_security_events"
SELECTED_COLUMNS = [
    "_5_digit_ntd_id",
    "agency",
    "mode_name",
    "type_of_service",
    "year",
    "incident_number",
    "incident_date",
    "event_type",
    "event_type_group",
    "safety_security",
    "collision_with",
    "total_injuries",
    "total_fatalities",
    "property_damage",
    "latitude",
    "longitude",
]
SAMPLE_URL = (
    "https://data.transportation.gov/resource/9ivb-8ae9.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=year=%272024%27"
    "&$order=incident_number&$limit=50000"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fta_ntd_safety_events_is_a_public_domain_socrata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "Federal Transit Administration" in source["attribution"]
    assert "9ivb-8ae9" in source["attribution"]
    assert source["release"]["latest"] == {
        "method": "static-soda-export",
        "url": "https://data.transportation.gov/resource/9ivb-8ae9.csv",
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_fta_ntd_safety_events_discover_sql_yields_one_bounded_facade_row() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert rows == [
        ("major_safety_security_events", "read_csv_auto", SAMPLE_URL, None, '{"header":true,"all_varchar":true}'),
    ]
    assert json.loads(rows[0][4]) == {"header": True, "all_varchar": True}


def test_fta_ntd_safety_events_validation_pair_matches_facade_sample() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["rows_basis"] == "sample"
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["incident_number"]
    assert validation["limit"] == 10
    assert f"read_csv_auto('{SAMPLE_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT _5_digit_ntd_id, incident_number, incident_date, mode_name, event_type, total_injuries, total_fatalities" in sql
        assert "WHERE _5_digit_ntd_id = '00001'" in sql
        assert "ORDER BY incident_number" in sql
        assert "LIMIT 10" in sql


def test_fta_ntd_safety_events_columns_hint_are_selected_columns() -> None:
    """The source-contract canary checks every columns_hint key as a real column name."""
    columns_hint = _source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_fta_ntd_safety_events_warnings_are_strings_and_cover_traps() -> None:
    table = _source()["tables"][0]
    for key in ("ask_for", "warnings"):
        assert all(isinstance(item, str) and len(item) > 20 for item in table[key]), key
    warnings = "\n".join(table["warnings"]).casefold()
    assert "leading zeros" in warnings
    assert "all_varchar" in warnings
    assert "2023" in warnings
    assert "parameterized socrata paging" in warnings
    assert "row_count=11162" in warnings


def test_fta_ntd_safety_events_shares_fta_namespace_without_table_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source.get("tables", [])
    ]
    assert TABLE_REF in refs
    assert len(refs) == len(set(refs))


def test_fta_ntd_safety_events_is_classified_as_us_transport() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("transport", "us-national")
