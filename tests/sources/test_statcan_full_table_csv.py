from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statcan.full-table-csv"
TABLE_REF = "odd.statcan.latest.cpi_monthly"
ZIP_URL = "https://www150.statcan.gc.ca/n1/tbl/csv/18100004-eng.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/18100004.csv"
SELECTED_COLUMNS = (
    'REF_DATE, GEO, DGUID, "Products and product groups" AS product, UOM, VECTOR, COORDINATE, VALUE, STATUS'
)
FULL_TABLE_COLUMNS = {
    "REF_DATE": "VARCHAR",
    "GEO": "VARCHAR",
    "DGUID": "VARCHAR",
    "Products and product groups": "VARCHAR",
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


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_statcan_declares_zipfs_cpi_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Canada")
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    assert "Table 18-10-0004-01" in source["attribution"]
    assert "permission of Statistics Canada" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"] == {"method": "static-zip-member", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == "odd.statcan.latest"

    assert table["id"] == "cpi_monthly"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["REF_DATE"]
    assert validation["limit"] == 5

    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{MEMBER_PATH}'," in validation["direct_sql"]
    assert "LOAD zipfs" not in validation["odd_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert "WHERE GEO = 'Canada' AND \"Products and product groups\" = 'All-items'" in sql
        assert "ORDER BY REF_DATE DESC" in sql
        assert "LIMIT 5" in sql


def test_statcan_discovery_pins_full_table_column_types() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    assert "'cpi_monthly' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{MEMBER_PATH}' AS path" in discover_sql
    assert ";" not in discover_sql.strip().rstrip(";")

    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "columns": FULL_TABLE_COLUMNS}

    direct_sql = source["tables"][0]["validations"][0]["direct_sql"]
    for column, column_type in FULL_TABLE_COLUMNS.items():
        assert f"'{column}': '{column_type}'" in direct_sql


def test_statcan_table_metadata_explains_cpi_pitfalls() -> None:
    source = _source()
    table = source["tables"][0]
    columns_hint = table["columns_hint"]
    assert set(columns_hint) == set(FULL_TABLE_COLUMNS)
    assert "v41690973" in columns_hint["VECTOR"]
    assert "2.10 and 2.100" in columns_hint["COORDINATE"]
    assert "double-quoted" in columns_hint["Products and product groups"]

    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "geography" in ask_for
    assert "product group" in ask_for
    assert "terminated = 't'" in ask_for

    warnings = "\n".join(table["warnings"])
    assert "community zipfs behind the facade" in warnings
    assert "18100004.csv from 18100004-eng.zip" in warnings
    assert '"Products and product groups"' in warnings
    assert "2002=100" in warnings and "1992=100" in warnings
    assert "COORDINATE and TERMINATED are pinned to VARCHAR" in warnings
    assert "monthly CPI release" in warnings
    assert "Statistics Canada Open Licence" in warnings
