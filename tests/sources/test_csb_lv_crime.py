from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "csb_lv.crime"
NAMESPACE = "odd.csb_lv_crime.latest"
BASE_URL = "https://data.stat.gov.lv/api/v1/en/OSP_PUB/START/POP/NO/NOR/"
ALL = {"filter": "all", "values": ["*"]}
# table id -> (PxWeb table, dimension codes in POST order, PxWeb code -> facade column)
TABLES = {
    "recorded_crimes_by_municipality": (
        "NOR023",
        ["AREA", "CRIME", "ContentsCode", "TIME"],
        {"AREA": "area_code", "CRIME": "crime", "TIME": "year", "NOR023": "crimes", "NOR0231": "crimes_per_10k"},
    ),
    "recorded_crimes_by_offence": (
        "NOR010",
        ["CRIME", "ContentsCode", "TIME"],
        {"CRIME": "crime", "TIME": "year", "NOR010": "crimes", "NOR0101": "crimes_per_10k"},
    ),
    "persons_accused": (
        "NOR030",
        ["SEX", "AGE", "CRIME", "ContentsCode", "TIME"],
        {
            "SEX": "sex",
            "AGE": "age",
            "CRIME": "crime",
            "TIME": "year",
            "NOR030": "persons_accused",
            "NOR0301": "offences_by_accused",
        },
    ),
}
# PxWeb dimension sizes on 2026-12-23 (portal ?config: maxCells 100,000, 200 calls / 10 s).
DIMENSION_SIZES = {
    "NOR023": {"AREA": 46, "CRIME": 6, "ContentsCode": 2, "TIME": 5},
    "NOR010": {"CRIME": 14, "ContentsCode": 2, "TIME": 36},
    "NOR030": {"SEX": 3, "AGE": 2, "CRIME": 9, "ContentsCode": 2, "TIME": 10},
}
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


def _post_body(sql: str) -> dict:
    """The POST body passed as the wrapper's second argument (single quotes are doubled inside source SQL)."""
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql.replace("''", "'"), re.S)
    assert match is not None, sql
    return json.loads(match.group(1))


def _selection(query: list[dict], code: str) -> dict:
    return next(item for item in query if item["code"] == code)["selection"]


def _cells(px_table: str, query: list[dict]) -> int:
    cells = 1
    for item in query:
        selection = item["selection"]
        if selection["filter"] == "all":
            cells *= DIMENSION_SIZES[px_table][item["code"]]
        else:
            cells *= len(selection["values"])
    return cells


def _projection(sql: str) -> list[tuple[str, str]]:
    """(PxWeb code, facade column) pairs of a `"CODE" AS column, ...` select list."""
    start = sql.index("SELECT ") + len("SELECT ")
    end = min(index for index in (sql.find(" FROM ", start), sql.find("\nFROM ", start)) if index >= 0)
    pairs = [part.strip().replace('"', "").split(" AS ") for part in sql[start:end].split(",")]
    return [(code, column) for code, column in pairs]


def test_csb_lv_crime_is_a_cc_by_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Central Statistical Bureau of Latvia")
    assert "Ministry of the Interior" in source["authority"]
    assert source["license_url"] == "https://stat.gov.lv/en/about-osp"
    assert source["attribution"].startswith("Source: Official Statistics Portal of Latvia (Central Statistical Bureau)")
    assert "CC BY 4.0" in source["attribution"]
    for px_table in ("NOR010", "NOR023", "NOR030"):
        assert px_table in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_csb_lv_crime_discovery_rows_are_renaming_sql_over_whole_cube_posts() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (px_table, dimensions, columns) in TABLES.items():
        name, reader, path = rows[table_id]
        assert name == table_id
        # The wrapper returns PxWeb codes (AREA, NOR023 ...) as column names; the
        # source-controlled `sql` reader renames them to the documented columns.
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path.startswith("SELECT ")
        assert f"FROM open_data_pxweb_v1_post('{BASE_URL}{px_table}', '" in path
        assert _projection(path) == list(columns.items())
        assert [column for _, column in _projection(path)] == list(_tables()[table_id]["columns_hint"])

        body = _post_body(path)
        assert list(body) == ["query"]
        query = body["query"]
        assert [item["code"] for item in query] == dimensions
        # Every dimension is listed with filter "all": an empty query collapses the
        # eliminable dimensions (AREA, CRIME, SEX, AGE) to their totals, and a
        # single-measure POST names the value column after the table title.
        assert all(item["selection"] == ALL for item in query)

        cells = _cells(px_table, query)
        assert cells < MAX_CELLS
        assert cells // DIMENSION_SIZES[px_table]["ContentsCode"] > 0
        assert _tables()[table_id]["rows_estimate"] > 0


