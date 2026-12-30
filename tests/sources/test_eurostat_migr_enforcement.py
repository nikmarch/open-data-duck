from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_enforcement.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code and SDMX key. The order of the dimensions differs per dataset.
TABLES = {
    "ordered_to_leave_annual": ("migr_eiord", "A.{citizen}.{age}.{sex}.PER.{geo}"),
    "returned_annual": ("migr_eirtn", "A.{citizen}.{c_dest}.{age}.{sex}.PER.{geo}"),
    "found_illegally_present_annual": ("migr_eipre", "A.{reason}.{apprehen}.{citizen}.{sex}.{age}.PER.{geo}"),
    "refused_entry_annual": ("migr_eirfs", "A.{border}.PER.{reason}.{citizen}.{geo}"),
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
    return next(source for source in registry["sources"] if source["id"] == "eurostat.migr.enforcement")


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
        assert url == f"{API}/{code}/{key}?startPeriod={{time_period:min}}&endPeriod={{time_period:max}}&format=SDMX-CSV"
        assert api["dialect"] == "sdmx"
        assert set(api["filters"]) == set(re.findall(r"\{(\w+)\}", key)) | {"time_period"}
        # api.columns map onto the CSV by position.
        assert [name for name, _ in api["columns"]] == list(_tables()[table_id]["columns_hint"])


def test_year_is_required_and_breakdowns_default_to_totals() -> None:
    for table_id, sql in _reader_sql().items():
        _, _, options = _reader_call(sql)
        filters = options["api"]["filters"]
        assert filters.pop("time_period") == {"type": "integer", "required": True}
        # Only citizen and geo return every code when they are not filtered.
        special = {"citizen": "", "geo": "", "sex": "T"}
        assert {name: spec["default"] for name, spec in filters.items()} == {
            name: special.get(name, "TOTAL") for name in filters
        }
        assert options["ref"] == f"{NAMESPACE}.{table_id}"


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    codes = LICENSED | {"UK", "XK", "US", "EU28", "EU27_2007", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_warnings_name_the_areas_left_out() -> None:
    # geo codes outside the license in Eurostat's content constraints on 2026-12-30.
    for table_id, table in _tables().items():
        [warning] = [text for text in table["warnings"] if text.startswith("License:")]
        left_out = {"UK", "EU28"} if table_id == "found_illegally_present_annual" else {"UK"}
        assert set(re.findall(r"\(([A-Z]{2}\d*)\)", warning)) == left_out


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, key = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {NAMESPACE}.{table_id}\n" in odd_sql
        match = re.search(re.escape(f"{API}/{code}/") + r"([^?]+)\?startPeriod=(\d+)&endPeriod=(\d+)&", direct_sql)
        assert match
        sent, first, last = match.groups()
        assert f"time_period BETWEEN {first} AND {last}" in odd_sql
        for slot, codes in zip(key.split("."), sent.split("."), strict=True):
            if not slot.startswith("{"):
                assert slot == codes
                continue
            quoted = ", ".join(f"'{value}'" for value in codes.split("+"))
            predicate = f"IN ({quoted})" if "+" in codes else f"= {quoted}"
            assert f"{slot[1:-1]} {predicate}" in odd_sql


def test_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[a-z0-9]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
