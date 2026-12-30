from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_regional_house_prices.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code, frequency, SDMX key slots after freq, and the column that holds the place.
TABLES = {
    "regional_index_quarterly": ("prc_hpi_reg_q", "Q", ["purchase", "unit", "geo"], "geo"),
    "regional_index_annual": ("prc_hpi_reg_a", "A", ["purchase", "unit", "geo"], "geo"),
    "capital_index_quarterly": ("prc_hpi_cap_q", "Q", ["purchase", "unit", "cities"], "cities"),
    "sales_value_annual": ("prc_hpi_hsva", "A", ["unit", "geo", "purchase"], "geo"),
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
EU = set("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
EFTA = {"CH", "IS", "LI", "NO"}
CANDIDATES = {"AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA"}
LICENSED = EU | EFTA | CANDIDATES
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.prc-hpi.regional-prices")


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
    for table_id, (code, freq, dims, _) in TABLES.items():
        _, url, api = _reader_call(readers[table_id])
        key = ".".join(f"{{{dim}}}" for dim in dims)
        assert url == f"{API}/{code}/{freq}.{key}?startPeriod={{time_period:min}}&endPeriod={{time_period:max}}&format=SDMX-CSV"
        assert api["dialect"] == "sdmx"
        # api.columns map onto the CSV by position.
        columns = dict(api["columns"])
        assert list(columns) == [
            "dataflow", "last_updated", "freq", *dims, "time_period", "obs_value", "obs_flag", "conf_status",
        ]
        assert list(columns) == list(_tables()[table_id]["columns_hint"])
        period = {"Q": ("period", "VARCHAR"), "A": ("integer", "BIGINT")}[freq]
        assert (api["filters"]["time_period"]["type"], columns["time_period"]) == period


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    suffixes = ["", "3", "30", "061", "001C"]
    allowed = {country + suffix for country in LICENSED for suffix in suffixes}
    refused = {country + suffix for country in ("UK", "XK", "US", "EU", "EA") for suffix in suffixes}
    refused |= {"EU27_2020", "XDE", ""}
    values = ", ".join(f"('{code}')" for code in sorted(allowed | refused))
    data = f"(VALUES {values}, (NULL)) AS data({TABLES[table_id][3]})"
    rows = duckdb.connect().execute(sql.replace(call, data)).fetchall()
    assert {code for code, in rows} == allowed


def test_warnings_name_the_gaps_that_change_an_answer() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "Always filter unit" in warnings
        assert "License:" in warnings
    for table_id in ("regional_index_quarterly", "regional_index_annual"):
        assert "A filter on TOTAL drops Belgium" in "\n".join(tables[table_id]["warnings"])
    sales = "\n".join(tables["sales_value_annual"]["warnings"])
    assert "United Kingdom (UK) is left out" in sales
    assert "not millions" in sales


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, freq, dims, _ = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {NAMESPACE}.{table_id}\n" in odd_sql
        match = re.search(
            re.escape(f"{API}/{code}/{freq}.") + r"([^?]+)\?startPeriod=([^&]+)&endPeriod=([^&]+)&", direct_sql
        )
        assert match
        key, first, last = match.groups()
        quote = "'" if freq == "Q" else ""
        assert f"time_period BETWEEN {quote}{first}{quote} AND {quote}{last}{quote}" in odd_sql
        for dim, sent in zip(dims, key.split("."), strict=True):
            quoted = ", ".join(f"'{value}'" for value in sent.split("+"))
            predicate = f"IN ({quoted})" if "+" in sent else f"= {quoted}"
            assert f"{dim} {predicate}" in odd_sql


def test_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[a-z0-9]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
