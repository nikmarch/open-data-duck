from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.aact.economic-accounts-agriculture"
TABLE_REF = "odd.eurostat_aact.latest.eaa_current_prices"
DATA_URL = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/aact_eaa01"
# aact_eaa01 key order is freq.am_item.indic_agr.unit.geo
TEMPLATE = (
    f"{DATA_URL}/A.{{am_item}}.{{indic_agr}}.{{unit}}.{{geo}}"
    "?startPeriod={time_period:min}&endPeriod={time_period:max}&format=SDMX-CSV"
)
VALIDATION_URL = (
    f"{DATA_URL}/A.AM180000+AM200000.PRD_BP.MIO_EUR.DE+FR+IT"
    "?startPeriod=2024&endPeriod=2024&format=SDMX-CSV"
)
COLUMNS = {
    "dataflow": "VARCHAR",
    "last_updated": "VARCHAR",
    "freq": "VARCHAR",
    "am_item": "VARCHAR",
    "indic_agr": "VARCHAR",
    "unit": "VARCHAR",
    "geo": "VARCHAR",
    "time_period": "BIGINT",
    "obs_value": "DOUBLE",
    "obs_flag": "VARCHAR",
    "conf_status": "VARCHAR",
}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def test_eaa_source_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["agriculture-food", "economy-labor"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "aact_eaa01" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.eurostat_aact.latest"
    assert _table()["ref"] == TABLE_REF


def test_eaa_api_contract_requires_valuation_and_unit() -> None:
    api = _table()["api"]

    assert api["dialect"] == "sdmx"
    assert api["path"] == TEMPLATE
    assert list(api["columns"].items()) == list(COLUMNS.items())
    assert api["filters"] == {
        "am_item": {"type": "text", "default": ""},
        "indic_agr": {"type": "text", "required": True},
        "unit": {"type": "text", "required": True},
        "geo": {"type": "text", "default": ""},
        "time_period": {"type": "integer"},
    }


def test_eaa_validation_pair_selects_the_same_key() -> None:
    [validation] = _table()["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert f"read_csv('{VALIDATION_URL}'" in direct_sql
    literal = ", ".join(f"'{name}': '{dtype}'" for name, dtype in COLUMNS.items())
    assert f"columns = {{{literal}}}" in direct_sql
    assert f"FROM {TABLE_REF}" in odd_sql
    for predicate in (
        "am_item IN ('AM180000', 'AM200000')",
        "indic_agr = 'PRD_BP'",
        "unit = 'MIO_EUR'",
        "geo IN ('DE', 'FR', 'IT')",
        "time_period = 2024",
    ):
        assert predicate in odd_sql
    select = "SELECT am_item, indic_agr, unit, geo, time_period, obs_value, obs_flag"
    for sql in (direct_sql, odd_sql):
        assert select in sql
        assert "ORDER BY am_item, geo" in sql


def test_eaa_hints_cover_columns_and_main_traps() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])

    assert list(table["columns_hint"]) == list(COLUMNS)
    assert "PRD_BP = PRD_PP + SUB - TAX" in warnings
    assert "AM310000" in warnings
    assert "first estimate" in warnings
    assert "missing, not zero" in warnings
    assert "freq.am_item.indic_agr.unit.geo" in warnings
    assert "INVALID_QUERY_DIMENSION_VALUE" in warnings


def test_eaa_discovery_sql_uses_the_api_reader_and_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'eaa_current_prices' AS name" in discover_sql
    assert "'open_data_api_query' AS reader" in discover_sql
    assert f"'{TEMPLATE}' AS path" in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