def test_csb_lv_crime_tables_have_matching_validation_pairs() -> None:
    for table_id, (px_table, dimensions, columns) in TABLES.items():
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert direct_sql.startswith("LOAD httpfs;\nLOAD open_data_duck;\n")
        assert f"open_data_pxweb_v1_post(\n  '{BASE_URL}{px_table}',\n" in direct_sql
        assert "odd." not in direct_sql
        assert "open_data_pxweb_v1_post" not in odd_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {ref}\n" in odd_sql

        # The direct control is a bounded item-list POST on the same table, aliased
        # to the facade's column names, with both measures so the value columns
        # keep their PxWeb codes.
        assert _projection(direct_sql) == list(columns.items())
        query = _post_body(direct_sql)["query"]
        assert [item["code"] for item in query] == dimensions
        assert _selection(query, "ContentsCode") == ALL
        assert _selection(query, "TIME") == {"filter": "item", "values": ["2024", "2025"]}
        assert "year IN ('2024', '2025')" in odd_sql
        assert _cells(px_table, query) <= validation["limit"] * 2
        for code in dimensions:
            if code in ("ContentsCode", "TIME"):
                continue
            selection = _selection(query, code)
            if selection["filter"] == "item":
                values = ", ".join(repr(value) for value in selection["values"])
                clause = f"{columns[code]} = {values}" if len(selection["values"]) == 1 else f"{columns[code]} IN ({values})"
                assert clause in odd_sql, (table_id, clause)
            else:
                assert selection == ALL
                assert columns[code] not in odd_sql.split("WHERE")[1].split("ORDER BY")[0]

        def selected_columns(sql: str) -> list[str]:
            start = sql.index("\nSELECT ") + len("\nSELECT ")
            projection = sql[start : sql.index("\nFROM ", start)]
            return [part.strip().split(" AS ")[-1] for part in projection.split(",")]

        def tail(sql: str) -> str:
            return sql[sql.index("\nORDER BY ") :]

        assert selected_columns(direct_sql) == selected_columns(odd_sql) == list(columns.values())
        assert tail(direct_sql) == tail(odd_sql)
        assert validation["order_by"] == [column for column in columns.values() if column not in ("crimes", "crimes_per_10k", "persons_accused", "offences_by_accused")]
        assert f"ORDER BY {', '.join(validation['order_by'])}\nLIMIT {validation['limit']};" in odd_sql


def test_csb_lv_crime_warnings_cover_pxweb_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "100,000 cells" in warnings and "200 calls per 10 s" in warnings
        assert "open_data_pxweb_v1_post" in warnings
        assert "filter 'all'" in warnings and "table title" in warnings
        assert "HEAD is HTTP 400" in warnings or "HEAD with HTTP 400" in warnings
        assert "Smoke sample on 2026-12-23" in warnings
        assert "CC BY 4.0" in warnings
        assert "never sum" in warnings.lower()
        for key in ("ask_for", "warnings"):
            assert all(isinstance(item, str) and len(item) > 10 for item in table[key]), (table_id, key)
        assert all(isinstance(value, str) for value in table["columns_hint"].values())
    municipality = "\n".join(_tables()["recorded_crimes_by_municipality"]["warnings"])
    assert "'LV'" in municipality and "'UNK'" in municipality
    assert "2021" in municipality and "1 July 2021" in municipality
    assert "'LV0038001'" in municipality and "Madona" in municipality
    assert "'CRIM_SER_PART_SER' = 'CRIM_PART_SER' + 'CRIM_SER'" in municipality
    offence = "\n".join(_tables()["recorded_crimes_by_offence"]["warnings"])
    assert "NULL" in offence and "2025" in offence and "year <= 2024" in offence
    assert "'CC175_180'" in offence and "1990" in offence
    accused = "\n".join(_tables()["persons_accused"]["warnings"])
    assert "'Y_LE17'" in accused and "'T' = 'M' + 'F'" in accused
    assert "persons_accused counts people" in accused
