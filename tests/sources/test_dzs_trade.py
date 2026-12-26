from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "dzs.trade"
NAMESPACE = "odd.dzs_trade.latest"
BASE_URL = "https://web.dzs.hr/PXWeb/api/v1/en/Robna%20razmjena%20s%20inozemstvom/"
MAX_CELLS = 100_000  # portal ?config: maxCells
CUBE_ROWS = 244 * 99 * 2  # partner codes x chapter codes x flows
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}
# table id -> (year folder, facade name of the PxWeb Year column)
TABLES = {
    "trade_by_country_cn2_annual": ("u%202025.%20godini.fld", "year"),
    "trade_by_country_cn2_ytd": ("u%202026.%20godini.fld", "period"),
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _columns(period: str) -> list[str]:
    return ["country_code", "cn2", "flow", period, "quantity_kg", "value_eur"]


def _post(sql: str) -> tuple[str, dict[str, list[str]]]:
    """URL and selected values by dimension of the only PxWeb POST in a statement."""
    ((url, body),) = re.findall(r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'([^']+)'\s*\)", sql)
    return url, {item["code"]: item["selection"]["values"] for item in json.loads(body)["query"]}


def test_dzs_trade_is_an_attribution_only_pxweb_v1_post_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert source["license_url"] == "https://web.dzs.hr/Hrv/about_us/Legals/Open%20Licence.pdf"
    assert "Open Licence of the Republic of Croatia" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_dzs_trade_reads_each_table_with_one_post_under_the_cell_cap() -> None:
    sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(sql.rstrip().rstrip(";")).fetchall()
    assert [name for name, _, _ in rows] == list(TABLES)
    # The native check refuses these tokens even in quoted names such as "Export/Import".
    assert not BLOCKED_TOKENS & set(re.findall(r"[a-z0-9_]+", sql.lower()))
    for name, reader, path in rows:
        folder, period = TABLES[name]
        assert reader == "sql"
        url, selection = _post(path)
        assert url == f"{BASE_URL}{folder}/Country2_Eng.px"
        # Quantity and euro. One indicator renames the value column; three exceed the cap.
        assert selection == {"Indicator": ["1", "2"]}
        assert CUBE_ROWS * 2 <= MAX_CELLS < CUBE_ROWS * 3
        columns = ", ".join(_columns(period))
        assert path.startswith(f"SELECT {columns} FROM ")
        assert path.endswith(f" AS d({columns})")
        assert list(_tables()[name]["columns_hint"]) == _columns(period)


def test_dzs_trade_validation_pairs_compare_the_same_slice() -> None:
    for table_id, (folder, period) in TABLES.items():
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        (validation,) = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        url, selection = _post(direct_sql)
        assert url == f"{BASE_URL}{folder}/Country2_Eng.px"
        assert selection["Indicator"] == ["1", "2"]
        assert selection["Combined Nomenclature"] == ["TOTAL CN"]
        assert re.findall(r'" AS (\w+)', direct_sql) == _columns(period)
        assert f"SELECT {', '.join(_columns(period))}\nFROM {ref}\n" in odd_sql
        assert f"country_code IN ({', '.join(map(repr, selection['Countries']))}) AND cn2 = 'TOTAL CN'" in odd_sql

        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["country_code", "cn2", "flow"]
        assert validation["limit"] == 2 * len(selection["Countries"])
        tail = f"ORDER BY country_code, cn2, flow\nLIMIT {validation['limit']};"
        assert tail in direct_sql and tail in odd_sql
    # The year-to-date label moves with every release.
    assert "I-IX" not in _tables()["trade_by_country_cn2_ytd"]["validations"][0]["odd_sql"]


def test_dzs_trade_warnings_cover_the_pitfalls() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "'TOTAL CN' are aggregate rows" in text
        assert "'1' is import and '2' is export" in text
        assert "HTTP 429" in text
    assert "cumulative" in warnings["trade_by_country_cn2_ytd"]
    assert "2010-2024" in warnings["trade_by_country_cn2_annual"]
