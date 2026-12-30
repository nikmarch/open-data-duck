from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_cens21.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code and the dimension between housing and unit in the SDMX key.
TABLES = {
    "dwellings_by_construction_period": ("cens_21dwop_r3", "y_const"),
    "dwellings_by_building_type": ("cens_21dwob_r3", "building"),
    "dwellings_by_ownership": ("cens_21dwbo_r2", "building"),
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
LICENSED = {"DE", "DE3", "DE30", "DE300", "EL", "ELZZZ", "ES", "ITC4C", "CH0", "NO0A1", "LI000", "IS", "RS11", "EU27_2020"}
NOT_LICENSED = {"UK", "UKI", "UKI31", "XK", "XK000", "US", "EU28", "EU", "EA20", "DE3000", "XDE", ""}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.cens21.dwellings")


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _reader_sql() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(row[1] == "sql" for row in rows)
    return {row[0]: row[2] for row in rows}


def _reader_call(sql: str) -> tuple[str, str, dict]:
    match = re.search(r"open_data_api_query\(\s*'([^']+)',\s*'([^']+)'\)", sql)
    assert match
    return match.group(0), match.group(1), json.loads(match.group(2))["api"]


def test_each_table_sends_its_filters_in_the_dataset_key_order() -> None:
    readers = _reader_sql()
    assert list(readers) == list(_tables()) == list(TABLES)
    for table_id, (code, dim) in TABLES.items():
        _, url, api = _reader_call(readers[table_id])
        assert url == f"{API}/{code}/A.{{housing}}.{{{dim}}}.NR.{{geo}}?format=SDMX-CSV"
        assert api["dialect"] == "sdmx"
        assert list(api["filters"]) == ["housing", dim, "geo"]
        # api.columns map onto the CSV by position.
        columns = [name for name, _ in api["columns"]]
        assert columns == [
            "dataflow", "last_updated", "freq", "housing", dim, "unit", "geo",
            "time_period", "obs_value", "obs_flag", "conf_status",
        ]
        assert columns == list(_tables()[table_id]["columns_hint"])


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_regions_of_licensed_countries_only(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    values = ", ".join(f"('{code}')" for code in sorted(LICENSED | NOT_LICENSED))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_ownership_warns_that_its_total_is_occupied_homes_only() -> None:
    assert "occupied homes only" in _tables()["dwellings_by_ownership"]["warnings"][0]


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, dim = TABLES[table_id]
        [validation] = table["validations"]
        match = re.search(re.escape(f"{API}/{code}/A.") + r"([^?]+)\?format=SDMX-CSV", validation["direct_sql"])
        assert match
        slots = dict(zip(["housing", dim, "unit", "geo"], match.group(1).split("."), strict=True))
        assert slots.pop("unit") == "NR"
        expected = {name: set(slot.split("+")) for name, slot in slots.items()}
        where = validation["odd_sql"].split("WHERE", 1)[1].split("ORDER BY", 1)[0]
        actual = {
            name: set(re.findall(r"'([^']+)'", values))
            for name, values in re.findall(r"(\w+) (?:=|IN) (\([^)]*\)|'[^']*')", where)
        }
        assert actual == expected
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]


def test_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[a-z0-9]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
