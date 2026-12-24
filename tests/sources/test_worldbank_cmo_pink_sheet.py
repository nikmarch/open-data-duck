from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "worldbank.cmo.pink-sheet"
NAMESPACE = "odd.worldbank_cmo.latest"
BASE_URL = "https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/"
MONTHLY = BASE_URL + "CMO-Historical-Data-Monthly.xlsx"
ANNUAL = BASE_URL + "CMO-Historical-Data-Annual.xlsx"
TABLE_COLUMNS = {
    "monthly_prices": ["commodity", "unit", "period", "month", "price"],
    "monthly_indices": ["index_name", "level", "period", "month", "value"],
    "annual_prices": ["basis", "commodity", "unit", "year", "price"],
    "annual_indices": ["basis", "index_name", "level", "year", "value"],
}
TABLE_SHEETS = {
    "monthly_prices": (MONTHLY, ["Monthly Prices"]),
    "monthly_indices": (MONTHLY, ["Monthly Indices"]),
    "annual_prices": (ANNUAL, ["Annual Prices (Nominal)", "Annual Prices (Real)"]),
    "annual_indices": (ANNUAL, ["Annual Indices (Nominal)", "Annual Indices (Real)"]),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_pink_sheet_is_a_keyless_cc_by_xlsx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == (
        "https://datacatalog.worldbank.org/search/dataset/0038238/commodity-prices-history-and-projections"
    )
    assert "CC BY 4.0" in source["attribution"]
    assert "The Pink Sheet" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "Prospects Group" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["release"]["latest"]["url"] == "https://www.worldbank.org/en/research/commodity-markets"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_COLUMNS)


def test_pink_sheet_discovery_sql_is_safe_and_reads_each_sheet() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects semicolons and blocked tokens in
    # the discovery SQL and in every table SQL it emits.
    assert discover_sql.count(";") == 1
    assert not _tokens(discover_sql) & BLOCKED_TOKENS

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(TABLE_COLUMNS)
    for name, reader, path, layer, options in rows:
        assert reader == "sql" and layer is None and options is None
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        url, sheets = TABLE_SHEETS[name]
        for sheet in sheets:
            assert f"read_xlsx('{url}', sheet = '{sheet}', range = " in path
        assert "header = false, all_varchar = true" in path
        assert "TRY_CAST(d.val AS DOUBLE) IS NOT NULL" in path
        # Footnote markers (**) are stripped from series names.
        assert r"'\s*\*+$'" in path
        select_aliases = re.findall(r" AS ([a-z_]+),?\s*$", path, flags=re.MULTILINE)
        for column in TABLE_COLUMNS[name]:
            assert column in select_aliases or f"h.{column}" in path

    by_name = {row[0]: row[2] for row in rows}
    assert by_name["annual_prices"].count(" UNION ALL ") == 1
    assert by_name["annual_indices"].count(" UNION ALL ") == 1
    assert "'World Bank Commodity Price Index' THEN 'Total Index'" in by_name["annual_indices"]


def test_pink_sheet_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"]) == TABLE_COLUMNS[table_id]
        (validation,) = table["validations"]
        assert validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {NAMESPACE}.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL excel;" in direct_sql and "INSTALL httpfs;" in direct_sql
        assert f"read_xlsx('{TABLE_SHEETS[table_id][0]}'" in direct_sql
        assert f"LIMIT {validation['limit']};" in direct_sql
        assert f"LIMIT {validation['limit']};" in odd_sql
        order_by = "ORDER BY " + ", ".join(validation["order_by"])
        assert order_by in direct_sql and order_by in odd_sql

    monthly = _tables()["monthly_prices"]["validations"][0]
    assert monthly["limit"] == 9


def test_pink_sheet_warnings_cover_rotation_units_and_basis() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "about once a year" in warnings
        assert "https://www.worldbank.org/en/research/commodity-markets" in warnings

    monthly = "\n".join(tables["monthly_prices"]["warnings"])
    assert "nominal US dollars only" in monthly
    assert "never average price across commodities" in monthly
    assert "fred.series-observations" in monthly
    assert "never sum values across index_name" in "\n".join(tables["monthly_indices"]["warnings"])
    for table_id in ("annual_prices", "annual_indices"):
        assert "Always filter basis" in "\n".join(tables[table_id]["warnings"])
    assert "MUV Index" in tables["annual_prices"]["columns_hint"]["commodity"]
    assert "'(2010=100)'" in tables["monthly_prices"]["columns_hint"]["unit"]
