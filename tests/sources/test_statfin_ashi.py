from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statfin.ashi"
NAMESPACE = "odd.statfin.latest"
BASE_URL = "https://pxdata.stat.fi/PxWeb/api/v1/en/StatFin/ashi/"
# table id -> (PxWeb table, dimension codes in POST order, {PxWeb code: facade column})
TABLES = {
    "price_per_sqm_by_municipality_yearly": (
        "13mx.px",
        ["timeperiod_y", "kunta_1_20150101", "talotyyppi_5_20111209", "contentscode"],
        {
            "timeperiod_y": "year",
            "kunta_1_20150101": "municipality_code",
            "talotyyppi_5_20111209": "building_type",
            "keskihinta_aritm_nw": "price_eur_m2",
            "lkm_julk19": "sales_until_2019",
            "lkm_julk20": "sales_from_2020",
        },
    ),
    "price_index_monthly": (
        "15iq.px",
        ["timeperiod_m", "alue_43_20260625", "talotyyppi_5_20111209", "contentscode"],
        {
            "timeperiod_m": "month",
            "alue_43_20260625": "region_code",
            "talotyyppi_5_20111209": "building_type",
            "ashivm_indeksi_2025": "price_index",
            "ashivm_indeksi_kkmuutos_2025": "price_index_mom_pct",
            "ashivm_indeksi_vmuutos_2025": "price_index_yoy_pct",
            "ashivm_realindeksi_2025": "real_price_index",
            "ashivm_realindeksi_kkmuutos_2025": "real_price_index_mom_pct",
            "ashivm_realindeksi_vmuutos_2025": "real_price_index_yoy_pct",
            "ashivm_keskineliohinta": "price_eur_m2",
            "ashivm_kauppamaara_kvkl": "transactions_agents",
            "ashivm_kauppamaara_vvero": "transactions_tax_data",
            "ashivm_myyntiaika": "time_to_sale_days",
        },
    ),
    "price_per_sqm_by_postal_code_yearly": (
        "13mu.px",
        ["timeperiod_y", "postinumeroalue_4_20220101", "talotyyppi_6_20131021", "contentscode"],
        {
            "timeperiod_y": "year",
            "postinumeroalue_4_20220101": "postal_code",
            "talotyyppi_6_20131021": "dwelling_type",
            "keskihinta_aritm_nw": "price_eur_m2",
            "lkm_julk20": "sales_from_2020",
        },
    ),
}
# Derived facade columns that have no PxWeb code behind them.
DERIVED_COLUMNS = {"price_per_sqm_by_municipality_yearly": {"sales"}}
# PxWeb dimension sizes on 2026-12-22 (StatFin ?config: maxCells 120,000, 30 calls / 60 s).
DIMENSION_SIZES = {
    "13mx.px": {"timeperiod_y": 20, "kunta_1_20150101": 301, "talotyyppi_5_20111209": 3, "contentscode": 3},
    "15iq.px": {"timeperiod_m": 22, "alue_43_20260625": 16, "talotyyppi_5_20111209": 3, "contentscode": 10},
    "13mu.px": {"timeperiod_y": 17, "postinumeroalue_4_20220101": 1724, "talotyyppi_6_20131021": 4, "contentscode": 2},
}
MAX_CELLS = 120_000
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _cells(px_table: str, query: list[dict]) -> int:
    """Cells one POST asks for; dimensions omitted from the query are eliminated (1)."""
    cells = 1
    for item in query:
        selection = item["selection"]
        if selection["filter"] == "all":
            cells *= DIMENSION_SIZES[px_table][item["code"]]
        elif selection["filter"] == "top":
            cells *= int(selection["values"][0])
        else:
            cells *= len(selection["values"])
    return cells


def _selection(query: list[dict], code: str) -> dict:
    return next(item for item in query if item["code"] == code)["selection"]


def _post_body(sql: str) -> dict:
    """The POST body passed as the wrapper's second argument (single quotes may be doubled inside source SQL)."""
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql.replace("''", "'"), re.S)
    assert match is not None, sql
    return json.loads(match.group(1))


