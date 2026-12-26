from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "csb_lv.trade"
NAMESPACE = "odd.csb_lv_trade.latest"
BASE_URL = "https://data.stat.gov.lv/api/v1/en/OSP_PUB/START/TIR/AT/ATD/"
MAX_CELLS = 100_000  # portal ?config: maxCells
ALL = {"filter": "all", "values": ["*"]}

# table id -> (PxWeb table, number of POSTs, facade columns)
TABLES = {
    "trade_by_country_monthly": ("ATD020m", 4, ["flow", "country", "month", "value_eur", "weight_kg"]),
    "trade_by_cn2_monthly": ("ATD020m", 2, ["flow", "cn2", "month", "value_eur", "weight_kg"]),
    "trade_by_country_cn2_monthly": ("ATD020m", 4, ["flow", "cn2", "country", "month", "value_eur", "weight_kg"]),
    "trade_balance_monthly": ("ATD100m", 1, ["flow", "country_group", "month", "value_million_eur"]),
}
CHAPTERS = ["TOTAL", *[f"{chapter:02d}" for chapter in range(100)]]
COUNTRIES = 248  # partner codes including TOTAL on 2026-12-26


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery() -> dict[str, tuple[str, str]]:
    sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def _posts(sql: str) -> list[tuple[str, dict[str, dict]]]:
    """(URL, selection by dimension) of every PxWeb POST in a statement."""
    calls = re.findall(r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'([^']+)'\s*\)", sql)
    return [(url, {item["code"]: item["selection"] for item in json.loads(body)["query"]}) for url, body in calls]


def _matches(selection: dict, codes: list[str]) -> list[str]:
    if selection["filter"] == "item":
        return [code for code in codes if code in selection["values"]]
    assert selection["filter"] == "all"
    prefixes = tuple(value.removesuffix("*") for value in selection["values"])
    return [code for code in codes if code.startswith(prefixes)]


def _months(first_year: int, last_year: int) -> list[str]:
    return [f"{year}M{month:02d}" for year in range(first_year, last_year + 1) for month in range(1, 13)]


def test_csb_lv_trade_is_a_cc_by_pxweb_v1_post_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert source["license_url"] == "https://stat.gov.lv/en/about-osp"
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_csb_lv_trade_discovery_matches_the_documented_columns() -> None:
    discovery = _discovery()
    assert set(discovery) == set(TABLES)
    for table_id, (px_table, post_count, columns) in TABLES.items():
        reader, path = discovery[table_id]
        assert reader == "sql"
        assert ";" not in path
        posts = _posts(path)
        assert len(posts) == post_count
        assert {url for url, _ in posts} == {BASE_URL + px_table}
        # A single-measure ATD020m POST would rename the value column.
        assert all(selection["ContentsCode"] == ALL for _, selection in posts)
        for select in path.split(" UNION ALL "):
            assert re.findall(r'" AS (\w+)', select) == columns
        assert list(_tables()[table_id]["columns_hint"]) == columns


def test_csb_lv_trade_history_posts_cover_every_month_once_under_the_cell_cap() -> None:
    discovery = _discovery()
    for table_id, last_year in (("trade_by_country_monthly", 2032), ("trade_by_cn2_monthly", 2039)):
        months = _months(2005, last_year)
        covered: list[str] = []
        for _, selection in _posts(discovery[table_id][1]):
            block = _matches(selection["TIME"], months)
            covered += block
            assert selection["FLOW"] == ALL
            if table_id == "trade_by_country_monthly":
                assert selection["CN2Z"] == {"filter": "item", "values": ["TOTAL"]}
                assert selection["COUNTRY"] == ALL
                members = COUNTRIES
            else:
                assert selection["CN2Z"] == ALL
                assert selection["COUNTRY"] == {"filter": "item", "values": ["TOTAL"]}
                members = len(CHAPTERS)
            assert 2 * members * 2 * len(block) <= MAX_CELLS
        assert covered == months


def test_csb_lv_trade_detail_posts_cover_every_flow_and_chapter_once_under_the_cell_cap() -> None:
    covered: list[tuple[str, str]] = []
    for _, selection in _posts(_discovery()["trade_by_country_cn2_monthly"][1]):
        assert selection["TIME"] == {"filter": "top", "values": ["3"]}
        assert selection["COUNTRY"] == ALL
        (flow,) = selection["FLOW"]["values"]
        chapters = _matches(selection["CN2Z"], CHAPTERS)
        covered += [(flow, chapter) for chapter in chapters]
        assert len(chapters) * COUNTRIES * 2 * 3 <= MAX_CELLS
    assert covered == [(flow, chapter) for flow in ("EXP", "IMP") for chapter in CHAPTERS]


def test_csb_lv_trade_validation_pairs_compare_the_same_slice() -> None:
    for table_id, (px_table, _, columns) in TABLES.items():
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        ((url, selection),) = _posts(direct_sql)
        assert url == BASE_URL + px_table
        assert re.findall(r'" AS (\w+)', direct_sql) == columns
        assert "odd." not in direct_sql
        assert f"SELECT {', '.join(columns)}\nFROM {ref}\n" in odd_sql

        rows = len(selection["FLOW"]["values"]) if selection["FLOW"] != ALL else (3 if px_table == "ATD100m" else 2)
        for code, column in (("CN2Z", "cn2"), ("COUNTRY", "country"), ("COUNTRY_GROUP", "country_group")):
            if code in selection and column in columns:
                values = selection[code]["values"]
                assert f"{column} IN ({', '.join(map(repr, values))})" in odd_sql
                rows *= len(values)
        assert validation["limit"] == rows
        assert validation["order_by"] == columns[: columns.index("month") + 1]
        tail = f"ORDER BY {', '.join(validation['order_by'])}\nLIMIT {rows};"
        assert tail in direct_sql and tail in odd_sql
        if table_id == "trade_by_country_cn2_monthly":
            # A fixed month would fall out of the three-month window.
            assert selection["TIME"] == {"filter": "top", "values": ["1"]}
            assert "QUALIFY month = max(month) OVER ()" in odd_sql
        else:
            assert selection["TIME"] == {"filter": "item", "values": ["2025M12"]}
            assert "month = '2025M12'" in odd_sql


def test_csb_lv_trade_warnings_cover_the_pitfalls() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "'TOTAL'" in text
        assert "100,000 cells" in text
        assert "Smoke sample on 2026-12-26" in text
    assert "three newest months" in warnings["trade_by_country_cn2_monthly"]
    assert "weight_kg is NULL" in warnings["trade_by_country_cn2_monthly"]
    assert "million euro" in warnings["trade_balance_monthly"]
    assert "never sum groups" in warnings["trade_balance_monthly"]
