from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_dublin.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code and SDMX key slots after freq and unit.
TABLES = {
    "outgoing_requests_annual": ("migr_dubro", ["request", "leg_prov", "partner", "applicant", "sex", "geo"]),
    "outgoing_transfers_annual": ("migr_dubto", ["leg_prov", "duration", "partner", "applicant", "sex", "geo"]),
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
EU = set("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
EFTA = {"CH", "IS", "LI", "NO"}
CANDIDATES = {"AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA"}
LICENSED = EU | EFTA | CANDIDATES | {"EU27_2020"}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.migr.dublin")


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
    for table_id, (code, dims) in TABLES.items():
        _, url, api = _reader_call(readers[table_id])
        key = ".".join(f"{{{dim}}}" for dim in dims)
        assert url == f"{API}/{code}/A.NR.{key}?startPeriod={{time_period:min}}&endPeriod={{time_period:max}}&format=SDMX-CSV"
        assert api["dialect"] == "sdmx"
        # api.columns map onto the CSV by position.
        columns = [name for name, _ in api["columns"]]
        assert columns == [
            "dataflow", "last_updated", "freq", "unit", *dims, "time_period", "obs_value", "obs_flag", "conf_status",
        ]
        assert columns == list(_tables()[table_id]["columns_hint"])


def test_breakdowns_default_to_totals() -> None:
    for table_id, sql in _reader_sql().items():
        filters = _reader_call(sql)[2]["filters"]
        assert filters.pop("time_period") == {"type": "integer"}
        # Only partner and geo return every code when they are not filtered.
        special = {"partner": "", "geo": "", "sex": "T"}
        assert {name: spec["default"] for name, spec in filters.items()} == {
            dim: special.get(dim, "TOTAL") for dim in TABLES[table_id][1]
        }


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    codes = LICENSED | {"TOTAL", "UK", "XK", "US", "EU28", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    codes_sql = f"(VALUES {values}, (NULL))"
    pairs = f"(SELECT geo, partner FROM {codes_sql} AS g(geo), {codes_sql} AS p(partner)) AS data"
    rows = duckdb.connect().execute(sql.replace(call, pairs)).fetchall()
    assert set(rows) == {(geo, partner) for geo in LICENSED for partner in LICENSED | {"TOTAL"}}


def test_warnings_name_the_areas_left_out() -> None:
    for table in _tables().values():
        [warning] = [text for text in table["warnings"] if text.startswith("License:")]
        assert "commercial" in warning
        assert set(re.findall(r"\(([A-Z]{2}\d*)\)", warning)) == {"UK", "EU28"}


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, dims = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {NAMESPACE}.{table_id}\n" in odd_sql
        match = re.search(re.escape(f"{API}/{code}/A.NR.") + r"([^?]+)\?startPeriod=(\d+)&endPeriod=(\d+)&", direct_sql)
        assert match
        key, first, last = match.groups()
        assert f"time_period BETWEEN {first} AND {last}" in odd_sql
        for dim, sent in zip(dims, key.split("."), strict=True):
            quoted = ", ".join(f"'{value}'" for value in sent.split("+"))
            predicate = f"IN ({quoted})" if "+" in sent else f"= {quoted}"
            assert f"{dim} {predicate}" in odd_sql


def test_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[a-z0-9]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
