from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_asylum_backlog.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
# Dataset code and SDMX key. migr_asywitha has age before unit.
TABLES = {
    "pending_applications_monthly": ("migr_asypenctzm", "M.PER.{citizen}.{sex}.{age}.{geo}"),
    "final_decisions_annual": ("migr_asydcfina", "A.PER.{citizen}.{sex}.{age}.{decision}.{geo}"),
    "withdrawn_applications_annual": ("migr_asywitha", "A.{age}.PER.{citizen}.{sex}.{withdraw}.{geo}"),
    "resettled_annual": ("migr_asyresa", "A.PER.{citizen}.{sex}.{age}.{geo}"),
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
    return next(source for source in registry["sources"] if source["id"] == "eurostat.migr.asylum-backlog")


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
        dims = ["freq", *("unit" if slot == "PER" else slot.strip("{}") for slot in key.split(".")[1:])]
        columns = [name for name, _ in api["columns"]]
        assert columns == ["dataflow", "last_updated", *dims, "time_period", "obs_value", "obs_flag", "conf_status"]
        assert columns == list(_tables()[table_id]["columns_hint"])


def test_period_is_required_and_breakdowns_default_to_totals() -> None:
    for table_id, sql in _reader_sql().items():
        _, _, options = _reader_call(sql)
        filters = options["api"]["filters"]
        monthly = table_id.endswith("_monthly")
        assert filters.pop("time_period") == {"type": "period" if monthly else "integer", "required": True}
        assert dict(options["api"]["columns"])["time_period"] == ("VARCHAR" if monthly else "BIGINT")
        # Only citizen and geo return every code when they are not filtered.
        special = {"citizen": "", "geo": "", "sex": "T"}
        assert {name: spec["default"] for name, spec in filters.items()} == {
            name: special.get(name, "TOTAL") for name in filters
        }
        assert options["ref"] == f"{NAMESPACE}.{table_id}"
        assert options["example"] == ("time_period = '2026-09'" if monthly else "time_period = 2025")


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    codes = LICENSED | {"UK", "XK", "US", "EU28", "EU27_2007", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_warnings_name_the_areas_left_out() -> None:
    # UK is the only geo code outside the license in Eurostat's content constraints on 2026-12-30.
    for table in _tables().values():
        [warning] = [text for text in table["warnings"] if text.startswith("License:")]
        assert set(re.findall(r"\(([A-Z]{2}\d*)\)", warning)) == {"UK"}


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, key = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {NAMESPACE}.{table_id}\n" in odd_sql
        match = re.search(re.escape(f"{API}/{code}/") + r"([^?]+)\?startPeriod=([\d-]+)&endPeriod=([\d-]+)&", direct_sql)
        assert match
        sent, first, last = match.groups()
        quote = "'" if table_id.endswith("_monthly") else ""
        assert f"time_period BETWEEN {quote}{first}{quote} AND {quote}{last}{quote}" in odd_sql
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
