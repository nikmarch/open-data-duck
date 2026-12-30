from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.statcan_crime_severity.latest"
REF = f"{NAMESPACE}.crime_severity_index"
MEMBER = "zip://https://www150.statcan.gc.ca/n1/tbl/csv/35100026-eng.zip/35100026.csv"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "statcan.crime-severity")


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path() -> str:
    [(name, reader, path)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("crime_severity_index", "sql")
    return path


def _facade_over(row: dict[str, str]) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over one fixture row keyed by the publisher's headers."""
    sql, replaced = re.subn(r"read_csv\([^)]*\)", "fixture", _path())
    assert replaced == 1
    headers = re.findall(r'"([^"]+)"', sql)
    con = duckdb.connect()
    columns = ", ".join(f'"{header}" VARCHAR' for header in headers)
    con.execute(f"CREATE TABLE fixture ({columns})")
    con.execute(f"INSERT INTO fixture VALUES ({', '.join('?' for _ in headers)})", [row.get(h) for h in headers])
    return con.sql(sql)


def test_source_declares_licence_and_zip_member() -> None:
    source = _source()
    assert source["license_url"] == "https://www.statcan.gc.ca/en/reference/licence"
    # The licence requires this notice on adapted data.
    assert source["attribution"].startswith("Adapted from Statistics Canada, Table 35-10-0026-01")
    assert "This does not constitute an endorsement by Statistics Canada of this product." in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert _table()["ref"] == REF
    assert f"read_csv('{MEMBER}'," in _path()


def test_facade_columns_types_and_missing_values() -> None:
    result = _facade_over({"REF_DATE": "2025", "VALUE": "75.01"})
    assert result.columns == list(_table()["columns_hint"])
    types = dict(zip(result.columns, map(str, result.types)))
    assert types.pop("year") == "INTEGER"
    assert types.pop("value") == "DOUBLE"
    assert set(types.values()) == {"VARCHAR"}
    assert result.project("year, value").fetchall() == [(2025, 75.01)]

    missing = _facade_over({"REF_DATE": "2015", "STATUS": ".."})
    assert missing.project("value, status").fetchall() == [(None, "..")]


def test_a_text_marker_in_the_value_fails_instead_of_becoming_null() -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over({"REF_DATE": "2025", "VALUE": "x"}).fetchall()


def test_validation_pair_runs_the_same_query() -> None:
    [validation] = _table()["validations"]
    assert validation["id"] == REF
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert MEMBER in direct_sql
    assert direct_sql.split("\n)\n", 1)[1] == odd_sql.split(f"FROM {REF}\n", 1)[1]


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = "\n".join(_table()["warnings"])
    assert "Always filter measure" in warnings
    assert "not a number or a rate of crimes" in warnings
    # The file has unflagged zeros for metropolitan youth measures.
    assert "These are not real zeros" in warnings
    assert "it can be above 100" in warnings
    assert "NULL is not zero" in warnings
