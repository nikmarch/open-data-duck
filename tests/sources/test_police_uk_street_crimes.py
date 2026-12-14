from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "police_uk.street_crimes"
NAMESPACE = "odd.police_uk.latest"
SAMPLE_URL = "https://data.police.uk/api/crimes-street/bicycle-theft?lat=52.629729&lng=-1.131592&date=2026-09"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}
FACADE_COLUMNS = [
    "id", "persistent_id", "category", "month", "latitude", "longitude", "street_id", "street_name",
    "location_type", "location_subtype", "context", "outcome_category", "outcome_date",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_police_uk_street_crimes_is_an_ogl_latest_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "data.police.uk" in source["authority"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["street_crimes"]


def test_police_uk_street_crimes_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.street_crimes"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    assert f"read_json_auto('{SAMPLE_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    # Outcomes drift after publication, so they stay out of the strict compare.
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "outcome" not in sql
        assert "ORDER BY id" in sql
        assert "LIMIT 5" in sql


def test_police_uk_street_crimes_discovery_flattens_and_pins_schema() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'sql' AS reader" in discover_sql
    assert f"read_json(''{SAMPLE_URL}''" in discover_sql
    assert "format = ''array''" in discover_sql
    assert "CAST(location.latitude AS DOUBLE) AS latitude" in discover_sql
    assert "CAST(location.longitude AS DOUBLE) AS longitude" in discover_sql
    assert "outcome_status: ''STRUCT(category VARCHAR, date VARCHAR)''" in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_police_uk_street_crimes_table_hints_cover_columns_and_warnings() -> None:
    table = _source()["tables"][0]

    assert list(table["columns_hint"]) == FACADE_COLUMNS

    warnings = "\n".join(table["warnings"]).casefold()
    assert "fixed validation sample" in warnings
    assert "snap points" in warnings
    assert "36 months" in warnings
    assert "scotland" in warnings
    assert "1.7 gb" in warnings
    assert any("month" in item for item in table["ask_for"])
