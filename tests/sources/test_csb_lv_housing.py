from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "csb_lv.housing"
NAMESPACE = "odd.csb_lv_housing.latest"
BASE_URL = "https://data.stat.gov.lv/api/v1/en/OSP_PUB/START/"
# table id -> (PxWeb table, dimensions, key columns, value columns)
TABLES = {
    "property_purchases": (
        "NOZ/BU/TSZ/TSZ030",
        ["PROP_LAND_REG", "AREA", "ContentsCode", "TIME"],
        ["property_code", "area_code", "year"],
        ["contracts", "total_eur", "average_eur"],
    ),
    "dwellings_by_tenure": (
        "POP/MA/MAS/MAS040",
        ["AREA", "OWS", "ContentsCode", "TIME"],
        ["area_code", "tenure", "year"],
        ["dwellings"],
    ),
    "new_dwellings_quarterly": (
        "NOZ/BU/BUE/BUE021c",
        ["AREA", "BUILDING", "ContentsCode", "TIME"],
        ["area_code", "building_code", "quarter"],
        ["dwellings", "area_thousand_m2"],
    ),
    "building_permits_quarterly": (
        "NOZ/BU/BUE/BUE011c",
        ["AREA", "BUILDING", "TOTAL_NEW", "ContentsCode", "TIME"],
        ["area_code", "building_code", "work_type", "quarter"],
        ["permits", "area_thousand_m2"],
    ),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
POST_BODY = re.compile(r"'(\{\"query\":.*\})'")


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered() -> list[tuple[str, str, str]]:
    return duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()


def _normalize(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


def _post_query(sql: str) -> list[dict]:
    [body] = POST_BODY.findall(sql)
    return json.loads(body)["query"]


def _columns(table_id: str) -> list[str]:
    _, _, keys, values = TABLES[table_id]
    position = keys.index("area_code") + 1
    return [*keys[:position], "area", *keys[position:], *values]


def test_csb_lv_housing_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "LV"}]
    assert source["license_url"] == "https://stat.gov.lv/en/about-osp"
    # The portal licence asks for the responsible authority, and TSZ030 is not a CSB table.
    assert "TSZ030 (Court Administration of Latvia)" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert all(px_table.rsplit("/", 1)[1] in source["attribution"] for px_table, *_ in TABLES.values())
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_csb_lv_housing_facades_read_full_tables_with_area_names() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovered()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    for name, _, sql in rows:
        px_table, dimensions, _, _ = TABLES[name]
        # Area codes differ between tables, so names must come from the table being read.
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        # A code missing from the metadata must surface as a NULL name, not a dropped row.
        assert sql.count("LEFT JOIN") == sql.count("JOIN") == 1
        # PxWeb drops a dimension that the query leaves out.
        query = _post_query(sql)
        assert [item["code"] for item in query] == dimensions
        assert all(item["selection"] == {"filter": "all", "values": ["*"]} for item in query)
        select_list = _normalize(sql).split(" FROM open_data_pxweb_v1_post(")[0].rsplit("SELECT ", 1)[1]
        assert re.findall(r" AS (\w+)", select_list) == _columns(name)


def test_csb_lv_housing_validation_pairs_differ_only_in_the_post_selection() -> None:
    discovered = {name: sql for name, _, sql in _discovered()}
    for table_id, table in _tables().items():
        _, dimensions, keys, _ = TABLES[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert list(table["columns_hint"]) == _columns(table_id)

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == keys
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"SELECT {', '.join(_columns(table_id))}\nFROM {ref}\n" in odd_sql
        assert "odd." not in direct_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]

        # Same SQL as the facade, but PxWeb does the filtering that odd_sql does in WHERE.
        query = direct_sql[direct_sql.index("WITH meta") : direct_sql.index("\nORDER BY")]
        assert _normalize(POST_BODY.sub("", query)) == _normalize(POST_BODY.sub("", discovered[table_id]))
        selections = _post_query(direct_sql)
        assert [item["code"] for item in selections] == dimensions
        where = odd_sql[odd_sql.index("\nWHERE ") : odd_sql.index("\nORDER BY")]
        requested = [value for item in selections if item["selection"]["filter"] == "item" for value in item["selection"]["values"]]
        assert sorted(re.findall(r"'([^']+)'", where)) == sorted(requested)


def test_csb_lv_housing_warnings_cover_the_pitfalls() -> None:
    traps = {
        "property_purchases": ("per contract, not per m2", "are not in the rows of their municipality or region", "Two sets of regions", "'LV0038001'"),
        "dwellings_by_tenure": ("Always filter tenure", "'LV0010000' here and 'LV0001000' there", "Inhabited dwellings only"),
        "new_dwellings_quarterly": ("thousand m2", "are also in the rows of their municipality", "Always filter building_code", "Never add the three"),
        "building_permits_quarterly": ("Permits are not dwellings", "Always filter work_type", "Published error in 2023Q2"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[table_id]:
            assert trap in warnings, (table_id, trap)
