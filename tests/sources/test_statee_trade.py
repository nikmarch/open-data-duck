from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statee.trade"
NAMESPACE = "odd.statee.latest"
BASE_URL = "https://andmed.stat.ee/api/v1/en/statsql/"
# table id -> (PxWeb table, dimension codes in POST order, measure column names)
TABLES = {
    "trade_by_country_monthly": (
        "VKK12",
        ["FLOW", "PART_COUNTRY", "ContentsCode", "TIME"],
        ["TRD_VAL", "TRD_VAL_PREV", "TRD_VAL_SPREV", "COUNTRY_SHARE"],
    ),
    "trade_balance_by_country_monthly": (
        "VKK12",
        ["FLOW", "PART_COUNTRY", "ContentsCode", "TIME"],
        ["BAL_VAL", "BAL_VAL_PREV", "BAL_VAL_SPREV"],
    ),
    "trade_by_cn_chapter_country_monthly": (
        "VKK10",
        ["FLOW", "CN_PRODUCT", "PART_COUNTRY", "ContentsCode", "TIME"],
        ["Commodity value, euros"],
    ),
}
# PxWeb dimension sizes on 2026-12-22 (statsql ?config: maxCells 25,000,000).
DIMENSION_SIZES = {
    "VKK12": {"FLOW": 4, "PART_COUNTRY": 247, "ContentsCode": 10, "TIME": 274},
    "VKK10": {"FLOW": 4, "CN_PRODUCT": 22691, "PART_COUNTRY": 260, "ContentsCode": 3, "TIME": 274},
}
CN_CHAPTERS = [f"CN{n:02d}" for n in range(1, 100) if n != 77]
MAX_CELLS = 25_000_000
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


def test_statee_trade_is_a_cc_by_sa_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Estonia")
    assert source["license_url"].startswith("https://stat.ee/")
    assert source["attribution"].startswith("Source: Statistics Estonia")
    assert "CC BY-SA 4.0" in source["attribution"]
    assert "VKK12" in source["attribution"] and "VKK10" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-pxweb-v1-post-query"
    assert source["release"]["latest"]["url"].startswith(BASE_URL)
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_statee_trade_discovery_rows_are_bounded_suffixless_pxweb_v1_posts() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (px_table, dimensions, measures) in TABLES.items():
        name, reader, path, layer, reader_options = rows[table_id]
        assert name == table_id
        # The replacement scan only passes reader_options {"query": ...} to this reader.
        assert reader == "open_data_pxweb_v1_post"
        # Statistics Estonia statsql tables have no .px suffix (#1052).
        assert path == BASE_URL + px_table
        assert path.startswith("https://") and "/api/v1/" in path and not path.lower().endswith(".px")
        assert layer is None

        options = json.loads(reader_options)
        # reader_options["query"] is passed verbatim as the wrapper's second
        # argument, so it must be the whole PxWeb POST body.
        assert list(options) == ["query"]
        body = options["query"]
        assert list(body) == ["query"]
        query = body["query"]
        assert [item["code"] for item in query] == dimensions
        # Eliminated dimensions must be listed explicitly or PxWeb returns totals.
        assert _selection(query, "PART_COUNTRY") == {"filter": "all", "values": ["*"]}
        assert _selection(query, "ContentsCode") == {"filter": "item", "values": measures if px_table == "VKK12" else ["TRD_VAL"]}
        if px_table == "VKK10":
            assert _selection(query, "FLOW") == {"filter": "all", "values": ["*"]}
            assert _selection(query, "CN_PRODUCT") == {"filter": "item", "values": CN_CHAPTERS}
            assert _selection(query, "TIME") == {"filter": "top", "values": ["3"]}
        else:
            assert _selection(query, "FLOW")["filter"] == "item"
            assert _selection(query, "TIME") == {"filter": "all", "values": ["*"]}

        cells = _cells(px_table, query)
        measure_count = len(_selection(query, "ContentsCode")["values"])
        assert cells // measure_count > 0
        assert _tables()[table_id]["rows_estimate"] > 0
        assert cells < MAX_CELLS


def test_statee_trade_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, (px_table, dimensions, measures) in TABLES.items():
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        data_dimensions = [code for code in dimensions if code != "ContentsCode"]
        assert set(data_dimensions) <= set(table["columns_hint"])
        assert set(measures) <= set(table["columns_hint"])
        assert set(table["columns_hint"]) == set(data_dimensions) | set(measures)

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 20

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "LOAD httpfs;" in direct_sql
        assert "open_data_pxweb_v1_post(" in direct_sql
        assert f"'{rows[table_id][2]}'" in direct_sql
        assert "odd." not in direct_sql
        for measure in measures:
            column = f'"{measure}"' if " " in measure else measure
            assert f"{column} AS " in odd_sql and f"{column} AS " in direct_sql

        # The direct control is a bounded item-list POST on the same PxWeb table.
        body = re.search(r"'(\{\"query\":.*?\})'\s*\)", direct_sql, re.S)
        assert body is not None
        query = json.loads(body.group(1))["query"]
        assert [item["code"] for item in query] == dimensions
        assert _cells(px_table, query) <= 20 * len(measures) * (3 if px_table == "VKK10" else 1)

        if px_table == "VKK12":
            # 2025M12 is final: fixed month, fixed expected rows.
            assert validation["source_release"] == "2026M10"
            assert '"values":["2025M12"]' in direct_sql
            assert "TIME = '2025M12'" in odd_sql
        else:
            # Only the three newest months exist in the facade, so the pair floats on max(TIME).
            assert validation["source_release_floats"] is True
            assert '{"filter":"top","values":["3"]}' in direct_sql
            assert "(SELECT max(month) FROM " in direct_sql and "(SELECT max(month) FROM " in odd_sql

        def projection(sql: str) -> str:
            start = sql.index("\nSELECT ")
            return sql[start : sql.index("\nFROM ", start)]

        def tail(sql: str) -> str:
            return sql[sql.index("\nORDER BY ") :]

        # Same selected columns and same ORDER BY / LIMIT on both sides of the pair.
        assert projection(direct_sql) == projection(odd_sql)
        assert tail(direct_sql) == tail(odd_sql)


def test_statee_trade_warnings_cover_pxweb_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "euros" in warnings
        assert "NULL" in warnings
        assert "preliminary" in warnings
        assert "elimination" in warnings
        assert "25,000,000" in warnings and "1,000 calls per 10 s" in warnings
        assert ".px" in warnings and "#1052" in warnings
        assert "Smoke sample on 2026-12-22" in warnings
        if table_id == "trade_by_country_monthly":
            assert "135,356" in warnings
            assert "CC BY-SA 4.0" in warnings
            assert "TOTAL" in warnings
        elif table_id == "trade_balance_by_country_monthly":
            assert "67,678" in warnings
            assert "TOTAL only" in warnings or "PART_COUNTRY = 'TOTAL'" in warnings
            assert "deficit" in warnings
        else:
            assert "305,760" in warnings
            assert "top(3)" in warnings
            assert "EXP_EE" in warnings and "IMP_CON" in warnings and "IMP_ORI" in warnings
            assert "NET_UNIT" in warnings and "SUPPL_UNIT" in warnings
            assert "19 billion cells" in warnings
