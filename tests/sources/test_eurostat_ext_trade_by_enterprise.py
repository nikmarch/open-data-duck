from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_tec.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code and SDMX key slots after freq.
TABLES = {
    "trade_by_size_class": ("ext_tec01", ["unit", "sizeclas", "stk_flow", "nace_r2", "partner", "geo"]),
    "trade_by_partner": ("ext_tec03", ["unit", "stk_flow", "nace_r2", "partner", "geo"]),
    "trade_by_ownership": ("ext_tec07", ["unit", "enterpr", "stk_flow", "nace_r2", "partner", "geo"]),
}
# Every other dimension returns all of its codes when it is not filtered.
DEFAULTS = {
    "trade_by_size_class": {"nace_r2": "TOTAL", "partner": "WORLD"},
    "trade_by_partner": {"nace_r2": "TOTAL"},
    "trade_by_ownership": {"nace_r2": "TOTAL", "partner": "WORLD"},
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
EU = set("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
EFTA = {"CH", "IS", "LI", "NO"}
CANDIDATES = {"AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA"}
LICENSED = EU | EFTA | CANDIDATES
# Other geo codes in each dataset on 2026-12-30.
LEFT_OUT = {
    "trade_by_size_class": {"UK", "UKN", "XK", "EU"},
    "trade_by_partner": {"UK", "UKN", "XK", "EU"},
    "trade_by_ownership": {"UK", "UKN", "XK"},
}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.ext.trade-by-enterprise")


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
        assert url == f"{API}/{code}/A.{key}?startPeriod={{time_period:min}}&endPeriod={{time_period:max}}&format=SDMX-CSV"
        assert api["dialect"] == "sdmx"
        # api.columns map onto the CSV by position.
        columns = [name for name, _ in api["columns"]]
        assert columns == ["dataflow", "last_updated", "freq", *dims, "time_period", "obs_value", "obs_flag", "conf_status"]
        assert columns == list(_tables()[table_id]["columns_hint"])


def test_only_industry_and_partner_zone_default_to_totals() -> None:
    for table_id, sql in _reader_sql().items():
        filters = _reader_call(sql)[2]["filters"]
        assert filters.pop("time_period") == {"type": "integer"}
        assert {dim: spec["default"] for dim, spec in filters.items()} == {
            dim: DEFAULTS[table_id].get(dim, "") for dim in TABLES[table_id][1]
        }
        hints = _tables()[table_id]["columns_hint"]
        for dim, total in DEFAULTS[table_id].items():
            assert f"{total} when not filtered" in hints[dim]


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    # The extra codes catch partial matches and codes Eurostat may add.
    codes = LICENSED | {"UK", "UKN", "XK", "EU", "EU27_2020", "US", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_warnings_name_the_areas_left_out() -> None:
    for table_id, table in _tables().items():
        [warning] = [text for text in table["warnings"] if text.startswith("License:")]
        assert "commercial" in warning
        assert set(re.findall(r"\(([A-Z]+)\)", warning)) == LEFT_OUT[table_id]


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, dims = TABLES[table_id]
        [validation] = table["validations"]
        match = re.search(re.escape(f"{API}/{code}/A.") + r"([^?]+)\?startPeriod=(\d+)&endPeriod=(\d+)&", validation["direct_sql"])
        assert match
        key, first, last = match.groups()
        expected = {dim: set(slot.split("+")) for dim, slot in zip(dims, key.split("."), strict=True)}
        where = validation["odd_sql"].split("WHERE", 1)[1].split("ORDER BY", 1)[0]
        actual = {
            dim: set(re.findall(r"'([^']+)'", values))
            for dim, values in re.findall(r"(\w+) (?:=|IN) (\([^)]*\)|'[^']*')", where)
        }
        assert actual == expected
        assert first == last and f"time_period = {first}" in where
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]


def test_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[a-z0-9]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
