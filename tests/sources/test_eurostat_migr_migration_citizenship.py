from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_migr.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code and SDMX key slots after freq. migr_pop1ctz has no agedef dimension.
TABLES = {
    "immigration_by_citizenship": ("migr_imm1ctz", "{citizen}.{agedef}.{age}.NR.{sex}.{geo}"),
    "population_by_citizenship": ("migr_pop1ctz", "{citizen}.{age}.NR.{sex}.{geo}"),
    "citizenship_acquisitions": ("migr_acq", "{citizen}.{agedef}.{age}.NR.{sex}.{geo}"),
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
EU = set("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
EFTA = {"CH", "IS", "LI", "NO"}
CANDIDATES = {"AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA"}
LICENSED = EU | EFTA | CANDIDATES | {"EU27_2020"}
# Other geo codes in the three datasets on 2026-12-30.
UNLICENSED = {"UK", "AD", "AM", "AZ", "BY", "KG", "MC", "RU", "SM", "TJ", "US", "UZ", "EU28", "EU27_2007"}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.migr.migration-citizenship")


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _reader_sql() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(row[1] == "sql" for row in rows)
    return {row[0]: row[2] for row in rows}


def _reader_call(sql: str) -> tuple[str, str, dict]:
    match = re.search(r"open_data_api_query\(\s*'([^']+)',\s*'((?:[^']|'')+)'\)", sql)
    assert match
    return match.group(0), match.group(1), json.loads(match.group(2).replace("''", "'"))


def test_each_table_sends_its_filters_in_the_dataset_key_order() -> None:
    readers = _reader_sql()
    assert list(readers) == list(_tables()) == list(TABLES)
    for table_id, (code, key) in TABLES.items():
        _, url, options = _reader_call(readers[table_id])
        api = options["api"]
        assert url == f"{API}/{code}/A.{key}?startPeriod={{time_period:min}}&endPeriod={{time_period:max}}&format=SDMX-CSV"
        assert api["dialect"] == "sdmx"
        assert set(api["filters"]) == set(re.findall(r"\{(\w+)\}", key)) | {"time_period"}
        # api.columns map onto the CSV by position.
        assert [name for name, _ in api["columns"]] == list(_tables()[table_id]["columns_hint"])


def test_age_and_sex_are_required_and_the_error_names_the_table() -> None:
    for table_id, sql in _reader_sql().items():
        _, _, options = _reader_call(sql)
        filters = options["api"]["filters"]
        assert {name for name, spec in filters.items() if spec.get("required")} == {"age", "sex"}
        assert options["ref"] == f"{NAMESPACE}.{table_id}"
        assert options["example"] == "age = 'TOTAL' AND sex = 'T'"
        if "agedef" in filters:
            # An empty default would return both age definitions and double every count.
            assert filters["agedef"]["default"] == "COMPLET"


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    codes = LICENSED | UNLICENSED | {"XK", "EU27_2020_EFTA", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_warnings_name_the_countries_left_out() -> None:
    left_out = {
        "immigration_by_citizenship": {"UK", "AM", "AZ", "BY", "KG", "RU", "SM", "TJ", "US", "UZ"},
        "population_by_citizenship": {"UK", "AD", "AM", "AZ", "BY", "MC"},
        "citizenship_acquisitions": {"UK", "AM", "BY", "RU"},
    }
    for table_id, table in _tables().items():
        [warning] = [text for text in table["warnings"] if text.startswith("License:")]
        assert set(re.findall(r"\(([A-Z]{2})\)", warning)) == left_out[table_id]


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, key = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        pattern = re.escape(f"{API}/{code}/A.") + r"([^.]+)\." + ("COMPLET." if "agedef" in key else "") + r"TOTAL\.NR\.T\.DE\+ES\?startPeriod=(\d+)&endPeriod=(\d+)&"
        match = re.search(pattern, direct_sql)
        assert match
        citizens, first, last = match.groups()
        quoted = ", ".join(f"'{citizen}'" for citizen in citizens.split("+"))
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {NAMESPACE}.{table_id}\n" in odd_sql
        assert f"citizen IN ({quoted})" in odd_sql
        assert first == last and f"time_period = {first}" in odd_sql
        for predicate in ("age = 'TOTAL'", "sex = 'T'", "geo IN ('DE', 'ES')"):
            assert predicate in odd_sql


def test_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[a-z0-9]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
