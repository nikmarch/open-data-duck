from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
NAMESPACE = "odd.statcan_core_housing_need.latest"
PRODUCT_IDS = {
    "need_by_area": "46100085",
    "need_by_group": "46100074",
    "social_housing_waitlist": "46100058",
}
TYPES = {"year": "INTEGER", "value": "DOUBLE"}
SURVEY_YEARS = "2018, 2021, 2022 and 2024"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.core-housing-need")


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
    result = _facade_over(table_id, {"REF_DATE": "2024", "VALUE": "22.0"})
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")
    assert result.project("year, value").fetchall() == [(2024, 22.0)]

    # A hidden cell: the value is empty and the status says why.
    missing = _facade_over(table_id, {"REF_DATE": "2024", "STATUS": "x"})
    assert missing.project("value, status").fetchall() == [(None, "x")]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_the_value_fails_instead_of_becoming_null(table_id: str) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, {"REF_DATE": "2024", "VALUE": "x"}).fetchall()


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_dimensions_keep_their_publisher_header(table_id: str) -> None:
    dimensions = {
        "need_by_area": {
            "tenure": "Tenure including first-time homebuyer and social and affordable housing status",
            "statistic": "Core housing need statistics",
        },
        "need_by_group": {
            "tenure": "Tenure",
            "population_group": "Sociodemographic characteristics",
            "housing_need": "Core housing need",
            "statistic": "Statistics",
        },
        "social_housing_waitlist": {
            "tenure": "Tenure including social and affordable housing",
            "waitlist_status": "Waitlist status including length of time",
            "statistic": "Statistics",
        },
    }[table_id]
    dimensions |= {"area": "GEO"}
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
    # Counts, percentages and confidence limits share the value column.
    assert "statistic = '" in odd_sql
    assert "tenure = '" in odd_sql
    assert f"LIMIT {validation['limit']};" in odd_sql


def test_every_table_says_which_years_exist() -> None:
    for table in _tables().values():
        assert "2018, 2021, 2022 or 2024" in table["columns_hint"]["year"]
        assert SURVEY_YEARS in table["ask_for"][0]
        assert any(SURVEY_YEARS in warning and "not a yearly series" in warning for warning in table["warnings"])


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for table_id in _tables():
        assert "Always filter statistic" in warnings[table_id]
        assert "NULL is not zero" in warnings[table_id]
        assert "never sum" in warnings[table_id]
        assert "no pinned release" in warnings[table_id].lower()
    assert "Do not sum across area" in warnings["need_by_area"]
    assert "leaves out Yukon" in warnings["need_by_area"]
    # One column holds thirteen population lists with different totals.
    assert "13 lists in one column" in warnings["need_by_group"]
    assert "counts people, not households" in warnings["need_by_group"]
    assert "never sum across lists" in warnings["need_by_group"]
    assert "not the group's share of everyone in need" in warnings["need_by_group"]
    assert "'0s' means the estimate rounds to zero" in warnings["need_by_group"]
    assert "have 0 persons in core housing need" in warnings["need_by_group"]
    assert "status is the household's" in warnings["social_housing_waitlist"]
    assert "only for 2018" in warnings["social_housing_waitlist"]
    assert "total row is 100" in warnings["social_housing_waitlist"]
