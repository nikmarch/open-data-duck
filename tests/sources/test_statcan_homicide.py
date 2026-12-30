from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
NAMESPACE = "odd.statcan_homicide.latest"
PRODUCT_IDS = {
    "victims_by_province": "35100068",
    "victims_by_metro_area": "35100071",
    "victims_by_method": "35100069",
    "victims_by_firearm_type": "35100170",
    "victims_and_accused_by_age": "35100060",
    "victims_by_indigenous_identity": "35100156",
    "victims_by_racialized_group": "35100206",
}
TYPES = {"year": "INTEGER", "value": "DOUBLE"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.homicide")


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
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    # The licence requires this notice on adapted data.
    assert source["attribution"].startswith("Adapted from Statistics Canada, ")
    assert "This does not constitute an endorsement by Statistics Canada of this product." in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE

    paths = _paths()
    assert list(_tables()) == list(PRODUCT_IDS) == list(paths)
    for table_id, pid in PRODUCT_IDS.items():
        assert _tables()[table_id]["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"35-10-{pid[4:]}-01" in source["attribution"]
        assert f"read_csv('zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv'," in paths[table_id]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_types_and_missing_values(table_id: str) -> None:
    result = _facade_over(table_id, {"REF_DATE": "2025", "VALUE": "1.61"})
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")
    assert result.project("year, value").fetchall() == [(2025, 1.61)]

    missing = _facade_over(table_id, {"REF_DATE": "2025", "STATUS": ".."})
    assert missing.project("value, status").fetchall() == [(None, "..")]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_the_value_fails_instead_of_becoming_null(table_id: str) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, {"REF_DATE": "2025", "VALUE": "x"}).fetchall()


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_validation_pair_runs_the_same_query(table_id: str) -> None:
    [validation] = _tables()[table_id]["validations"]
    assert validation["id"] == f"{NAMESPACE}.{table_id}"
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert direct_sql.split("\n)\n", 1)[1] == odd_sql.split(f"FROM {NAMESPACE}.{table_id}\n", 1)[1]


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for table_id, table in _tables().items():
        assert "count the same victims" in warnings[table_id]
        assert "the year police report it" in warnings[table_id]
        if "measure" in table["columns_hint"]:
            assert "Always filter measure" in warnings[table_id]
    assert "a separate series that ends in 1998" in warnings["victims_by_province"]
    assert "not zero" in warnings["victims_by_metro_area"]
    assert "It does not mean convicted" in warnings["victims_and_accused_by_age"]
    # A detailed group's percentage is of racialized victims, not of all victims.
    for table_id in ("victims_by_firearm_type", "victims_by_racialized_group"):
        assert "two different bases" in warnings[table_id]
