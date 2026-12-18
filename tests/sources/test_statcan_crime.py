from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statcan.crime"
TABLE_REF = "odd.statcan.latest.incident_based_crime"
ZIP_URL = "https://www150.statcan.gc.ca/n1/tbl/csv/35100177-eng.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/35100177.csv"
SELECTED_COLUMNS = "REF_DATE, GEO, Violations, Statistics, VECTOR, VALUE"
FILTER = "WHERE GEO = 'Canada' AND Violations = 'Homicide [110]' AND Statistics = 'Actual incidents'"
FULL_TABLE_COLUMNS = {
    "REF_DATE": "INTEGER",
    "GEO": "VARCHAR",
    "DGUID": "VARCHAR",
    "Violations": "VARCHAR",
    "Statistics": "VARCHAR",
    "UOM": "VARCHAR",
    "UOM_ID": "INTEGER",
    "SCALAR_FACTOR": "VARCHAR",
    "SCALAR_ID": "INTEGER",
    "VECTOR": "VARCHAR",
    "COORDINATE": "VARCHAR",
    "VALUE": "DOUBLE",
    "STATUS": "VARCHAR",
    "SYMBOL": "VARCHAR",
    "TERMINATED": "VARCHAR",
    "DECIMALS": "INTEGER",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_statcan_crime_declares_zipfs_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Canada")
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    assert "Table 35-10-0177-01" in source["attribution"]
    assert "10.25318/3510017701-eng" in source["attribution"]
    assert "permission of Statistics Canada" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"] == {"method": "static-zip-member", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == "odd.statcan.latest"

    assert len(source["tables"]) == 1
    assert table["id"] == "incident_based_crime"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["REF_DATE"]
    assert validation["limit"] == 5

    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert f"'{MEMBER_PATH}'," in validation["direct_sql"]
    assert "LOAD zipfs" not in validation["odd_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert FILTER in sql
        assert "REF_DATE BETWEEN 2021 AND 2025" in sql
        assert "ORDER BY REF_DATE" in sql
        assert "LIMIT 5" in sql


def test_statcan_crime_discovery_pins_column_types() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    assert "'incident_based_crime' AS name" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{MEMBER_PATH}' AS path" in discover_sql
    assert ";" not in discover_sql.strip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS

    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "columns": FULL_TABLE_COLUMNS}

    direct_sql = source["tables"][0]["validations"][0]["direct_sql"]
    for column, column_type in FULL_TABLE_COLUMNS.items():
        assert f"'{column}': '{column_type}'" in direct_sql


def test_statcan_crime_metadata_explains_hierarchy_and_status_traps() -> None:
    table = _source()["tables"][0]
    assert set(table["columns_hint"]) == set(FULL_TABLE_COLUMNS)
    assert "0s" in table["columns_hint"]["STATUS"]

    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "violation" in ask_for
    assert "geography" in ask_for
    assert "statistic" in ask_for

    warnings = "\n".join(table["warnings"])
    assert "35100177.csv from 35100177-eng.zip" in warnings
    assert "never sum across Violations" in warnings
    assert "never sum across GEO" in warnings
    assert "Ottawa-Gatineau" in warnings
    assert "VALUE IS NOT NULL" in warnings
    assert "police_uk.street_crimes" in warnings
    assert "Statistics Canada Open Licence" in warnings
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
