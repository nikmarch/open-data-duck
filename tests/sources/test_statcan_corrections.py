from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statcan.corrections"
NAMESPACE = "odd.statcan.latest"
ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
MEASURE = "Custodial and community supervision"
PRODUCT_IDS = {
    "provincial_correctional_counts": "35100154",
    "federal_correctional_counts": "35100155",
}
FULL_TABLE_COLUMNS = {
    "REF_DATE": "VARCHAR",
    "GEO": "VARCHAR",
    "DGUID": "VARCHAR",
    MEASURE: "VARCHAR",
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


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _member_path(table_id: str) -> str:
    pid = PRODUCT_IDS[table_id]
    return f"zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv"


def test_statcan_corrections_declares_zipfs_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "CA"}]
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    assert "Table 35-10-0154-01" in source["attribution"]
    assert "Table 35-10-0155-01" in source["attribution"]
    assert "permission of Statistics Canada" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": f"{ZIP_BASE}35100154-eng.zip",
    }
    assert source["discovery"]["namespace"] == NAMESPACE


def test_statcan_corrections_validation_pairs_run_the_same_query() -> None:
    tables = _tables()
    assert list(tables) == list(PRODUCT_IDS)
    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert "One row is one fiscal year" in table["description"]
        assert set(table["columns_hint"]) == set(FULL_TABLE_COLUMNS)

        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["REF_DATE", "measure"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"'{_member_path(table_id)}'," in direct_sql
        for column, column_type in FULL_TABLE_COLUMNS.items():
            assert f"'{column}': '{column_type}'" in direct_sql
        assert "zipfs" not in odd_sql
        assert direct_sql.split("\n)\n", 1)[1] == odd_sql.split(f"FROM {ref}\n", 1)[1]


def test_statcan_corrections_discovery_pins_column_types() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(PRODUCT_IDS)
    for name, reader, path, layer, reader_options in rows:
        assert reader == "read_csv"
        assert path == _member_path(name)
        assert layer is None
        assert json.loads(reader_options) == {"header": True, "columns": FULL_TABLE_COLUMNS}


def test_statcan_corrections_warns_about_aggregation_and_coverage_traps() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        pid = PRODUCT_IDS[table_id]
        warnings = "\n".join(table["warnings"])
        assert f"{pid}.csv from {pid}-eng.zip" in warnings
        assert "never sum across measures" in warnings
        assert "never sum them across fiscal years" in warnings
        assert f'"{MEASURE}"' in warnings
        assert "Statistics Canada Open Licence" in warnings
        assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])

    provincial = "\n".join(tables["provincial_correctional_counts"]["warnings"])
    assert "Northwest Territories including Nunavut is a terminated series" in provincial
    assert "VALUE IS NOT NULL" in provincial
    assert f"{NAMESPACE}.federal_correctional_counts" in provincial

    federal = "\n".join(tables["federal_correctional_counts"]["warnings"])
    assert "not available for 2023/2024" in federal
    assert "regions are not provinces" in federal
    assert f"{NAMESPACE}.provincial_correctional_counts" in federal
