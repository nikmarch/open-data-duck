from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "ask_xk.prices-gdp"
NAMESPACE = "odd.ask_xk.latest"
BASE_URL = "https://askdata.rks-gov.net/api/v1/en/ASKdata/"
# table id -> (PxWeb table, dimensions)
TABLES = {
    "hicp_monthly": (
        "Prices/Consumer%20Price%20Index/Monthly%20indicators/cpi01.px",
        ["Viti/muaji", "variabla"],
    ),
    "gdp_expenditure_current_quarterly": (
        "National%20and%20government%20accounts/National%20accounts/Quarterly%20national%20accounts/BPV_CurrentT05_AL.px",
        ["Kategoria e shpenzimeve", "Tremujori"],
    ),
}
# Words the native source SQL check rejects, also inside string literals.
BLOCKED_TOKENS = {"export", "import", "attach", "load", "install", "create", "set", "copy", "call", "update"}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered() -> dict[str, tuple[str, str]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {name: (reader, sql) for name, reader, sql in rows}


def _selections(sql: str) -> dict[str, dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return {item["code"]: item["selection"] for item in json.loads(match.group(1))["query"]}


def _run_offline(table_id: str, variables: dict[str, dict[str, str]]) -> list[dict]:
    """Run a facade query against fake metadata and a fake cube holding every code combination."""
    metadata = [
        {"code": code, "values": list(labels), "valueTexts": list(labels.values())}
        for code, labels in variables.items()
    ]
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE fake_meta AS SELECT from_json(?::JSON, "
        """'[{"code":"VARCHAR","values":["VARCHAR"],"valueTexts":["VARCHAR"]}]') AS variables""",
        [json.dumps(metadata)],
    )
    dimensions = " CROSS JOIN ".join(f'(SELECT unnest({list(labels)}) AS "{code}")' for code, labels in variables.items())
    connection.execute(f"CREATE TABLE fake_cube AS SELECT *, 1.5::DOUBLE AS measure FROM {dimensions}")
    sql, reads = re.subn(r"read_json\(.*?\}\)", "fake_meta", _discovered()[table_id][1], flags=re.S)
    assert reads == 1
    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\n\s*\)", "fake_cube", sql, flags=re.S)
    assert posts == 1
    cursor = connection.execute(sql)
    names = [column[0] for column in cursor.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def test_ask_xk_prices_gdp_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["economy-labor"]
    assert source["geography"] == [{"level": "country", "code": "XK"}]
    assert source["license_url"].startswith("https://askapi.rks-gov.net/")
    assert "Source: Kosovo Agency of Statistics (ASKdata)" in source["attribution"]
    assert "Reuse is authorised provided the source is acknowledged" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    # The API answers HEAD with 400; without this the metadata GET is never sent.
    assert source["discovery"]["force_download"] is True
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_ask_xk_prices_gdp_facades_read_labels_and_data_from_one_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    discovered = _discovered()
    assert list(discovered) == list(TABLES)
    for table_id, (reader, sql) in discovered.items():
        px_table, dimensions = TABLES[table_id]
        assert reader == "sql"
        assert re.findall(r"https://[^']+", sql) == [BASE_URL + px_table] * 2
        assert _selections(sql) == {code: {"filter": "all", "values": ["*"]} for code in dimensions}


def test_ask_xk_hicp_months_have_two_digits() -> None:
    rows = _run_offline(
        "hicp_monthly",
        {
            "Viti/muaji": {month: month for month in ("2007M10", "2007M1", "2007M09", "2026M11")},
            "variabla": {"0": "Index (2015 = 100)", "2": "Annual percentage change"},
        },
    )
    assert {row["month"] for row in rows} == {"2007M10", "2007M01", "2007M09", "2026M11"}
    assert {(row["variable_code"], row["variable"]) for row in rows} == {
        ("0", "Index (2015 = 100)"),
        ("2", "Annual percentage change"),
    }


def test_ask_xk_gdp_quarter_comes_from_the_label() -> None:
    rows = _run_offline(
        "gdp_expenditure_current_quarterly",
        {
            "Kategoria e shpenzimeve": {"B1GQ": "GDP at current prices"},
            "Tremujori": {"0": "2026Q3", "1": "2026Q2"},
        },
    )
    assert {(row["quarter_index"], row["quarter"]) for row in rows} == {("0", "2026Q3"), ("1", "2026Q2")}
    assert {(row["expenditure_code"], row["expenditure"]) for row in rows} == {("B1GQ", "GDP at current prices")}


@pytest.mark.parametrize("table_id", list(TABLES))
def test_ask_xk_prices_gdp_validation_pair_selects_the_same_slice(table_id: str) -> None:
    table = _tables()[table_id]
    px_table, dimensions = TABLES[table_id]
    [validation] = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert f"'{BASE_URL}{px_table}'" in direct_sql
    assert "odd." not in direct_sql
    assert f"FROM {table['ref']}\n" in odd_sql
    selections = _selections(direct_sql)
    assert list(selections) == dimensions
    for selection in selections.values():
        assert "(" + ", ".join(f"'{code}'" for code in selection["values"]) + ")" in odd_sql
    assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ask_xk_prices_gdp_warns_about_licence_and_traps() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "no separate licence page" in text
    for trap in ("changes base inside the series", "NULL from 2026M07", "'2007M1'"):
        assert trap in warnings["hicp_monthly"]
    for trap in ("thousand euro, not euro", "never sum all categories", "nominal"):
        assert trap in warnings["gdp_expenditure_current_quarterly"]
