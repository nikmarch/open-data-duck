from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_permits.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
DIMS = ["indic_bt", "cpa2_1", "s_adj", "unit", "geo"]
# Dataset code, SDMX frequency, filter type and column type of time_period.
TABLES = {
    "building_permits_annual": ("sts_cobp_a", "A", "integer", "BIGINT"),
    "building_permits_quarterly": ("sts_cobp_q", "Q", "period", "VARCHAR"),
    "building_permits_monthly": ("sts_cobp_m", "M", "period", "VARCHAR"),
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
EU = set("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
EFTA = {"CH", "IS", "LI", "NO"}
CANDIDATES = {"AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA"}
AGGREGATES = {"EU27_2020", "EA19", "EA20", "EA21"}
LICENSED = EU | EFTA | CANDIDATES | AGGREGATES
# Other geo codes in each dataset on 2026-12-30.
LEFT_OUT = {
    "building_permits_annual": {"UK", "XK"},
    "building_permits_quarterly": {"UK"},
    "building_permits_monthly": set(),
}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.sts.building-permits")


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
    key = ".".join(f"{{{dim}}}" for dim in DIMS)
    for table_id, (code, freq, filter_type, column_type) in TABLES.items():
        _, url, api = _reader_call(readers[table_id])
        assert url == f"{API}/{code}/{freq}.{key}?startPeriod={{time_period:min}}&endPeriod={{time_period:max}}&format=SDMX-CSV"
        assert api["dialect"] == "sdmx"
        assert list(api["filters"]) == [*DIMS, "time_period"]
        assert api["filters"]["time_period"] == {"type": filter_type}
        # api.columns map onto the CSV by position.
        columns = dict(api["columns"])
        assert list(columns) == ["dataflow", "last_updated", "freq", *DIMS, "time_period", "obs_value", "obs_flag", "conf_status"]
        assert list(columns) == list(_tables()[table_id]["columns_hint"])
        assert columns["time_period"] == column_type
        assert columns["obs_value"] == "DOUBLE"


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_areas_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    # The extra codes catch partial matches, codes Eurostat may add and aggregates that include the UK.
    codes = LICENSED | {"UK", "XK", "US", "EU28", "EU27_2007", "EA", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_warnings_name_the_areas_left_out() -> None:
    for table_id, table in _tables().items():
        [warning] = [text for text in table["warnings"] if text.startswith("License:")]
        assert "commercial" in warning
        assert set(re.findall(r"\(([A-Z]{2})\)", warning)) == LEFT_OUT[table_id]


def test_only_the_annual_table_offers_counts() -> None:
    for table_id, table in _tables().items():
        has_counts = table_id == "building_permits_annual"
        unit = table["columns_hint"]["unit"]
        assert ("THS" in unit, "MIO_M2" in unit) == (has_counts, has_counts)
        assert any("use building_permits_annual" in text for text in table["warnings"]) != has_counts
        assert any(text.startswith("Always filter unit, indic_bt") for text in table["warnings"])
        assert any("not built" in text for text in table["warnings"])


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        code, freq, _, column_type = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {table['ref']}\n" in odd_sql
        match = re.search(re.escape(f"{API}/{code}/{freq}.") + r"([^?]+)\?startPeriod=([^&]+)&endPeriod=([^&]+)&", direct_sql)
        assert match
        key, first, last = match.groups()
        period = first if column_type == "BIGINT" else f"'{first}'"
        assert first == last and f"time_period = {period}\n" in odd_sql
        for dim, codes in zip(DIMS, key.split("."), strict=True):
            quoted = ", ".join(f"'{value}'" for value in codes.split("+"))
            predicate = f"IN ({quoted})" if "+" in codes else f"= {quoted}"
            assert f"{dim} {predicate}\n" in odd_sql


def test_discover_sql_has_no_blocked_tokens() -> None:
    tokens = set(re.findall(r"[a-z0-9]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
