from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.statcan_asking_rents.latest"
MEMBER = "zip://https://www150.statcan.gc.ca/n1/tbl/csv/46100092-eng.zip/46100092.csv"
TYPES = {"quarter_start": "DATE", "average_rent_cad": "INTEGER"}
HEADER = (
    '"REF_DATE","GEO","DGUID","Rental unit type","Estimates","UOM","UOM_ID","SCALAR_FACTOR","SCALAR_ID",'
    '"VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"'
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.asking-rents")


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _facade_sql() -> str:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [("rents_quarterly", "sql")]
    return rows[0][2]


def _facade_over(tmp_path: Path, *rows: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over a local CSV laid out like the publisher's file."""
    fixture = tmp_path / "46100092.csv"
    fixture.write_text("\ufeff" + "\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    sql = _facade_sql()
    assert sql.count(MEMBER) == 1
    return duckdb.connect().sql(sql.replace(MEMBER, str(fixture)))


def _row(
    value: str,
    status: str = "",
    geo: str = "Toronto, Census metropolitan area (CMA)",
    dguid: str = "2021S0503535",
    estimate: str = "Average asking rent",
    ref_date: str = "2026-07",
) -> str:
    return (
        f'"{ref_date}","{geo}","{dguid}","Apartment - 2 bedrooms","{estimate}","Dollars","81","units","0",'
        f'"v1869780583","27.3.1","{value}","{status}","","","0"'
    )


def test_source_is_statcan_open_licence_over_one_zip_member() -> None:
    source = _source()
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    for part in ("46-10-0092-01", "permission of Statistics Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["categories"] == ["property-housing"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == "https://www150.statcan.gc.ca/n1/tbl/csv/46100092-eng.zip"

    table = _table()
    assert table["id"] == "rents_quarterly"
    assert table["ref"] == f"{NAMESPACE}.rents_quarterly"
    (validation,) = table["validations"]
    assert validation["id"] == table["ref"]
    assert MEMBER in validation["direct_sql"]
    assert table["ref"] in validation["odd_sql"]
    assert MEMBER in _facade_sql()


def test_facade_columns_and_types(tmp_path: Path) -> None:
    result = _facade_over(tmp_path, _row("2680"))
    assert result.columns == list(_table()["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")


def test_quarter_becomes_a_date_and_the_cma_suffix_is_dropped(tmp_path: Path) -> None:
    result = _facade_over(
        tmp_path,
        _row("2560", ref_date="2019-01"),
        _row("1300", geo="All census metropolitan areas", dguid=""),
        _row("1650", geo="St. John's, Census metropolitan area (CMA)", dguid="2021S0503001"),
        _row("2100", geo="Ottawa - Gatineau (Ontario part), Census metropolitan area (CMA)", dguid="2021S050535505"),
    )
    assert result.project("quarter_start, area, dguid, average_rent_cad").fetchall() == [
        (date(2019, 1, 1), "Toronto", "2021S0503535", 2560),
        (date(2026, 7, 1), "All census metropolitan areas", None, 1300),
        (date(2026, 7, 1), "St. John's", "2021S0503001", 1650),
        (date(2026, 7, 1), "Ottawa - Gatineau (Ontario part)", "2021S050535505", 2100),
    ]


def test_missing_values_are_null_with_a_status_and_flagged_values_keep_their_flag(tmp_path: Path) -> None:
    result = _facade_over(
        tmp_path,
        _row("2680"),
        _row("2160", estimate="Average paid rent"),
        _row("1890", "E"),
        _row("", ".."),
        _row("", "F"),
    )
    assert result.project("estimate, average_rent_cad, status").fetchall() == [
        ("Average asking rent", 2680, None),
        ("Average paid rent", 2160, None),
        ("Average asking rent", 1890, "E"),
        ("Average asking rent", None, ".."),
        ("Average asking rent", None, "F"),
    ]


def test_a_text_marker_in_value_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(tmp_path, _row("F")).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    table = _table()
    text = "\n".join(table["warnings"])
    assert "Always filter estimate" in text
    assert "moving average of the last three quarters" in text
    assert "no total across unit types" in text
    assert "experimental" in text
    assert "Do not read NULL as zero" in text
    assert "Ottawa - Gatineau is split" in text
    assert table["columns_hint"]["estimate"].startswith("VARCHAR 'Average asking rent'")
    assert set(table["ask_for"]) >= {"asking rent or paid rent", "type of home and number of bedrooms"}
