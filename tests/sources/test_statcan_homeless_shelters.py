from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "statcan.homeless-shelters"
NAMESPACE = "odd.statcan_homeless_shelters.latest"
MEMBER = "zip://https://www150.statcan.gc.ca/n1/tbl/csv/14100353-eng.zip/14100353.csv"
TYPES = {"year": "INTEGER", "shelters": "BIGINT", "beds": "BIGINT", "series_ended": "BOOLEAN"}
HEADER = (
    '"REF_DATE","GEO","DGUID","Type of shelter","Target population","Statistics","UOM","UOM_ID",'
    '"SCALAR_FACTOR","SCALAR_ID","VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"'
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _facade_sql() -> str:
    [(name, reader, path)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("shelter_capacity", "sql")
    return path


def _row(
    statistic: str,
    value: str,
    *,
    year: str = "2025",
    geo: str = "Toronto, Ontario",
    dguid: str = "2021A00053520005",
    shelter_type: str = "Emergency shelter",
    population: str = "Total, target population",
    vector: str = "v1",
    terminated: str = "",
) -> str:
    return (
        f'"{year}","{geo}","{dguid}","{shelter_type}","{population}","{statistic}","Number","223","units","0",'
        f'"{vector}","1.1.6.1","{value}","","","{terminated}","0"'
    )


def _facade_over(tmp_path: Path, *rows: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over a local CSV laid out like the publisher's file."""
    fixture = tmp_path / "14100353.csv"
    fixture.write_text("\ufeff" + "\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    sql = _facade_sql()
    assert sql.count(MEMBER) == 1
    return duckdb.connect().sql(sql.replace(MEMBER, str(fixture)))


def test_source_is_statcan_open_licence_over_one_zip_member() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"][0] == "property-housing"
    assert source["geography"] == [{"level": "country", "code": "CA"}]
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    for part in ("Table 14-10-0353-01", "permission of Statistics Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": "https://www150.statcan.gc.ca/n1/tbl/csv/14100353-eng.zip",
    }
    assert source["discovery"]["namespace"] == NAMESPACE

    table = _table()
    assert table["ref"] == f"{NAMESPACE}.shelter_capacity"
    [validation] = table["validations"]
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["year", "shelter_type"]
    assert MEMBER in validation["direct_sql"]
    assert "zipfs" not in validation["odd_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]


def test_facade_columns_and_types_match_the_columns_hint(tmp_path: Path) -> None:
    result = _facade_over(tmp_path, _row("Number of shelters", "61"), _row("Number of beds", "3403", vector="v2"))
    assert result.columns == list(_table()["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")


def test_facade_puts_shelters_and_beds_side_by_side(tmp_path: Path) -> None:
    result = _facade_over(
        tmp_path,
        _row("Number of shelters", "61", vector="v1"),
        _row("Number of beds", "3403", vector="v2"),
        _row("Number of shelters", "0", year="2016", population="Youth", vector="v3"),
        _row("Number of beds", "0", year="2016", population="Youth", vector="v4"),
    )
    assert result.order("year, target_population").fetchall() == [
        (2016, "Toronto, Ontario", "2021A00053520005", "Emergency shelter", "Youth", 0, 0, "v3", "v4", False),
        (2025, "Toronto, Ontario", "2021A00053520005", "Emergency shelter", "Total, target population", 61, 3403, "v1", "v2", False),
    ]


def test_same_named_places_with_different_dguids_stay_separate(tmp_path: Path) -> None:
    result = _facade_over(
        tmp_path,
        _row("Number of shelters", "0", geo="Pontiac, Quebec", dguid="2021A00052482030", vector="v1"),
        _row("Number of beds", "0", geo="Pontiac, Quebec", dguid="2021A00052482030", vector="v2"),
        _row("Number of shelters", "1", geo="Pontiac, Quebec", dguid="", vector="v3"),
        _row("Number of beds", "9", geo="Pontiac, Quebec", dguid="", vector="v4"),
    )
    assert result.project("dguid, shelters, beds").order("shelters").fetchall() == [
        ("2021A00052482030", 0, 0),
        (None, 1, 9),
    ]


def test_terminated_series_flag_and_strict_casts(tmp_path: Path) -> None:
    result = _facade_over(
        tmp_path,
        _row("Number of shelters", "2", geo="Wallaceburg, Ontario", year="2021", terminated="t", vector="v1"),
        _row("Number of beds", "30", geo="Wallaceburg, Ontario", year="2021", terminated="t", vector="v2"),
    )
    assert result.project("geography, series_ended").fetchall() == [("Wallaceburg, Ontario", True)]

    with pytest.raises(duckdb.ConversionException):
        _facade_over(tmp_path, _row("Number of shelters", "x"), _row("Number of beds", "..", vector="v2")).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "not the number of homeless people" in warnings
    assert "Always filter target_population" in warnings
    assert "Do not sum across geographies" in warnings
    assert "'General - women' to 'Family'" in warnings
    assert "Wallaceburg, Ontario" in warnings and "Chatham-Kent, Ontario" in warnings
    assert "Pontiac, Quebec" in warnings
    assert "A missing community is not a zero row" in warnings
    assert "Statistics Canada Open Licence" in warnings
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
