from __future__ import annotations

import re
from pathlib import Path

import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.gov.deficit-debt-expenditure"
NAMESPACE = "odd.eurostat_gov.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
WINDOW = "startPeriod={time_period:min}&endPeriod={time_period:max}&format=SDMX-CSV"
# Dimensions in SDMX key order. SDMX-CSV columns come in the same order and are mapped by position.
TABLES = {
    "deficit_debt_annual": {
        "path": f"{API}/gov_10dd_edpt1/A.{{unit}}.{{sector}}.{{na_item}}.{{geo}}?{WINDOW}",
        "dimensions": ["unit", "sector", "na_item", "geo"],
        "required": {"unit"},
        "period": ("integer", "BIGINT"),
        "direct": f"{API}/gov_10dd_edpt1/A.PC_GDP.S13.B9+GD.DE+FR+IT+EL?startPeriod=2025&endPeriod=2025&format=SDMX-CSV",
    },
    "debt_quarterly": {
        "path": f"{API}/gov_10q_ggdebt/Q.{{na_item}}.{{sector}}.{{unit}}.{{geo}}?{WINDOW}",
        "dimensions": ["na_item", "sector", "unit", "geo"],
        "required": {"na_item", "unit"},
        "period": ("period", "VARCHAR"),
        "direct": f"{API}/gov_10q_ggdebt/Q.GD.S13.PC_GDP.DE+IT+EA21?startPeriod=2026-Q1&endPeriod=2026-Q2&format=SDMX-CSV",
    },
    "expenditure_by_function": {
        "path": f"{API}/gov_10a_exp/A.{{unit}}.{{sector}}.{{cofog99}}.{{na_item}}.{{geo}}?{WINDOW}",
        "dimensions": ["unit", "sector", "cofog99", "na_item", "geo"],
        "required": {"unit", "sector", "na_item"},
        "period": ("integer", "BIGINT"),
        "direct": f"{API}/gov_10a_exp/A.PC_GDP.S13.GF07+GF09+GF10.TE.DE+FR+SE?startPeriod=2024&endPeriod=2024&format=SDMX-CSV",
    },
}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    return next(source for source in load_registry(REGISTRY_PATH)["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _columns(table_id: str) -> dict[str, str]:
    expected = TABLES[table_id]
    return {
        **{name: "VARCHAR" for name in ["dataflow", "last_updated", "freq", *expected["dimensions"]]},
        "time_period": expected["period"][1],
        "obs_value": "DOUBLE",
        "obs_flag": "VARCHAR",
        "conf_status": "VARCHAR",
    }


def test_gov_source_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["finance-fiscal"]
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    for code in ("gov_10dd_edpt1", "gov_10q_ggdebt", "gov_10a_exp"):
        assert code in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{table_id}" for table_id in TABLES]


@pytest.mark.parametrize("table_id", TABLES)
def test_gov_api_contract_follows_the_key_order(table_id: str) -> None:
    expected = TABLES[table_id]
    table = _table(table_id)
    api = table["api"]

    assert api["dialect"] == "sdmx"
    assert api["path"] == expected["path"]
    assert list(api["columns"].items()) == list(_columns(table_id).items())
    assert list(table["columns_hint"]) == list(api["columns"])
    assert api["filters"] == {
        **{
            name: {"type": "text", "required": True} if name in expected["required"] else {"type": "text", "default": ""}
            for name in expected["dimensions"]
        },
        "time_period": {"type": expected["period"][0]},
    }


@pytest.mark.parametrize("table_id", TABLES)
def test_gov_validation_pair_selects_the_same_rows(table_id: str) -> None:
    [validation] = _table(table_id)["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert validation["compare"] == "exact"
    assert f"read_csv('{TABLES[table_id]['direct']}'" in direct_sql
    literal = ", ".join(f"'{name}': '{dtype}'" for name, dtype in _columns(table_id).items())
    assert f"columns = {{{literal}}}" in direct_sql
    assert f"FROM {NAMESPACE}.{table_id}" in odd_sql
    # Each code in the direct key must also be in the facade's WHERE clause.
    key = TABLES[table_id]["direct"].split("?")[0].rsplit("/", 1)[1]
    for slot in key.split(".")[1:]:
        for code in slot.split("+"):
            assert f"'{code}'" in odd_sql
    for pattern in (r"SELECT .*", r"ORDER BY .*"):
        assert re.search(pattern, direct_sql).group() == re.search(pattern, odd_sql).group()


def test_gov_warnings_cover_the_main_traps() -> None:
    warnings = {table_id: "\n".join(_table(table_id)["warnings"]) for table_id in TABLES}

    assert "a deficit is negative" in warnings["deficit_debt_annual"]
    assert "never sum quarters" in warnings["debt_quarterly"]
    assert "The latest year is mostly empty" in warnings["expenditure_by_function"]
    for table_id, text in warnings.items():
        assert ".".join(["freq", *TABLES[table_id]["dimensions"]]) in text
        assert "INVALID_QUERY_DIMENSION_VALUE" in text


def test_gov_discovery_sql_uses_the_api_reader_and_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count("'open_data_api_query' AS reader") == len(TABLES)
    for table_id, expected in TABLES.items():
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['path']}' AS path" in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower())) & BLOCKED_TOKENS
