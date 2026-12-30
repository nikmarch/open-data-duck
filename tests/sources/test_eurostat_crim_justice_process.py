from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_justice_process.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code and SDMX key slots after freq.
TABLES = {
    "persons_by_citizenship": ("crim_just_ctz", ["leg_stat", "citizen", "unit", "geo"]),
    "persons_by_sex": ("crim_just_sex", ["leg_stat", "sex", "unit", "geo"]),
    "persons_by_age": ("crim_just_age", ["leg_stat", "age", "unit", "geo"]),
    "justice_personnel": ("crim_just_job", ["isco08", "sex", "unit", "geo"]),
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
EU = set("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
EFTA = {"CH", "IS", "LI", "NO"}
CANDIDATES = {"AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA"}
LICENSED = EU | EFTA | CANDIDATES
UK_PARTS = {"UKC-L", "UKM", "UKN"}
# Other geo codes in all four datasets on 2026-12-30.
LEFT_OUT = UK_PARTS | {"XK"}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.crim.justice-process")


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
        assert list(api["filters"]) == [*dims, "time_period"]
        # api.columns map onto the CSV by position.
        columns = [name for name, _ in api["columns"]]
        assert columns == ["dataflow", "last_updated", "freq", *dims, "time_period", "obs_value", "obs_flag", "conf_status"]
        assert columns == list(_tables()[table_id]["columns_hint"])


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    # The extra codes catch partial matches and codes Eurostat may add.
    codes = LICENSED | UK_PARTS | {"UK", "XK", "EU_V", "EU27_2020", "US", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_warnings_name_the_areas_left_out() -> None:
    for table in _tables().values():
        [warning] = [text for text in table["warnings"] if text.startswith("License:")]
        assert "commercial" in warning
        assert set(re.findall(r"\(([A-Z][A-Z_-]+)\)", warning)) == LEFT_OUT


def test_every_table_warns_that_counts_and_rates_share_a_column() -> None:
    for table in _tables().values():
        assert any(text.startswith("Always filter unit.") for text in table["warnings"])
        assert "unit = 'NR'" in table["validations"][0]["odd_sql"]


def test_sex_table_warns_about_wrong_source_values() -> None:
    text = " ".join(_tables()["persons_by_sex"]["warnings"])
    for part in ("Czechia 2023", "Italy's convicted men and women look swapped", "Lithuania's M and F counts"):
        assert part in text


def test_citizenship_table_explains_the_rate_denominator() -> None:
    text = " ".join(_tables()["persons_by_citizenship"]["warnings"])
    assert "not per 100,000 foreigners" in text


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, dims = TABLES[table_id]
        [validation] = table["validations"]
        match = re.search(re.escape(f"{API}/{code}/A.") + r"([^?]+)\?startPeriod=(\d+)&endPeriod=(\d+)&", validation["direct_sql"])
        assert match
        key, first, last = match.groups()
        expected = {}
        for dim, slot in zip(dims, key.split("."), strict=True):
            if slot:
                expected[dim] = set(slot.split("+"))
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
