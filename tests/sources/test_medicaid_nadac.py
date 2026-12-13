from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "medicaid.nadac"
NAMESPACE = "odd.medicaid_nadac.latest"
METASTORE_URL = "https://data.medicaid.gov/api/1/metastore/schemas/dataset/items?show-reference-ids=true"
TITLE_FILTER = "title LIKE 'NADAC (National Average Drug Acquisition Cost) 20%'"
EXPECTED_COLUMNS = {
    "NDC Description": "VARCHAR",
    "NDC": "VARCHAR",
    "NADAC Per Unit": "DOUBLE",
    "Effective Date": "DATE",
    "Pricing Unit": "VARCHAR",
    "Pharmacy Type Indicator": "VARCHAR",
    "OTC": "VARCHAR",
    "Explanation Code": "VARCHAR",
    "Classification for Rate Setting": "VARCHAR",
    "Corresponding Generic Drug NADAC Per Unit": "DOUBLE",
    "Corresponding Generic Drug Effective Date": "DATE",
    "As of Date": "DATE",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_nadac_is_a_public_domain_metastore_resolved_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "dcat"
    assert source["license_url"] == "https://www.usa.gov/publicdomain/label/1.0/"
    assert "Centers for Medicare & Medicaid Services" in source["authority"]
    assert "data.medicaid.gov" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == METASTORE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["nadac"]


def test_nadac_validation_pair_compares_the_same_ndc_window() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.nadac"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["As of Date"]
    assert validation["limit"] == 5
    assert METASTORE_URL in validation["direct_sql"]
    assert TITLE_FILTER in validation["direct_sql"]
    assert "getvariable('medicaid_nadac_csv_url')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE NDC = '00002143380'" in validation[sql_field]
        assert 'ORDER BY "As of Date" DESC' in validation[sql_field]
        assert "LIMIT 5" in validation[sql_field]


def test_nadac_discovery_resolves_newest_year_and_pins_column_types() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'read_csv' AS reader" in discover_sql
    assert METASTORE_URL in discover_sql
    assert TITLE_FILTER in discover_sql
    assert "ORDER BY title DESC" in discover_sql
    assert "LIMIT 1" in discover_sql
    assert ";" not in discover_sql

    match = re.search(r"'(\{.*\})' AS reader_options", discover_sql)
    assert match is not None
    options = json.loads(match.group(1))
    assert options["header"] is True
    # NDC must stay VARCHAR so leading zeros survive regardless of the sniffer.
    assert options["columns"] == EXPECTED_COLUMNS

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_nadac_direct_sql_uses_the_same_column_schema_as_the_facade() -> None:
    validation = _source()["tables"][0]["validations"][0]
    for column, column_type in EXPECTED_COLUMNS.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_nadac_table_hints_cover_every_column() -> None:
    table = _source()["tables"][0]

    assert set(table["columns_hint"]) == set(EXPECTED_COLUMNS)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "as of date" in warnings
    assert "per pricing unit" in warnings
    assert "metastore" in warnings
    assert "1,479,271" in warnings
