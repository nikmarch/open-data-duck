from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "statcan.interprovincial-trade"
NAMESPACE = "odd.statcan_interprovincial_trade.latest"
ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
PRODUCT_IDS = {"trade_flows_summary": "12100088", "trade_flows_detail": "12100101"}
# The summary file is in millions with one decimal; the detail file in thousands, whole numbers.
VALUE_TYPES = {"trade_flows_summary": "DOUBLE", "trade_flows_detail": "BIGINT"}
SCALES = {"trade_flows_summary": "millions", "trade_flows_detail": "thousands"}
COLUMNS = ["year", "area", "dguid", "flow", "product", "value", "scale", "status", "terminated", "vector"]
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _member(table_id: str) -> str:
    pid = PRODUCT_IDS[table_id]
    return f"zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv"


def _facade_over(table_id: str, tmp_path: Path, *rows: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over a local CSV laid out like the publisher's file."""
    header = (
        '"REF_DATE","GEO","DGUID","Trade flow detail","Product","UOM","UOM_ID","SCALAR_FACTOR","SCALAR_ID",'
        '"VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"'
    )
    fixture = tmp_path / "table.csv"
    fixture.write_text("\ufeff" + "\n".join([header, *rows]) + "\n", encoding="utf-8")
    sql = _paths()[table_id]
    assert sql.count(_member(table_id)) == 1
    return duckdb.connect().sql(sql.replace(_member(table_id), str(fixture)))


def _row(table_id: str, value: str, status: str = "", terminated: str = "", flow: str = "To Quebec") -> str:
    decimals = "1" if table_id == "trade_flows_summary" else "0"
    return (
        f'"2023","Ontario","2016A000235","{flow}","Total products","Dollars","81","{SCALES[table_id]}","6",'
        f'"v63625372","7.8.1","{value}","{status}","","{terminated}","{decimals}"'
    )


def test_source_is_statcan_open_licence_with_one_zip_per_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"][0] == "trade"
    assert [area["code"] for area in source["geography"]] == ["CA"]
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    for part in ("12-10-0088-01", "12-10-0101-01", "permission of Statistics Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == f"{ZIP_BASE}12100088-eng.zip"

    assert list(_tables()) == list(PRODUCT_IDS) == list(_paths())
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert _member(table_id) in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_source_sql_is_allowed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    for sql in (discover_sql, *_paths().values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_and_types(table_id: str, tmp_path: Path) -> None:
    result = _facade_over(table_id, tmp_path, _row(table_id, "12"))
    assert result.columns == COLUMNS == list(_tables()[table_id]["columns_hint"])
    types = {"year": "INTEGER", "value": VALUE_TYPES[table_id]}
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == types.get(column, "VARCHAR")


def test_summary_keeps_one_decimal_of_millions(tmp_path: Path) -> None:
    result = _facade_over("trade_flows_summary", tmp_path, _row("trade_flows_summary", "59340.6"), _row("trade_flows_summary", "-4006.6"))
    assert result.project("value, scale").fetchall() == [(59340.6, "millions"), (-4006.6, "millions")]


def test_detail_values_are_whole_thousands_and_missing_is_null_with_a_status(tmp_path: Path) -> None:
    result = _facade_over(
        "trade_flows_detail",
        tmp_path,
        _row("trade_flows_detail", "59340640"),
        _row("trade_flows_detail", "0"),
        _row("trade_flows_detail", "", "..", "t"),
    )
    assert result.project("value, scale, status, terminated").fetchall() == [
        (59340640, "thousands", None, None),
        (0, "thousands", None, None),
        (None, "thousands", "..", "t"),
    ]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_value_fails_instead_of_becoming_null(table_id: str, tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, tmp_path, _row(table_id, "x")).fetchall()


def test_flow_and_product_labels_pass_through_unchanged(tmp_path: Path) -> None:
    result = _facade_over(
        "trade_flows_summary",
        tmp_path,
        _row("trade_flows_summary", "1631156.2", flow="To Ontario"),
        _row("trade_flows_summary", "180576.8", flow="Interprovincial exports"),
    )
    assert result.project("area, flow, product").fetchall() == [
        ("Ontario", "To Ontario", "Total products"),
        ("Ontario", "Interprovincial exports", "Total products"),
    ]


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "Always filter flow and product" in text
        assert "trade inside the province" in text
        assert "Interprovincial imports of a province are not its own rows" in text
        assert "basic prices" in text
        assert "community zipfs" in text
        assert "Provincial 'International imports' exclude re-exports" in text
        assert "statcan.cimt" in text
    assert "millions of Canadian dollars" in warnings["trade_flows_summary"]
    assert "2007 to 2009 come from the older input-output tables" in warnings["trade_flows_summary"]
    assert "Three product groups end in 2021" in warnings["trade_flows_summary"]
    assert "thousands of Canadian dollars" in warnings["trade_flows_detail"]
    assert "476 products for 2010 to 2012" in warnings["trade_flows_detail"]
    assert "Do not read NULL as zero" in warnings["trade_flows_detail"]
    assert "tens of seconds" in warnings["trade_flows_detail"]
