from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "surs.housing"
NAMESPACE = "odd.surs_housing.latest"
BASE_URL = "https://pxweb.stat.si/SiStatData/api/v1/en/Data/"
# table id -> (SiStat table, dimensions, order_by)
TABLES = {
    "house_price_index": ("0419001S", ["STANOVANJSKE NEPREMIČNINE", "ČETRTLETJE", "INDEKS"], ["dwelling_code", "quarter"]),
    "house_sales": ("0419030S", ["STANOVANJSKE NEPREMIČNINE", "ČETRTLETJE", "MERITVE"], ["dwelling_code", "quarter"]),
    "dwellings_completed": (
        "1906903S",
        ["OBČINE", "MERITVE", "LETO", "STANOVANJA PO ŠTEVILU SOB"],
        ["area_code", "year", "rooms"],
    ),
    "building_permits": ("1970717S", ["OBČINE", "TIP STAVBE", "LETO", "MERITVE"], ["area_code", "year", "building_type"]),
}
# SiStat measure code -> facade column. A swapped pair would still pass a self-comparison.
MEASURES = {
    "house_price_index": {
        "35": "index_2025",
        "4": "index_2015",
        "2": "index_previous_quarter",
        "3": "index_same_quarter_last_year",
        "1": "index_last_quarter_of_previous_year",
    },
    "house_sales": {"1": "transactions", "2": "value_eur"},
    "dwellings_completed": {"1": "dwellings", "2": "floor_space_m2"},
    "building_permits": {
        "1": "buildings",
        "2": "building_floor_area_m2",
        "3": "building_volume_m3",
        "4": "dwellings",
        "5": "dwelling_floor_space_m2",
        "6": "business_floor_space_m2",
    },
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


def test_surs_housing_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "SI"}]
    assert source["license_url"] == "https://www.stat.si/StatWeb/en/StaticPages/Index/Copyright"
    assert source["attribution"].startswith("Source: SURS")
    assert all(px_table in source["attribution"] for px_table, *_ in TABLES.values())
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_surs_housing_facades_read_full_tables_with_labels() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovered()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    for name, _, sql in rows:
        px_table, dimensions, _ = TABLES[name]
        assert set(re.findall(r"https://[^']+", sql)) == {f"{BASE_URL}{px_table}.px"}
        # A code missing from the metadata must surface as a NULL label, not a dropped row.
        assert sql.count("LEFT JOIN") == sql.count("JOIN") > 0
        assert set(re.findall(r"dimension = '([^']+)'", sql)) <= set(dimensions)
        # PxWeb drops a dimension that the query leaves out, which would shift the columns.
        query = _post_query(sql)
        assert [item["code"] for item in query] == dimensions
        assert all(item["selection"] == {"filter": "all", "values": ["*"]} for item in query)
        assert dict(re.findall(r"WHERE \w+ = '(\d+)'\) AS (\w+)", sql)) == MEASURES[name]


def test_surs_housing_validation_pairs_differ_only_in_the_post_selection() -> None:
    discovered = {name: sql for name, _, sql in _discovered()}
    for table_id, table in _tables().items():
        _, dimensions, order_by = TABLES[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        columns = list(table["columns_hint"])
        assert columns[-len(MEASURES[table_id]) :] == list(MEASURES[table_id].values())

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"SELECT {', '.join(columns)}\nFROM {ref}\n" in odd_sql
        assert "odd." not in direct_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]

        # Same SQL as the facade, but PxWeb does the filtering that odd_sql does in WHERE.
        query = direct_sql[direct_sql.index("WITH meta") : direct_sql.index("\nORDER BY")]
        assert _normalize(POST_BODY.sub("", query)) == _normalize(POST_BODY.sub("", discovered[table_id]))
        selections = _post_query(direct_sql)
        assert [item["code"] for item in selections] == dimensions
        assert any(item["selection"]["filter"] == "item" for item in selections)


def test_surs_housing_warnings_cover_the_pitfalls() -> None:
    traps = {
        "house_price_index": ("indices, not prices", "'1.2.1.2' includes Maribor here", "provisional"),
        "house_sales": ("Types are nested", "'1.2.1.2' leaves Maribor out here", "provisional"),
        "dwellings_completed": ("estimate", "Leave it out when you add municipalities", "Published errors", "Do not add it"),
        "building_permits": ("different things", "Leave it out when you add municipalities", "Break in 2015", "Break in 2016"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[table_id]:
            assert trap in warnings, (table_id, trap)
