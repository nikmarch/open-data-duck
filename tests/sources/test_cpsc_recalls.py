from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cpsc.recalls"
NAMESPACE = "odd.cpsc_recalls.latest"
SAMPLE_URL = (
    "https://www.saferproducts.gov/RestWebServices/Recall?format=json"
    "&RecallDateStart=2026-11-01&RecallDateEnd=2026-12-01"
)
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}
NESTED_COLUMNS = [
    "Products", "Inconjunctions", "Images", "Injuries", "Manufacturers", "Retailers", "Importers",
    "Distributors", "ManufacturerCountries", "ProductUPCs", "Hazards", "Remedies", "RemedyOptions",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_cpsc_recalls_is_a_public_domain_latest_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "Consumer Product Safety Commission" in source["authority"]
    assert "do not imply CPSC endorsement" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["recalls"]


def test_cpsc_recalls_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.recalls"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["RecallNumber"]
    assert validation["limit"] == 5
    assert f"read_json_auto('{SAMPLE_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "RecallDate >= TIMESTAMP '2026-11-01' AND RecallDate < TIMESTAMP '2026-12-01'" in sql
        assert "ORDER BY RecallNumber" in sql
        assert "LIMIT 5" in sql


def test_cpsc_recalls_discovery_pins_schema_and_rejects_api_error_row() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'sql' AS reader" in discover_sql
    assert f"read_json(''{SAMPLE_URL}''" in discover_sql
    assert "format = ''array''" in discover_sql
    # The API reports failures as HTTP 200 with a fake RecallID 0 row; the facade must raise instead.
    assert "WHEN RecallID = 0 AND RecallNumber IS NULL" in discover_sql
    assert "error(''CPSC Recalls API returned an error row" in discover_sql
    for column in NESTED_COLUMNS:
        assert f"{column}: ''STRUCT(" in discover_sql
    assert "SoldAtLabel: ''VARCHAR''" in discover_sql
    assert "RecallDate: ''TIMESTAMP''" in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_cpsc_recalls_table_hints_cover_nested_columns_and_warnings() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]

    for column in ["RecallID", "RecallNumber", "RecallDate", "Title", "LastPublishDate", "SoldAtLabel"]:
        assert column in hints
    for column in NESTED_COLUMNS:
        if column not in {"Retailers", "Importers", "Distributors"}:
            assert column in hints
    assert "unnest(Products)" in hints["Products"]

    warnings = "\n".join(table["warnings"]).casefold()
    assert "fixed closed-month validation sample" in warnings
    assert "error retrieving recalls" in warnings
    assert "28 mb" in warnings
    assert any("date window" in item for item in table["ask_for"])
