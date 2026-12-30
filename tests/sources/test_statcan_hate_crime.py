from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.statcan_hate_crime.latest"
ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
PRODUCT_IDS = {"by_motivation": "35100066", "by_area": "35100191"}
DIMENSIONS = {"by_motivation": "Type of motivation", "by_area": "Statistics"}
TYPES = {"year": "INTEGER", "incidents": "BIGINT", "value": "DOUBLE", "series_ended": "BOOLEAN"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.hate-crime")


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
        f'"REF_DATE","GEO","DGUID","{DIMENSIONS[table_id]}","UOM","UOM_ID","SCALAR_FACTOR","SCALAR_ID",'
        '"VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"'
    )
    fixture = tmp_path / "table.csv"
    fixture.write_text("\ufeff" + "\n".join([header, *rows]) + "\n", encoding="utf-8")
    sql = _paths()[table_id]
    assert sql.count(_member(table_id)) == 1
    return duckdb.connect().sql(sql.replace(_member(table_id), str(fixture)))


def _row(value: str, status: str = "", terminated: str = "") -> str:
    return f'"2025","Ontario [35]","2021A000235","Member","Number","223","units","0","v1","4.1","{value}","{status}","","{terminated}","0"'


def test_source_is_open_government_licence_with_one_zip_per_table() -> None:
    source = _source()
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    for part in ("35-10-0066-01", "35-10-0191-01", "Open Government Licence – Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE

    assert list(_tables()) == list(PRODUCT_IDS) == list(_paths())
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert _member(table_id) in table["validations"][0]["direct_sql"]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_and_types(table_id: str, tmp_path: Path) -> None:
    result = _facade_over(table_id, tmp_path, _row("12"))
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")


def test_suppressed_values_are_null_with_a_status_and_zero_stays_zero(tmp_path: Path) -> None:
    result = _facade_over("by_motivation", tmp_path, _row("0"), _row("", "x"), _row("", "..", "t"))
    assert result.project("incidents, status, series_ended").fetchall() == [
        (0, None, False),
        (None, "x", False),
        (None, "..", True),
    ]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_value_fails_instead_of_becoming_null(table_id: str, tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, tmp_path, _row("F")).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "do not measure all hate crime" in text
        assert "Halifax" in text
    assert "Do not sum all motivations" in warnings["by_motivation"]
    assert "Do not read NULL as zero" in warnings["by_motivation"]
    assert "counted beside the older groups, not inside them" in warnings["by_motivation"]
    assert "There is no row named Canada" in warnings["by_area"]
    assert "Always filter statistic" in warnings["by_area"]
    # The 11 types that add up to the national total are all named.
    types_warning = next(w for w in _tables()["by_motivation"]["warnings"] if "sum of 11 types" in w)
    assert len(re.findall(r"'[^']+'", types_warning.split("sum of 11 types")[1])) == 11