def test_statfin_ashi_is_a_cc_by_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Finland")
    assert source["license_url"] == "https://stat.fi/org/lainsaadanto/copyright_en.html"
    assert source["attribution"].startswith("Source: Statistics Finland")
    assert "CC BY 4.0" in source["attribution"]
    assert "13mx" in source["attribution"] and "13mu" in source["attribution"] and "15iq" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-pxweb-v1-post-query"
    assert source["release"]["latest"]["url"] == BASE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_statfin_ashi_discovery_rows_are_renaming_sql_over_bounded_pxweb_v1_posts() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (px_table, dimensions, columns) in TABLES.items():
        name, reader, path = rows[table_id]
        assert name == table_id
        # The wrapper returns Finnish PxWeb codes; the `sql` reader renames them.
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path.startswith("SELECT ")
        assert f"FROM open_data_pxweb_v1_post('{BASE_URL}{px_table}', '" in path
        for code, column in columns.items():
            assert f"{code} AS {column}" in path
        for column in DERIVED_COLUMNS.get(table_id, ()):
            assert f" AS {column}" in path

        body = _post_body(path)
        assert list(body) == ["query"]
        query = body["query"]
        assert [item["code"] for item in query] == dimensions
        measures = [code for code in columns if code not in dimensions]
        # Eliminated dimensions must be listed explicitly or PxWeb returns totals only.
        for code in dimensions[:-1]:
            if code == "timeperiod_y" and px_table == "13mu.px":
                assert _selection(query, code) == {"filter": "top", "values": ["6"]}
            else:
                assert _selection(query, code) == {"filter": "all", "values": ["*"]}
        assert _selection(query, "contentscode") == {"filter": "item", "values": measures}

        cells = _cells(px_table, query)
        assert cells // len(measures) > 0
        assert _tables()[table_id]["rows_estimate"] > 0
        assert cells < MAX_CELLS


def test_statfin_ashi_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, (px_table, dimensions, columns) in TABLES.items():
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert table["rows_basis"] == ("sample" if px_table == "13mu.px" else "full")
        assert set(table["columns_hint"]) == set(columns.values()) | DERIVED_COLUMNS.get(table_id, set())

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 20
        assert validation["source_release"]

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "LOAD httpfs;" in direct_sql
        assert "LOAD open_data_duck;" in direct_sql
        assert f"open_data_pxweb_v1_post(\n  '{BASE_URL}{px_table}',\n" in direct_sql
        assert "odd." not in direct_sql

        # The direct control is a bounded item-list POST on the same PxWeb table,
        # aliased to the facade's column names.
        query = _post_body(direct_sql)["query"]
        assert [item["code"] for item in query] == dimensions
        assert _cells(px_table, query) <= 20 * len(_selection(query, "contentscode")["values"])
        for code in _selection(query, "contentscode")["values"]:
            assert f"{code} AS {columns[code]}" in direct_sql
        facade_sql = rows[table_id][2]
        for code in dimensions[:-1]:
            assert f"{code} AS {columns[code]}" in direct_sql
            assert f"{code} AS {columns[code]}" in facade_sql
        # 2025 / 2025M12 are final, so the pairs do not drift with revisions.
        time_code = dimensions[0]
        pinned = _selection(query, time_code)["values"]
        assert pinned == (["2025M12"] if px_table == "15iq.px" else ["2025"])
        assert f"{columns[time_code]} = '{pinned[0]}'" in odd_sql

        def selected_columns(sql: str) -> list[str]:
            start = sql.index("\nSELECT ") + len("\nSELECT ")
            projection = sql[start : sql.index("\nFROM ", start)]
            return [part.strip().split(" AS ")[-1] for part in projection.split(",")]

        def tail(sql: str) -> str:
            return sql[sql.index("\nORDER BY ") :]

        # Same selected columns and same ORDER BY / LIMIT on both sides of the pair.
        assert selected_columns(direct_sql) == selected_columns(odd_sql)
        assert set(selected_columns(odd_sql)) <= set(table["columns_hint"])
        assert tail(direct_sql) == tail(odd_sql)
        assert [part.split(" ")[0] for part in selected_columns(odd_sql)[:3]] == validation["order_by"]


def test_statfin_ashi_warnings_cover_pxweb_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "NULL" in warnings
        assert "elimination" in warnings
        assert "120,000" in warnings and "30 calls per 60 s" in warnings
        assert "open_data_pxweb_v1_post" in warnings and "#1045" in warnings
        assert "Smoke sample on 2026-12-22" in warnings
        assert "renames the PxWeb codes" in warnings
        if table_id == "price_per_sqm_by_municipality_yearly":
            assert "should not be used to calculate price change" in warnings
            assert "18,060" in warnings and "6,536" in warnings
            assert "sales_until_2019" in warnings and "sales_from_2020" in warnings
            assert "2015 municipal division" in warnings
            assert "statfin_ashi_pxt_13mx.px" in warnings
        elif table_id == "price_index_monthly":
            assert "preliminary" in warnings
            assert "2025M01-2025M12" in warnings
            assert "transactions_agents" in warnings and "transactions_tax_data" in warnings
            assert "never sum across region_code" in warnings
            assert "1,056" in warnings
        else:
            assert "top(6)" in warnings
            assert "72 percent" in warnings
            assert "234,464 cells" in warnings and "403" in warnings
            assert "41,376" in warnings
