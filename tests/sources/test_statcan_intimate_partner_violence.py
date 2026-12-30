from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
NAMESPACE = "odd.statcan_intimate_partner_violence.latest"
PRODUCT_IDS = {
    "by_gender_area": "35100218",
    "by_age_area": "35100219",
    "by_relationship": "35100220",
    "by_violation": "35100221",
}
TYPES = {"year": "INTEGER", "value": "DOUBLE"}
RELATIONSHIP_HEADER = "Relationship of accused to victim (intimate partner, non-intimate partner)"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.intimate-partner-violence")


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
        assert f"Table 35-10-{pid[4:]}-01" in source["attribution"]
        assert f"read_csv('zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv'," in paths[table_id]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_types_and_missing_values(table_id: str) -> None:
    result = _facade_over(table_id, {"REF_DATE": "2025", "VALUE": "565.67"})
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")
    assert result.project("year, value").fetchall() == [(2025, 565.67)]

    # An area before it joined the table: the value is empty and the status says why.
    missing = _facade_over(table_id, {"REF_DATE": "2009", "STATUS": ".."})
    assert missing.project("value, status").fetchall() == [(None, "..")]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_the_value_fails_instead_of_becoming_null(table_id: str) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, {"REF_DATE": "2025", "VALUE": "x"}).fetchall()


def test_every_table_keeps_the_relationship_and_statistic_columns() -> None:
    # The two filters every query needs: intimate partner or not, and count or rate.
    for table_id, path in _paths().items():
        assert f'"{RELATIONSHIP_HEADER}" AS relationship' in path
        assert '"Statistics" AS statistic' in path
        hints = _tables()[table_id]["columns_hint"]
        assert "'Intimate partner'" in hints["relationship"]
        assert hints["statistic"] == "VARCHAR 'Number of victims' or 'Rate per 100,000 population'."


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
    for table_id in _tables():
        assert "Always filter statistic" in warnings[table_id]
        assert "counted once per incident" in warnings[table_id]
        assert "count the same victims" in warnings[table_id]
        assert "Rates use the population of the same" in warnings[table_id]
    # The area tables have late-joining metro areas and an empty Saint John row.
    for table_id in ("by_gender_area", "by_age_area"):
        assert "NULL is not zero" in warnings[table_id]
        assert "only from 2021" in warnings[table_id]
        assert "Saint John" in warnings[table_id]
        assert "Ottawa–Gatineau is two rows" in warnings[table_id]
    # The national tables have nested categories in one column.
    assert "four levels in one column" in warnings["by_relationship"]
    assert "three levels in one column" in warnings["by_violation"]
    for table_id in ("by_relationship", "by_violation"):
        assert "Canada only" in warnings[table_id]
