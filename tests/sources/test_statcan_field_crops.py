from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statcan.field-crops"
TABLE_REF = "odd.statcan.latest.principal_field_crops"
ZIP_URL = "https://www150.statcan.gc.ca/n1/tbl/csv/32100359-eng.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/32100359.csv"
SELECTED_COLUMNS = (
    'REF_DATE, GEO, "Harvest disposition" AS disposition, "Type of crop" AS crop, UOM, SCALAR_FACTOR, VECTOR, VALUE'
)
FULL_TABLE_COLUMNS = {
    "REF_DATE": "INTEGER",
    "GEO": "VARCHAR",
    "DGUID": "VARCHAR",
    "Harvest disposition": "VARCHAR",
    "Type of crop": "VARCHAR",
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


def test_statcan_field_crops_declares_zipfs_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Canada")
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    assert "Table 32-10-0359-01" in source["attribution"]
    assert "10.25318/3210035901-eng" in source["attribution"]
    assert "permission of Statistics Canada" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"] == {"method": "static-zip-member", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == "odd.statcan.latest"

    assert len(source["tables"]) == 1
    assert table["id"] == "principal_field_crops"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["disposition"]
    assert validation["limit"] == 20

    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert f"'{MEMBER_PATH}'," in validation["direct_sql"]
    assert "LOAD zipfs" not in validation["odd_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert "WHERE GEO = 'Canada' AND \"Type of crop\" = 'Wheat, all' AND REF_DATE = 2020" in sql
        assert 'ORDER BY "Harvest disposition"' in sql
        assert "LIMIT 20" in sql


def test_statcan_field_crops_discovery_pins_column_types() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    assert "'principal_field_crops' AS name" in discover_sql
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


def test_statcan_field_crops_metadata_explains_unit_and_geo_traps() -> None:
    table = _source()["tables"][0]
    assert set(table["columns_hint"]) == set(FULL_TABLE_COLUMNS)
    assert "thousands" in table["columns_hint"]["SCALAR_FACTOR"]

    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "crop" in ask_for
    assert "metric or imperial" in ask_for

    warnings = "\n".join(table["warnings"])
    assert "32100359.csv from 32100359-eng.zip" in warnings
    assert "metric and an imperial variant" in warnings
    assert "SCALAR_FACTOR is thousands" in warnings
    assert "Prairie provinces" in warnings
    assert "forecast" in warnings
    assert "usda.nass.quickstats" in warnings
    assert "Statistics Canada Open Licence" in warnings
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
