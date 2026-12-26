from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "ask_xk.trade"
NAMESPACE = "odd.ask_xk.latest"
BASE_URL = "https://askdata.rks-gov.net/api/v1/en/ASKdata/External%20trade/"
MAX_CELLS = 100_000
# table id -> (PxWeb table, partner variable, period variable)
TABLES = {
    "trade_by_partner_annual": ("Yearly%20indicators/tab02.px", "PartnerC", "Year"),
    "exports_by_partner_monthly": ("Monthly%20indicators/06_exp_country.px", "Shteti", "Viti/muaji"),
    "imports_by_partner_monthly": ("Monthly%20indicators/07_imp_country.px", "Shteti", "Viti/muaji"),
}
# Words the native source SQL check rejects, also inside string literals.
BLOCKED_TOKENS = {"export", "import", "attach", "load", "install", "create", "set", "copy", "call"}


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


def _run_offline(sql: str, variables: dict[str, list[str]]) -> list[dict]:
    """Run a facade query against fake metadata and a fake cube holding every code combination."""
    metadata = [
        {"code": code, "values": [str(i) for i in range(len(labels))], "valueTexts": labels}
        for code, labels in variables.items()
    ]
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE fake_meta AS SELECT from_json(?::JSON, "
        """'[{"code":"VARCHAR","values":["VARCHAR"],"valueTexts":["VARCHAR"]}]') AS variables""",
        [json.dumps(metadata)],
    )
    dimensions = " CROSS JOIN ".join(
        f'(SELECT unnest(range({len(labels)}))::VARCHAR AS "{code}")' for code, labels in variables.items()
    )
    connection.execute(f"CREATE TABLE fake_cube AS SELECT *, 1.5::DOUBLE AS measure FROM {dimensions}")
    sql, reads = re.subn(r"read_json\(.*?\}\)", "fake_meta", sql, flags=re.S)
    assert reads == 1
    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\n\s*\)", "fake_cube", sql, flags=re.S)
    assert posts == 1
    cursor = connection.execute(sql)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def test_ask_xk_trade_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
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


def test_ask_xk_trade_facades_read_labels_and_data_from_one_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    discovered = _discovered()
    assert list(discovered) == list(TABLES)
    for table_id, (reader, sql) in discovered.items():
        px_table, partner, period = TABLES[table_id]
        assert reader == "sql"
        assert re.findall(r"https://[^']+", sql) == [BASE_URL + px_table] * 2
        selections = _selections(sql)
        assert list(selections) == [partner, period]
        assert selections[partner] == {"filter": "all", "values": ["*"]}
        if period == "Viti/muaji":
            assert selections[period]["filter"] == "top"
            assert 259 * int(selections[period]["values"][0]) <= MAX_CELLS


def test_ask_xk_trade_partner_labels_are_split_into_code_and_name() -> None:
    labels = {
        "DE:GERMANY": ("DE", "GERMANY"),
        "ME: Montenegro": ("ME", "Montenegro"),
        "ME:ME : Montenegro": ("ME", "Montenegro"),
        "XC:XC: CEUTA": ("XC", "CEUTA"),
        "XS:SERBIA 06/2005": ("XS", "SERBIA 06/2005"),
        "ZZ:": ("ZZ", None),
    }
    for table_id in ("exports_by_partner_monthly", "imports_by_partner_monthly"):
        rows = _run_offline(_discovered()[table_id][1], {"Shteti": list(labels), "Viti/muaji": ["2026M11"]})
        assert list(rows[0]) == list(_tables()[table_id]["columns_hint"])
        assert {row["partner_index"]: (row["partner_code"], row["partner"]) for row in rows} == {
            str(i): expected for i, expected in enumerate(labels.values())
        }


def test_ask_xk_trade_annual_flow_zero_is_import() -> None:
    rows = _run_offline(
        _discovered()["trade_by_partner_annual"][1],
        {"PartnerC": ["AL:ALBANIA", "DE:GERMANY"], "Year": ["2025"], "Export/Import": ["Import", "Export"]},
    )
    assert list(rows[0]) == list(_tables()["trade_by_partner_annual"]["columns_hint"])
    assert len(rows) == 4
    assert {(row["flow_code"], row["flow"]) for row in rows} == {("0", "import"), ("1", "export")}


@pytest.mark.parametrize("table_id", list(TABLES))
def test_ask_xk_trade_validation_pair_selects_the_same_slice(table_id: str) -> None:
    table = _tables()[table_id]
    px_table, partner, period = TABLES[table_id]
    [validation] = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert f"'{BASE_URL}{px_table}'" in direct_sql
    assert "odd." not in direct_sql
    assert f"FROM {table['ref']}\n" in odd_sql
    selections = _selections(direct_sql)
    for code in selections[partner]["values"] + selections[period]["values"]:
        assert f"'{code}'" in odd_sql
    assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ask_xk_trade_warns_about_licence_units_and_known_gaps() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        for trap in ("no separate licence page", "thousand euro, not euro", "Serbia is partner_code 'XS'", "no Total row"):
            assert trap in warnings
    assert "'0' is import" in "\n".join(_tables()["trade_by_partner_annual"]["warnings"])
    assert "Do not use 2023M12" in "\n".join(_tables()["imports_by_partner_monthly"]["warnings"])
