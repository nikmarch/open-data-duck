from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ssb.statbank.population"
NAMESPACE = "odd.ssb_statbank.latest"
CSV_URL = (
    "https://data.ssb.no/api/pxwebapi/v2/tables/07459/data?lang=en&outputFormat=csv"
    "&valueCodes%5BRegion%5D=%2A&valueCodes%5BTid%5D=top(5)"
    "&valueCodes%5BContentsCode%5D=Personer1&stub=Region,Tid&heading=ContentsCode"
)
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_ssb_population_is_a_cc_by_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "Statistics Norway" in source["authority"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["population_by_region"]


def test_ssb_population_urls_are_percent_encoded() -> None:
    # A literal * makes DuckDB treat the HTTP URL as a glob.
    assert "*" not in CSV_URL
    assert "[" not in CSV_URL and "]" not in CSV_URL
    assert "/api/v0/" not in CSV_URL


def test_ssb_population_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.population_by_region"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Region", "Tid"]
    assert validation["limit"] == 10
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "'Region': 'VARCHAR'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "Region IN ('0', '0301', '4601')" in validation[sql_field]
        assert "ORDER BY Region, Tid" in validation[sql_field]
        assert "LIMIT 10" in validation[sql_field]


def test_ssb_population_discovery_row_is_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    row = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert len(row) == 1
    name, reader, path, layer, reader_options = row[0]
    assert (name, reader, path, layer) == ("population_by_region", "read_csv", CSV_URL, None)
    assert json.loads(reader_options) == {
        "header": True,
        "columns": {"Region": "VARCHAR", "Tid": "VARCHAR", "Personer1": "BIGINT"},
    }


def test_ssb_population_columns_hint_and_warnings() -> None:
    table = _source()["tables"][0]

    assert set(table["columns_hint"]) == {"Region", "Tid", "Personer1"}
    warnings = "\n".join(table["warnings"]).casefold()
    assert "top(5)" in warnings
    assert "reform" in warnings
    assert "%2a" in warnings
    assert "410" in warnings
