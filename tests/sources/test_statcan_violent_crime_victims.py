from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
NAMESPACE = "odd.statcan_violent_crime_victims.latest"
PRODUCT_IDS = {
    "by_gender_age": "35100211",
    "by_gender_violation": "35100212",
    "by_age_violation": "35100213",
    "by_family_relationship": "35100216",
    "by_family_violation": "35100217",
}
AREA_TABLES = ("by_gender_age", "by_gender_violation", "by_age_violation")
FAMILY_TABLES = ("by_family_relationship", "by_family_violation")
TYPES = {"year": "INTEGER", "value": "DOUBLE"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.violent-crime-victims")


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
    assert set(row) <= set(headers)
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
        assert f"Table 35-10-{pid[4:]}-01" in source["attribution"]
        assert f"read_csv('zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv'," in paths[table_id]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_types_and_missing_values(table_id: str) -> None:
    result = _facade_over(table_id, {"REF_DATE": "2025", "VALUE": "924.52"})
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")
    assert result.project("year, value").fetchall() == [(2025, 924.52)]

    # An area before it joined the table: the value is empty and the status says why.
    missing = _facade_over(table_id, {"REF_DATE": "2009", "STATUS": ".."})
    assert missing.project("value, status").fetchall() == [(None, "..")]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_the_value_fails_instead_of_becoming_null(table_id: str) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, {"REF_DATE": "2025", "VALUE": "x"}).fetchall()


@pytest.mark.parametrize("table_id", FAMILY_TABLES)
def test_family_tables_expose_the_relationship_of_the_accused(table_id: str) -> None:
    header = "Relationship of accused to victim (family, non-family)"
    row = _facade_over(table_id, {"REF_DATE": "2025", header: "Family"})
    assert row.project("relationship").fetchall() == [("Family",)]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_validation_pair_runs_the_same_query(table_id: str) -> None:
    [validation] = _tables()[table_id]["validations"]
    assert validation["id"] == f"{NAMESPACE}.{table_id}"
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert direct_sql.split("\n)\n", 1)[1] == odd_sql.split(f"FROM {NAMESPACE}.{table_id}\n", 1)[1]
    assert "statistic = '" in odd_sql
    assert f"LIMIT {validation['limit']};" in odd_sql


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for table_id in PRODUCT_IDS:
        assert "Always filter statistic" in warnings[table_id]
        assert "counted once per incident" in warnings[table_id]
        assert "count the same victims" in warnings[table_id]
        assert "Rates use the population of the same" in warnings[table_id]
    # The area tables have late-joining metro areas and an empty Saint John row.
    for table_id in AREA_TABLES:
        assert "NULL is not zero" in warnings[table_id]
        assert "only from 2021" in warnings[table_id]
        assert "Saint John" in warnings[table_id]
        assert "Ottawa–Gatineau is two rows" in warnings[table_id]
    # The family tables are national, and drop victims with an unknown relationship.
    for table_id in FAMILY_TABLES:
        assert "Canada only" in warnings[table_id]
        assert "388,839 against 395,852" in warnings[table_id]
    # Several age groups, relationships and violations are nested in one column.
    for table_id in ("by_gender_age", *FAMILY_TABLES):
        assert "victim_age_group has three levels in one column" in warnings[table_id]
    assert "relationship has four levels in one column" in warnings["by_family_relationship"]
    assert "'Child' means the victim's child is accused" in warnings["by_family_relationship"]
    assert "violation has three levels in one column" in warnings["by_family_violation"]
