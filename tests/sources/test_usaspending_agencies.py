from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "usaspending.agencies"
TABLE_REF = "odd.usaspending.latest.toptier_agencies"
API_URL = "https://api.usaspending.gov/api/v2/references/toptier_agencies/"
API_COLUMNS = [
    "agency_id",
    "toptier_code",
    "abbreviation",
    "agency_name",
    "congressional_justification_url",
    "active_fy",
    "active_fq",
    "outlay_amount",
    "obligated_amount",
    "budget_authority_amount",
    "current_total_budget_authority_amount",
    "percentage_of_total_budget_authority",
    "agency_slug",
]
SELECTED_COLUMNS = [
    "toptier_code",
    "abbreviation",
    "agency_name",
    "active_fy",
    "budget_authority_amount",
    "obligated_amount",
    "outlay_amount",
    "percentage_of_total_budget_authority",
]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update",
    "delete", "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum",
    "checkpoint", "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_usaspending_agencies_declares_flattened_api_facade() -> None:
    source = _load_source()
    assert len(source["tables"]) == 1
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "Bureau of the Fiscal Service" in source["authority"]
    assert source["release"]["latest"] == {"method": "static-usaspending-api", "url": API_URL}
    assert source["discovery"]["namespace"] == "odd.usaspending.latest"
    discover_sql = source["discovery"]["discover_sql"]
    assert "'toptier_agencies' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_json_auto(''{API_URL}'')" in discover_sql
    assert "unnest(results, recursive := true)" in discover_sql

    assert table["id"] == "toptier_agencies"
    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == API_COLUMNS
    assert "fraction" in table["columns_hint"]["percentage_of_total_budget_authority"]
    assert "leading zeros" in table["columns_hint"]["toptier_code"]
    assert any("not a historical series" in warning for warning in table["warnings"])
    assert any("not a percent" in warning for warning in table["warnings"])
    assert any("POST-only" in warning for warning in table["warnings"])

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["toptier_code"]
    assert validation["limit"] == 5
    assert f"read_json_auto('{API_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert ", ".join(SELECTED_COLUMNS) in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "('020', '075', '097')" in sql
        assert "LIMIT 5" in sql


def test_usaspending_agencies_discover_sql_avoids_native_blocked_tokens() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert ";" not in discover_sql.strip().rstrip(";")


def test_usaspending_agencies_discover_sql_path_parses() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    con = duckdb.connect()
    row = con.execute(discover_sql).fetchone()
    assert row is not None
    name, reader, path = row
    assert (name, reader) == ("toptier_agencies", "sql")
    assert path.startswith("SELECT unnest(results, recursive := true)")
    assert f"read_json_auto('{API_URL}')" in path
    # Parse-only check (no network): the flattened facade must stay a single valid SELECT.
    serialized = con.execute("SELECT json_serialize_sql($1::VARCHAR)", [path]).fetchone()
    assert serialized is not None
    assert '"error":false' in serialized[0].replace(" ", "")
