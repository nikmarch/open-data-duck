from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "sso_mk.trade"
NAMESPACE = "odd.sso_mk.latest"
TABLE_URL = (
    "https://makstat.stat.gov.mk/PXWeb/api/v1/en/MakStat/NadvoresnaTrgovija/MesecniPod/125_zemji_meseci_ml.px"
)
FLOW, PARTNER, MONTH, MEASURE = "Вид на трговија", "земја", "месец", "Варијабла"
MAX_CELLS = 100_000
# table id -> (PxWeb measure code, value column)
TABLES = {
    "trade_by_country_monthly_eur": ("4", "value_eur"),
    "trade_by_country_monthly_usd": ("3", "value_usd"),
    "trade_by_country_monthly_mkd": ("2", "value_mkd"),
    "trade_by_country_monthly_kg": ("1", "quantity_kg"),
}
# Words the native source SQL policy rejects; the flow labels are two of them.
BLOCKED_TOKENS = {"export", "import", "attach", "load", "install", "create", "set", "copy", "call"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _selections(sql: str) -> dict[str, dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return {item["code"]: item["selection"] for item in json.loads(match.group(1))["query"]}


def test_sso_mk_trade_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert source["geography"] == [{"level": "country", "code": "MK"}]
    assert source["license_url"] == "https://www.stat.mk/en/about-us/policies-and-strategies/open-data"
    assert "Source: State Statistical Office" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": TABLE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_sso_mk_trade_facades_read_one_measure_under_the_cell_cap() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    for name, _, sql in rows:
        measure, value_column = TABLES[name]
        # Labels (GET) and data (POST) come from the same table.
        assert sql.count(f"'{TABLE_URL}'") == 2
        selections = _selections(sql)
        assert list(selections) == [FLOW, PARTNER, MONTH, MEASURE]
        assert selections[FLOW] == selections[PARTNER] == {"filter": "all", "values": ["*"]}
        assert selections[MEASURE] == {"filter": "item", "values": [measure]}
        # An unbounded month selection would outgrow the cap and answer HTTP 403.
        assert selections[MONTH]["filter"] == "top"
        assert 2 * 260 * int(selections[MONTH]["values"][0]) <= MAX_CELLS
        assert f"AS d(flow_code, partner_code, month, measure_code, {value_column})" in sql
        assert sql.count("LEFT JOIN") == 2


def test_sso_mk_trade_validation_pairs_select_the_same_slice() -> None:
    for table_id, table in _tables().items():
        measure, value_column = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        projection = f"SELECT flow_code, partner_code, month, {value_column}\n"

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert projection in direct_sql and projection in odd_sql
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "odd." not in direct_sql
        selections = _selections(direct_sql)
        assert selections[MEASURE]["values"] == [measure]
        for code in selections[PARTNER]["values"] + selections[MONTH]["values"]:
            assert f"'{code}'" in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_sso_mk_trade_warns_about_totals_units_and_gaps() -> None:
    for table_id, table in _tables().items():
        _, value_column = TABLES[table_id]
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        assert list(table["columns_hint"]) == ["flow_code", "flow", "partner_code", "partner", "month", value_column]
        for trap in ("partner_code '00' (Total)", "never union and sum", "NULL is the source's '-'", "newest 180 months"):
            assert trap in warnings
    assert "only from 2020M01" in "\n".join(_tables()["trade_by_country_monthly_mkd"]["warnings"])
