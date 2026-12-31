from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
NAMESPACE = "odd.statcan_property_owners.latest"
PRODUCT_IDS = {
    "owners_by_residency": "46100030",
    "owners_by_investor_status": "46100069",
    "owners_by_immigration": "46100098",
    "owners_by_property_count": "46100096",
}
TYPES = {"year": "INTEGER", "value": "DOUBLE"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.property-owners")


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _facade_over(table_id: str, row: dict[str, str]) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over one fixture row keyed by the publisher's headers."""
    sql, replaced = re.subn(r"read_csv\([^)]*\)", "fixture", _paths()[table_id])
    assert replaced == 1
    headers = re.findall(r'"([^"]+)"', sql)
    columns = ", ".join(f'"{header}" VARCHAR' for header in headers)
    con = duckdb.connect()
    con.execute(f"CREATE TABLE fixture ({columns})")
    con.execute(f"INSERT INTO fixture VALUES ({', '.join('?' for _ in headers)})", [row.get(h) for h in headers])
    return con.sql(sql)


def test_source_declares_licence_and_one_zip_per_table() -> None:
    source = _source()
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    # The licence asks for this notice; the Changes sentence covers the renames and casts.
    assert source["attribution"].startswith("Source: Statistics Canada, ")
    for part in ("Open Government Licence – Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE

    paths = _paths()
    assert list(_tables()) == list(PRODUCT_IDS) == list(paths)
    for table_id, pid in PRODUCT_IDS.items():
        assert _tables()[table_id]["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"Table 46-10-{pid[4:]}-01" in source["attribution"]
        assert f"read_csv('zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv'," in paths[table_id]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_types_and_missing_values(table_id: str) -> None:
    result = _facade_over(table_id, {"REF_DATE": "2024", "VALUE": "17.2"})
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")
    assert result.project("year, value").fetchall() == [(2024, 17.2)]

    # Alberta by residency: the value is empty and the status says why.
    missing = _facade_over(table_id, {"REF_DATE": "2024", "STATUS": "F"})
    assert missing.project("value, status").fetchall() == [(None, "F")]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_the_value_fails_instead_of_becoming_null(table_id: str) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, {"REF_DATE": "2024", "VALUE": "x"}).fetchall()


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_dimensions_keep_their_publisher_header(table_id: str) -> None:
    dimensions = {
        "owners_by_residency": {"ownership_type": "Ownership type", "residency_status": "Residency status"},
        "owners_by_investor_status": {"investor_status": "Investor status", "ownership_type": "Ownership type"},
        "owners_by_immigration": {
            "immigration_status": "Immigration status",
            "immigration_characteristic": "Immigration characteristics",
        },
        "owners_by_property_count": {"home_type": "Owner-occupied property type", "sex": "Sex of property owner"},
    }[table_id]
    dimensions |= {"properties_owned": "Number of residential properties owned", "estimate": "Estimates"}
    # Each header holds its own name, so a swapped alias shows up as a wrong value.
    row = {header: header for header in dimensions.values()} | {"REF_DATE": "2024"}
    result = _facade_over(table_id, row).project(", ".join(dimensions)).fetchall()
    assert result == [tuple(dimensions.values())]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_validation_pair_runs_the_same_query(table_id: str) -> None:
    [validation] = _tables()[table_id]["validations"]
    assert validation["id"] == f"{NAMESPACE}.{table_id}"
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert direct_sql.split("\n)\n", 1)[1] == odd_sql.split(f"FROM {NAMESPACE}.{table_id}\n", 1)[1]
    assert "estimate = '" in odd_sql
    assert f"LIMIT {validation['limit']};" in odd_sql


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for table_id in _tables():
        assert "Always filter estimate" in warnings[table_id]
        assert "no Canada total" in warnings[table_id]
        assert "NULL is not zero" in warnings[table_id]
        assert "inside one province only" in warnings[table_id]
    assert "Alberta has no split by residency" in warnings["owners_by_residency"]
    assert "not to read either as a real trend" in warnings["owners_by_residency"]
    assert "calendar year before" in warnings["owners_by_residency"]
    assert "It is not part of 'Investor'" in warnings["owners_by_investor_status"]
    assert "Income exists only where ownership_type is 'Person'" in warnings["owners_by_investor_status"]
    # Two dimensions share one column, and the percentage base changes with it.
    assert "Use one list only" in warnings["owners_by_immigration"]
    assert "share within one immigration_characteristic" in warnings["owners_by_immigration"]
    assert "929 MB" in warnings["owners_by_property_count"]
    # These two tables leave out businesses, non-residents and absent owners.
    for table_id in ("owners_by_immigration", "owners_by_property_count"):
        assert "live in a home they own" in warnings[table_id]
        assert "undercounted in Alberta" in warnings[table_id]
