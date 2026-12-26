from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "npc_qa.statistics"
NAMESPACE = "odd.npc_qa.latest"
EXPORT_BASE = "https://www.data.gov.qa/api/explore/v2.1/catalog/datasets/"
GDP_DATASET = "estimates-of-quarterly-gross-domestic-product-by-economic-activities-at-"
DATASETS = {
    "cpi_by_expenditure_group_monthly": "consumer-price-index-cpi-by-expenditure-group-monthly",
    "gdp_by_activity_quarterly_current": f"{GDP_DATASET}current-prices",
    "gdp_by_activity_quarterly_constant": f"{GDP_DATASET}constant-prices-2018-100-in",
    "labour_force_status_quarterly": "population-15-by-relation-to-labour-force-nationality-and-gender-quarterly",
}
# Upstream columns in file order.
UPSTREAM_COLUMNS = {
    "cpi_by_expenditure_group_monthly": ["year", "month", "lshhr", "group_code", "group", "lmjmw", "cpi_index"],
    "gdp_by_activity_quarterly_current": [
        "year", "quarter", "lrb", "isic_rev_4", "ltsnyf_tnqyh_4", "economic_activity", "lnsht_lqtsdy", "value",
    ],
    "gdp_by_activity_quarterly_constant": [
        "year", "quarter", "lrb", "international_standard_industrial_classification", "ltsnyf_lsn_y_ldwly_lmwhd",
        "economic_activity", "lnsht_lqtsdy", "value",
    ],
    "labour_force_status_quarterly": [
        "year", "quarter", "nationality", "ljnsy", "gender", "ljns", "labour_force_status", "hl_lqw_l_ml", "number",
    ],
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _url(table_id: str) -> str:
    return f"{EXPORT_BASE}{DATASETS[table_id]}/exports/parquet"


def _reader_sql() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def test_npc_qa_source_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "National Planning Council" in source["authority"]
    assert "National Planning Council, State of Qatar" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(DATASETS)


def test_npc_qa_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[A-Za-z0-9_]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


@pytest.mark.parametrize("table_id", DATASETS)
def test_npc_qa_reader_renames_columns_as_documented(table_id: str) -> None:
    """Run the reader SQL against a local table with the upstream columns."""
    sql = _reader_sql()[table_id]
    reader_call = f"read_parquet('{_url(table_id)}')"
    assert reader_call in sql

    con = duckdb.connect()
    con.execute("CREATE TABLE upstream (" + ", ".join(f'"{c}" VARCHAR' for c in UPSTREAM_COLUMNS[table_id]) + ")")
    columns = [row[0] for row in con.execute(sql.replace(reader_call, "upstream")).description]

    hints = _table(table_id)["columns_hint"]
    assert columns == list(hints)
    # Columns keep their upstream order, and each renamed Arabic column names its origin.
    for upstream, column in zip(UPSTREAM_COLUMNS[table_id], columns, strict=True):
        if column.endswith("_ar"):
            assert f"upstream column {upstream})" in hints[column]


@pytest.mark.parametrize("table_id", DATASETS)
def test_npc_qa_validation_pairs(table_id: str) -> None:
    table = _table(table_id)
    [validation] = table["validations"]

    assert table["ref"] == f"{NAMESPACE}.{table_id}"
    assert table["rows_estimate"] > 0
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert f"read_parquet('{_url(table_id)}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]


def test_npc_qa_warnings_cover_the_main_traps() -> None:
    cpi = "\n".join(_table("cpi_by_expenditure_group_monthly")["warnings"])
    assert "strptime(month, '%b')" in cpi
    assert "group_code '0' is the general index" in cpi

    for table_id in ("gdp_by_activity_quarterly_current", "gdp_by_activity_quarterly_constant"):
        gdp = "\n".join(_table(table_id)["warnings"])
        assert "There is no total row" in gdp
        assert "FISIM is negative" in gdp
        assert "replace(economic_activity, ' (FISIM)', '')" in gdp

    labour = "\n".join(_table("labour_force_status_quarterly")["warnings"])
    assert "sum(number)" in labour
    assert "Do not add quarters together" in labour
