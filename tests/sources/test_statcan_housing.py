from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statcan.housing"
NAMESPACE = "odd.statcan.latest"
ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
PRODUCT_IDS = {
    "new_housing_price_index_monthly": "18100205",
    "housing_starts_completions_monthly": "34100143",
    "housing_starts_saar_monthly": "34100158",
}
DIMENSIONS = {
    "new_housing_price_index_monthly": ["New housing price indexes"],
    "housing_starts_completions_monthly": ["Housing estimates", "Type of unit"],
    "housing_starts_saar_monthly": [],
}
VALUE_TYPES = {
    "new_housing_price_index_monthly": "DOUBLE",
    "housing_starts_completions_monthly": "BIGINT",
    "housing_starts_saar_monthly": "DOUBLE",
}
HEAD_COLUMNS = {"REF_DATE": "VARCHAR", "GEO": "VARCHAR", "DGUID": "VARCHAR"}
TAIL_COLUMNS = {
    "UOM": "VARCHAR",
    "UOM_ID": "INTEGER",
    "SCALAR_FACTOR": "VARCHAR",
    "SCALAR_ID": "INTEGER",
    "VECTOR": "VARCHAR",
    "COORDINATE": "VARCHAR",
    "VALUE": None,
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


def _member_path(table_id: str) -> str:
    pid = PRODUCT_IDS[table_id]
    return f"zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv"


def _expected_columns(table_id: str) -> dict[str, str]:
    columns = dict(HEAD_COLUMNS)
    for dimension in DIMENSIONS[table_id]:
        columns[dimension] = "VARCHAR"
    for name, column_type in TAIL_COLUMNS.items():
        columns[name] = VALUE_TYPES[table_id] if name == "VALUE" else column_type
    return columns


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_statcan_housing_reuses_the_statcan_zipfs_pattern() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Canada")
    assert "Canada Mortgage and Housing Corporation (CMHC)" in source["authority"]
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    assert "Table 18-10-0205-01" in source["attribution"]
    assert "Tables 34-10-0143-01 and 34-10-0158-01" in source["attribution"]
    assert "Canada Mortgage and Housing Corporation" in source["attribution"]
    assert "permission of Statistics Canada" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": f"{ZIP_BASE}18100205-eng.zip",
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert "auth" not in source
    assert "duckdb" not in source


def test_statcan_housing_exposes_three_table_facades_with_validation_pairs() -> None:
    tables = _tables()
    assert list(tables) == list(PRODUCT_IDS)

    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert PRODUCT_IDS[table_id][:4] in table["description"].replace("-", "")
        assert "One row is one reference month" in table["description"]
        assert set(table["columns_hint"]) == set(_expected_columns(table_id))
        assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])

        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"][0] == "REF_DATE"

        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert f"'{_member_path(table_id)}',\n" in direct_sql
        for column, column_type in _expected_columns(table_id).items():
            assert f"'{column}': '{column_type}'" in direct_sql
        assert "LOAD zipfs" not in odd_sql
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in odd_sql
        assert f"FROM {ref}\n" in odd_sql

        direct_body = direct_sql.split("\n)\n", 1)[1]
        odd_body = odd_sql.split(f"FROM {ref}\n", 1)[1]
        assert direct_body == odd_body
        assert f"LIMIT {validation['limit']};" in odd_body


def test_statcan_housing_validation_filters_hit_headline_series() -> None:
    tables = _tables()

    nhpi = tables["new_housing_price_index_monthly"]["validations"][0]["odd_sql"]
    assert "\"New housing price indexes\" = 'Total (house and land)'" in nhpi
    assert "GEO IN ('Canada', 'Toronto, Ontario', 'Vancouver, British Columbia')" in nhpi
    assert "REF_DATE IN ('2026-09', '2026-10')" in nhpi

    starts = tables["housing_starts_completions_monthly"]["validations"][0]["odd_sql"]
    assert "\"Housing estimates\" = 'Housing starts'" in starts
    assert "\"Type of unit\" = 'Total units'" in starts
    assert "GEO IN ('Canada', 'Toronto, Ontario', 'Vancouver, British Columbia')" in starts
    assert "REF_DATE IN ('2026-10', '2026-11')" in starts

    saar = tables["housing_starts_saar_monthly"]["validations"][0]["odd_sql"]
    assert "WHERE GEO = 'Canada'" in saar
    assert "SCALAR_FACTOR" in saar
    assert "ORDER BY REF_DATE DESC" in saar


def test_statcan_housing_discovery_pins_column_types_per_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql.strip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert list(rows) == list(PRODUCT_IDS)
    for table_id, row in rows.items():
        name, reader, path, layer, reader_options = row
        assert name == table_id
        assert reader == "read_csv"
        assert path == _member_path(table_id)
        assert layer is None
        assert json.loads(reader_options) == {"header": True, "columns": _expected_columns(table_id)}


def test_statcan_housing_metadata_explains_coverage_and_aggregation_traps() -> None:
    tables = _tables()

    nhpi = tables["new_housing_price_index_monthly"]
    nhpi_warnings = "\n".join(nhpi["warnings"])
    assert "18100205.csv from 18100205-eng.zip" in nhpi_warnings
    assert "new single-family houses" in nhpi_warnings
    assert "not a resale" in nhpi_warnings
    assert "VALUE IS NOT NULL" in nhpi_warnings
    assert "December 2016=100" in nhpi_warnings
    assert '"New housing price indexes"' in nhpi_warnings
    assert "201612=100" in nhpi["columns_hint"]["UOM"]
    assert "v111955442" in nhpi["columns_hint"]["VECTOR"]
    assert "component" in "\n".join(nhpi["ask_for"]).casefold()

    starts = tables["housing_starts_completions_monthly"]
    starts_warnings = "\n".join(starts["warnings"])
    assert "34100143.csv from 34100143-eng.zip" in starts_warnings
    assert "10,000 and over" in starts_warnings
    assert "odd.statcan.latest.housing_starts_saar_monthly" in starts_warnings
    assert "never sum across GEO" in starts_warnings
    assert "never add Multiples" in starts_warnings
    assert "not seasonally adjusted" in starts_warnings
    assert '"Housing estimates" and "Type of unit"' in starts_warnings
    assert "v729949" in starts["columns_hint"]["VECTOR"]
    assert "1998-10" in starts["columns_hint"]["TERMINATED"]
    ask_for = "\n".join(starts["ask_for"]).casefold()
    assert "housing starts" in ask_for
    assert "type of unit" in ask_for

    saar = tables["housing_starts_saar_monthly"]
    saar_warnings = "\n".join(saar["warnings"])
    assert "34100158.csv from 34100158-eng.zip" in saar_warnings
    assert "thousands of units" in saar_warnings
    assert "do not sum months" in saar_warnings
    assert "odd.statcan.latest.housing_starts_completions_monthly" in saar_warnings
    assert "258.438" in saar["columns_hint"]["SCALAR_FACTOR"]
    assert "v52300157" in saar["columns_hint"]["VECTOR"]

    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "Statistics Canada Open Licence" in warnings
        assert "zipfs availability" in warnings
        assert "same session" in warnings


def test_statcan_housing_is_classified_as_property_housing() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("property-housing", "developed-national")
    assert classify_source("statcan.crime", source_categories("statcan.crime"), plan.classify)[1] == "developed-national"
