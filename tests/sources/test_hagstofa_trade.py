from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hagstofa.trade"
NAMESPACE = "odd.hagstofa.latest"
BASE_URL = "https://px.hagstofa.is/pxen/api/v1/en/Efnahagur/utanrikisverslun/1_voruvidskipti/01_voruskipti/"
# table id -> (PxWeb table, dimension codes in POST order, measure column name)
TABLES = {
    "trade_by_country_monthly": ("UTA06003.px", ["Country", "Month"], "Exports and imports by countries 2015-2026"),
    "exports_by_sitc_country_monthly": (
        "UTA06107.px",
        ["SITC", "Country", "Month"],
        "Exports by SITC1 and 2, Rev.4 and countries 2015-2026",
    ),
    "imports_by_sitc_country_monthly": (
        "UTA06201.px",
        ["SITC", "Country", "Month"],
        "Imports by SITC1 and 2, Rev.4 and countries 2015-2026",
    ),
}
# PxWeb dimension sizes on 2026-12-22; the POST must stay under maxCells = 100,000.
DIMENSION_SIZES = {"Country": 253, "Month": 142, "SITC": 65, "Trade": 2, "Unit": 2}
MAX_CELLS = 100_000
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


def _cells(query: list[dict]) -> int:
    """Cells one POST asks for, with eliminated dimensions omitted from the query counted as 1."""
    cells = 1
    for item in query:
        selection = item["selection"]
        if selection["filter"] == "all":
            cells *= DIMENSION_SIZES[item["code"]]
        elif selection["filter"] == "top":
            cells *= int(selection["values"][0])
        else:
            cells *= len(selection["values"])
    return cells


def test_hagstofa_trade_is_a_cc_by_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Iceland")
    assert source["license_url"] == "https://www.statice.is/publications/open-data-access/"
    assert source["attribution"].startswith("Source: Statistics Iceland")
    assert "CC BY 4.0" in source["attribution"]
    for px_table, _, _ in TABLES.values():
        assert px_table.removesuffix(".px") in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_hagstofa_trade_discovery_rows_are_bounded_pxweb_v1_posts() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (px_table, dimensions, _) in TABLES.items():
        name, reader, path, layer, reader_options = rows[table_id]
        assert name == table_id
        # The replacement scan only passes reader_options {"query": ...} to this reader.
        assert reader == "open_data_pxweb_v1_post"
        assert path == BASE_URL + px_table
        assert path.startswith("https://") and "/api/v1/" in path and path.endswith(".px")
        assert layer is None

        options = json.loads(reader_options)
        # The replacement scan passes reader_options["query"] verbatim as the
        # wrapper's second argument, so it must be the whole PxWeb POST body.
        assert list(options) == ["query"]
        body = options["query"]
        assert list(body) == ["query"]
        query = body["query"]
        assert [item["code"] for item in query] == dimensions
        # Eliminated dimensions must be listed explicitly or PxWeb returns totals.
        assert "Country" in [item["code"] for item in query]
        if "SITC" in dimensions:
            assert [item for item in query if item["code"] == "SITC"][0]["selection"] == {"filter": "all", "values": ["*"]}
            assert [item for item in query if item["code"] == "Month"][0]["selection"] == {"filter": "top", "values": ["3"]}
        else:
            assert all(item["selection"] == {"filter": "all", "values": ["*"]} for item in query)

        # Dimensions not in the query (Trade / Unit) come back in full.
        cells = _cells(query) * (DIMENSION_SIZES["Trade"] if "SITC" not in dimensions else DIMENSION_SIZES["Unit"])
        assert cells > 0
        assert _tables()[table_id]["rows_estimate"] > 0
        assert cells < MAX_CELLS


def test_hagstofa_trade_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, (px_table, dimensions, measure) in TABLES.items():
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert set(dimensions) <= set(table["columns_hint"])
        assert measure in table["columns_hint"]
        assert ("Trade" if "SITC" not in dimensions else "Unit") in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 20

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert f'"{measure}" AS value' in odd_sql and f'"{measure}" AS value' in direct_sql
        assert "LOAD httpfs;" in direct_sql
        assert "open_data_pxweb_v1_post(" in direct_sql
        assert f"'{rows[table_id][2]}'" in direct_sql
        assert "odd." not in direct_sql

        # The direct control is a bounded item-list POST on the same PxWeb table.
        body = re.search(r"'(\{\"query\":.*?\})'\s*\)", direct_sql, re.S)
        assert body is not None
        query = json.loads(body.group(1))["query"]
        assert [item["code"] for item in query] == dimensions
        assert _cells(query) <= 20

        if table_id == "trade_by_country_monthly":
            # 2025M12 is final: fixed month, fixed expected rows (5 countries x 2 flows).
            assert validation["source_release"] == "2026M10"
            assert '"values":["2025M12"]' in direct_sql
            assert "Month = '2025M12'" in odd_sql
        else:
            # Only the three newest months exist in the facade, so the pair floats on max(Month).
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


def test_hagstofa_trade_warnings_cover_pxweb_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "million ISK" in warnings
        assert "double-quote" in warnings or "quote" in warnings
        assert "preliminary" in warnings
        assert "elimination" in warnings
        assert "100,000" in warnings and "403" in warnings
        assert "100 calls per 10 s" in warnings
        assert "Smoke sample on 2026-12-22" in warnings
        if table_id == "trade_by_country_monthly":
            assert "71,852" in warnings
            assert "Trade = '0'" in warnings
        else:
            assert "top(3)" in warnings
            assert "adds money to weight" in warnings
            assert "4.67 million cells" in warnings
