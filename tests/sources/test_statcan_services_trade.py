from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.statcan_services_trade.latest"
ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
PRODUCT_IDS = {
    "commercial_services_by_country": "12100145",
    "services_by_partner_quarterly": "12100157",
    "services_monthly": "12100144",
}
# Dimension headers exactly as the publisher writes them; the monthly file's
# seasonal adjustment header ends with a space.
DIMENSIONS = {
    "commercial_services_by_country": ["Trade", "Trade partners", "Categories of commercial services"],
    "services_by_partner_quarterly": ["Trade", "Seasonal adjustment", "Principal trading partners"],
    "services_monthly": ["Trade", "Trade partners", "Service categories", "Seasonal adjustment "],
}
TYPES = {
    "year": "INTEGER",
    "quarter": "INTEGER",
    "quarter_start": "DATE",
    "month": "DATE",
    "value_cad_million": "BIGINT",
    "seasonally_adjusted": "BOOLEAN",
    "preliminary": "BOOLEAN",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.services-trade")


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
    dimensions = ",".join(f'"{name}"' for name in DIMENSIONS[table_id])
    header = (
        f'"REF_DATE","GEO","DGUID",{dimensions},"UOM","UOM_ID","SCALAR_FACTOR","SCALAR_ID",'
        '"VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"'
    )
    fixture = tmp_path / "table.csv"
    fixture.write_text("\ufeff" + "\n".join([header, *rows]) + "\n", encoding="utf-8")
    sql = _paths()[table_id]
    assert sql.count(_member(table_id)) == 1
    return duckdb.connect().sql(sql.replace(_member(table_id), str(fixture)))


def _row(table_id: str, ref_date: str, value: str, status: str = "", symbol: str = "", adjustment: str = "Not seasonally adjusted") -> str:
    members = {
        "commercial_services_by_country": '"Exports","United States","Commercial services, total"',
        "services_by_partner_quarterly": f'"Receipts","{adjustment}","United States"',
        "services_monthly": f'"Exports (receipts)","All countries","Total services","{adjustment}"',
    }[table_id]
    return (
        f'"{ref_date}","Canada","2016A000011124",{members},"Dollars","81","millions","6",'
        f'"v1","1.1.1.1","{value}","{status}","{symbol}","","0"'
    )


FIRST_PERIOD = {
    "commercial_services_by_country": "2015",
    "services_by_partner_quarterly": "2010-04",
    "services_monthly": "2010-06",
}


def test_source_is_statcan_open_licence_with_one_zip_per_table() -> None:
    source = _source()
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    for part in ("12-10-0145-01", "12-10-0157-01", "12-10-0144-01", "permission of Statistics Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"] == {"method": "static-zip-member", "url": f"{ZIP_BASE}12100145-eng.zip"}
    assert source["categories"] == ["trade"]

    assert list(_tables()) == list(PRODUCT_IDS) == list(_paths())
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert _member(table_id) in validation["direct_sql"]
        assert "zipfs" not in validation["odd_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert f"LIMIT {validation['limit']};" in validation["odd_sql"]
        assert f"LIMIT {validation['limit']};" in validation["direct_sql"]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_and_types(table_id: str, tmp_path: Path) -> None:
    result = _facade_over(table_id, tmp_path, _row(table_id, FIRST_PERIOD[table_id], "12"))
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")


def test_yearly_suppressed_values_are_null_with_a_status_and_preliminary_follows_the_symbol(tmp_path: Path) -> None:
    table_id = "commercial_services_by_country"
    result = _facade_over(
        table_id,
        tmp_path,
        _row(table_id, "2015", "0"),
        _row(table_id, "2016", "", status="x"),
        _row(table_id, "2025", "828", symbol="p"),
    )
    assert result.project("year, value_cad_million, status, preliminary").fetchall() == [
        (2015, 0, None, False),
        (2016, None, "x", False),
        (2025, 828, None, True),
    ]


def test_quarterly_period_splits_into_year_quarter_and_start_date(tmp_path: Path) -> None:
    table_id = "services_by_partner_quarterly"
    result = _facade_over(
        table_id,
        tmp_path,
        _row(table_id, "1997-01", "5564", adjustment="Seasonally adjusted"),
        _row(table_id, "2010-04", "10862"),
        _row(table_id, "2026-07", "1", adjustment="Seasonally adjusted"),
        _row(table_id, "2026-10", "2"),
    )
    assert result.project("year, quarter, quarter_start, seasonally_adjusted, value_cad_million").fetchall() == [
        (1997, 1, date(1997, 1, 1), True, 5564),
        (2010, 2, date(2010, 4, 1), False, 10862),
        (2026, 3, date(2026, 7, 1), True, 1),
        (2026, 4, date(2026, 10, 1), False, 2),
    ]


def test_monthly_trailing_space_in_header_and_label_is_trimmed(tmp_path: Path) -> None:
    table_id = "services_monthly"
    result = _facade_over(
        table_id,
        tmp_path,
        _row(table_id, "2007-01", "5917"),
        _row(table_id, "2007-01", "6408", adjustment="Seasonally adjusted "),
        _row(table_id, "2026-10", "-555", adjustment="Something else"),
    )
    assert result.project("month, seasonally_adjusted, value_cad_million").fetchall() == [
        (date(2007, 1, 1), False, 5917),
        (date(2007, 1, 1), True, 6408),
        (date(2026, 10, 1), None, -555),
    ]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_value_fails_instead_of_becoming_null(table_id: str, tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, tmp_path, _row(table_id, FIRST_PERIOD[table_id], "F")).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "Canadian dollars, not US dollars" in text
    yearly = warnings["commercial_services_by_country"]
    assert "Commercial services only" in yearly
    assert "Do not read NULL as zero" in yearly
    assert "online advertising" in yearly
    assert "counts every value twice" in yearly
    for table_id in ("services_by_partner_quarterly", "services_monthly"):
        assert "Always filter seasonally_adjusted" in warnings[table_id]
        assert "Flow labels differ" in warnings[table_id]
        assert "differ from" in warnings[table_id]  # rounded balances
    assert "excludes the United Kingdom for all years" in warnings["services_by_partner_quarterly"]
    assert "do not sum across partners" in warnings["services_by_partner_quarterly"]
    assert "estimates that Statistics Canada builds from the quarterly" in warnings["services_monthly"]
