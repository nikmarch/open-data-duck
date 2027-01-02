from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


SOURCE_ID = "statcan.trade-by-agreement"
NAMESPACE = "odd.statcan_trade_by_agreement.latest"
MEMBER = "zip://https://www150.statcan.gc.ca/n1/tbl/csv/12100174-eng.zip/12100174.csv"
COLUMNS = [
    "month", "flow", "agreement", "agreement_status", "product", "product_code", "product_level",
    "value_cad_thousand", "status", "vector",
]  # fmt: skip
TYPES = {"value_cad_thousand": "DOUBLE"}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip
HEADER = (
    '"REF_DATE","GEO","DGUID","Trade","Free Trade Agreement",'
    '"North American Product Classification System (NAPCS)","UOM","UOM_ID","SCALAR_FACTOR","SCALAR_ID",'
    '"VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"'
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _facade_sql() -> str:
    [(name, reader, path)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("trade_by_agreement", "sql")
    return path


def _facade_over(tmp_path: Path, *rows: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over a local CSV laid out like the publisher's file."""
    fixture = tmp_path / "12100174.csv"
    fixture.write_text("\ufeff" + "\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    sql = _facade_sql()
    assert sql.count(MEMBER) == 1
    return duckdb.connect().sql(sql.replace(MEMBER, str(fixture)))


def _row(agreement: str, product: str, value: str, status: str = "", flow: str = "Export", month: str = "2024-01") -> str:
    return (
        f'"{month}","Canada","2021A000011124","{flow}","{agreement}","{product}","Dollars","81","thousands","3",'
        f'"v1566934494","1.2.1.1","{value}","{status}","","","1"'
    )


def test_source_is_statcan_open_licence_with_one_zip_member() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"][0] == "trade"
    assert [area["code"] for area in source["geography"]] == ["CA"]
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    for part in ("12-10-0174-01", "with the permission of Statistics Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == "https://www150.statcan.gc.ca/n1/tbl/csv/12100174-eng.zip"

    table = _table()
    assert table["ref"] == f"{NAMESPACE}.trade_by_agreement"
    assert table["rows_basis"] == "full"
    [validation] = table["validations"]
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["month", "flow", "agreement"]
    assert MEMBER in validation["direct_sql"]
    assert f"FROM {table['ref']}\n" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "product_level = 'total'" in validation["odd_sql"]


def test_source_sql_is_allowed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    for sql in (discover_sql, _facade_sql()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, _facade_sql()) is True


def test_facade_columns_and_types(tmp_path: Path) -> None:
    result = _facade_over(tmp_path, _row("Total of all countries", "Total of all merchandise", "60999256.2"))
    assert result.columns == COLUMNS == list(_table()["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")
    assert result.fetchall() == [
        ("2024-01", "Export", "Total of all countries", None, "Total of all merchandise", None, "total", 60999256.2, None, "v1566934494"),
    ]


@pytest.mark.parametrize(
    ("label", "agreement", "status"),
    [
        (
            "Canada-United States-Mexico Agreement (CUSMA), in force from 2020/07 to present",
            "Canada-United States-Mexico Agreement (CUSMA)",
            "in force from 2020/07 to present",
        ),
        (
            "North American Free Trade Agreement (NAFTA), superseded by CUSMA, in force from 1994/01 to 2020/06",
            "North American Free Trade Agreement (NAFTA)",
            "superseded by CUSMA, in force from 1994/01 to 2020/06",
        ),
        # A comma inside the name continues with a capital letter, so it stays in the name.
        (
            "Canada-Guatemala, Nicaragua and El Salvador Free Trade Agreement, negotiations",
            "Canada-Guatemala, Nicaragua and El Salvador Free Trade Agreement",
            "negotiations",
        ),
        ("Canada-Indonesia Comprehensive Economic Partnership Agreement, signed", "Canada-Indonesia Comprehensive Economic Partnership Agreement", "signed"),
        ("Trans-Pacific Partnership (TPP), inactive", "Trans-Pacific Partnership (TPP)", "inactive"),
        ("Total of all countries", "Total of all countries", None),
    ],
)
def test_agreement_label_splits_into_name_and_status(tmp_path: Path, label: str, agreement: str, status: str | None) -> None:
    result = _facade_over(tmp_path, _row(label, "Total of all merchandise", "1.0"))
    assert result.project("agreement, agreement_status").fetchall() == [(agreement, status)]


@pytest.mark.parametrize(
    ("label", "code", "level"),
    [
        ("Total of all merchandise", None, "total"),
        ("Energy products [C12]", "C12", "section"),
        ("Crude oil and crude bitumen [C121]", "C121", "subsection"),
        ("Crude oil and bitumen [141]", "141", "group"),
        ("Published products and recorded media (except software) [481C]", "481C", "group"),
        # Brackets inside the label do not count, only the trailing code.
        ("Canola (including rapeseed) [113]", "113", "group"),
    ],
)
def test_product_code_and_level_come_from_the_label(tmp_path: Path, label: str, code: str | None, level: str) -> None:
    result = _facade_over(tmp_path, _row("Total of all countries", label, "1.0"))
    assert result.project("product, product_code, product_level").fetchall() == [(label, code, level)]


def test_zero_stays_zero_and_a_missing_value_is_null_with_its_status(tmp_path: Path) -> None:
    result = _facade_over(
        tmp_path,
        _row("Total of all countries", "Coal [144]", "0.0"),
        _row("Total of all countries", "Coal [144]", "", "..", flow="Import"),
    )
    assert result.project("flow, value_cad_thousand, status").fetchall() == [("Export", 0.0, None), ("Import", None, "..")]


def test_a_text_marker_in_value_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(tmp_path, _row("Total of all countries", "Coal [144]", "F")).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    text = "\n".join(_table()["warnings"])
    assert "Never add agreements together" in text
    assert "NAFTA and CUSMA cover the same three countries" in text
    assert "long before it existed" in text
    assert "Filter on agreement, which ODD keeps free of the status" in text
    assert "United Kingdom up to 2020-12" in text
    assert "Do not add across levels" in text
    assert "Zero is not missing" in text
    assert "124 MB" in text and "community zipfs" in text
    assert "statcan.cimt" in text
