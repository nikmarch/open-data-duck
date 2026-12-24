from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statfin.crime"
NAMESPACE = "odd.statfin_crime.latest"
BASE_URL = "https://pxdata.stat.fi/PxWeb/api/v1/en/StatFin/rpk/"
DIMENSIONS = {
    "13ex.px": ["timeperiod_y", "alue_23_20230101", "rikokset_74_20211209", "contentscode"],
    "13it.px": ["timeperiod_m", "alue_23_20230101", "rikokset_74_20211209", "contentscode"],
}
COLUMNS = {
    "timeperiod_y": "year",
    "timeperiod_m": "month",
    "alue_23_20230101": "area_code",
    "rikokset_74_20211209": "offence_code",
    "rikokset_lkm": "offences_known",
    "seilmvuosi_YYYY": "solved_offences",
    "syilmvuosi_YYYY": "reported_to_prosecutor",
    "syiilmvuosi_YYYY": "not_reported_to_prosecutor",
    "syitutk": "under_investigation",
    "syitoei": "no_offence_found",
    "selvitys_pros": "clearance_rate_pct",
}
SEVEN_MEASURES = [
    "rikokset_lkm", "seilmvuosi_YYYY", "syilmvuosi_YYYY", "syiilmvuosi_YYYY", "syitutk", "syitoei", "selvitys_pros",
]
ALL = {"filter": "all", "values": ["*"]}
SSS = {"filter": "item", "values": ["SSS"]}
TOTAL = {"filter": "item", "values": ["101T603"]}
# table id -> (PxWeb table, facade POST selections per non-measure dimension, measures)
TABLES = {
    "offences_national_yearly": ("13ex.px", [ALL, SSS, ALL], SEVEN_MEASURES),
    "offences_total_by_municipality_yearly": ("13ex.px", [ALL, ALL, TOTAL], SEVEN_MEASURES),
    "offences_by_municipality_latest_year": ("13ex.px", [{"filter": "top", "values": ["1"]}, ALL, ALL], ["rikokset_lkm"]),
    "offences_total_by_municipality_monthly": ("13it.px", [ALL, ALL, TOTAL], ["rikokset_lkm"]),
    "offences_national_monthly": ("13it.px", [ALL, SSS, ALL], ["rikokset_lkm"]),
}
# PxWeb dimension sizes on 2026-12-23 (StatFin ?config: maxCells 120,000, 30 calls / 60 s).
DIMENSION_SIZES = {
    "13ex.px": {"timeperiod_y": 46, "alue_23_20230101": 311, "rikokset_74_20211209": 209, "contentscode": 14},
    "13it.px": {"timeperiod_m": 213, "alue_23_20230101": 311, "rikokset_74_20211209": 209, "contentscode": 1},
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


def test_statfin_crime_is_a_cc_by_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Finland")
    assert "police" in source["authority"] and "Customs" in source["authority"] and "Border Guard" in source["authority"]
    assert source["license_url"] == "https://stat.fi/org/lainsaadanto/copyright_en.html"
    assert source["attribution"].startswith("Source: Statistics Finland")
    assert "CC BY 4.0" in source["attribution"]
    assert "13ex" in source["attribution"] and "13it" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-pxweb-v1-post-query"
    assert source["release"]["latest"]["url"] == BASE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_statfin_crime_discovery_rows_are_renaming_sql_over_bounded_pxweb_v1_posts() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (px_table, selections, measures) in TABLES.items():
        name, reader, path = rows[table_id]
        assert name == table_id
        # The wrapper returns Finnish PxWeb codes; the `sql` reader renames them.
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path.startswith("SELECT ")
        assert f"FROM open_data_pxweb_v1_post('{BASE_URL}{px_table}', '" in path
        dimensions = DIMENSIONS[px_table]
        for code in dimensions[:-1] + measures:
            assert f"{code} AS {COLUMNS[code]}" in path
        # Only the columns the table documents are selected.
        assert set(re.findall(r" AS ([a-z_]+)", path.split(" FROM ")[0])) == set(_tables()[table_id]["columns_hint"])

        body = _post_body(path)
        assert list(body) == ["query"]
        query = body["query"]
        assert [item["code"] for item in query] == dimensions
        # Eliminated dimensions (area, offence code) are always listed explicitly,
        # otherwise PxWeb returns totals only.
        for code, selection in zip(dimensions[:-1], selections):
            assert _selection(query, code) == selection
        assert _selection(query, "contentscode") == {"filter": "item", "values": measures}

        cells = _cells(px_table, query)
        assert cells // len(measures) > 0
        assert _tables()[table_id]["rows_estimate"] > 0
        assert cells < MAX_CELLS


def test_statfin_crime_full_cube_would_exceed_the_pxweb_cell_cap() -> None:
    # Documents why the facades are slices: one year of all areas x all codes is already
    # 64,999 cells per measure, and two years (or two measures) break the 120,000 cap.
    sizes = DIMENSION_SIZES["13ex.px"]
    one_year = sizes["alue_23_20230101"] * sizes["rikokset_74_20211209"]
    assert one_year == 64_999 < MAX_CELLS
    assert 2 * one_year > MAX_CELLS
    assert sizes["timeperiod_y"] * one_year > MAX_CELLS


def test_statfin_crime_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, (px_table, selections, measures) in TABLES.items():
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert table["rows_basis"] == ("sample" if table_id == "offences_by_municipality_latest_year" else "full")

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 20
        if table_id == "offences_by_municipality_latest_year":
            # top(1) floats to the newest year on both sides of the pair.
            assert validation["source_release_floats"] is True
        else:
            assert validation["source_release"]

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "LOAD httpfs;" in direct_sql
        assert "LOAD open_data_duck;" in direct_sql
        assert f"open_data_pxweb_v1_post(\n  '{BASE_URL}{px_table}',\n" in direct_sql
        assert "odd." not in direct_sql

        # The direct control is a bounded item-list POST on the same PxWeb table,
        # aliased to the facade's column names, inside the facade's own slice.
        dimensions = DIMENSIONS[px_table]
        query = _post_body(direct_sql)["query"]
        assert [item["code"] for item in query] == dimensions
        control_measures = _selection(query, "contentscode")["values"]
        assert set(control_measures) <= set(measures)
        assert _cells(px_table, query) <= 20 * len(control_measures)
        for code in control_measures:
            assert f"{code} AS {COLUMNS[code]}" in direct_sql
        facade_sql = rows[table_id][2]
        for code in dimensions[:-1]:
            assert f"{code} AS {COLUMNS[code]}" in direct_sql
            assert f"{code} AS {COLUMNS[code]}" in facade_sql
        for code, selection in zip(dimensions[1:-1], selections[1:]):
            if selection["filter"] == "item":
                assert set(_selection(query, code)["values"]) <= set(selection["values"])
        time_code = dimensions[0]
        if table_id == "offences_by_municipality_latest_year":
            assert _selection(query, time_code) == {"filter": "top", "values": ["1"]}
            assert "year" not in odd_sql.split("WHERE")[1].split("ORDER BY")[0]
        else:
            pinned = _selection(query, time_code)["values"]
            # 2025 is a final annual year; 2026M07-M09 are read live on both sides.
            assert pinned == (["2024", "2025"] if px_table == "13ex.px" else ["2026M07", "2026M08", "2026M09"])
            assert f"{COLUMNS[time_code]} IN ({', '.join(repr(p) for p in pinned)})" in odd_sql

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


def test_statfin_crime_warnings_cover_pxweb_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "120,000" in warnings and "30 calls per 60 s" in warnings
        assert "open_data_pxweb_v1_post" in warnings and "#1045" in warnings
        assert "Smoke sample on 2026-12-23" in warnings
        assert "renames the PxWeb codes" in warnings
        assert "2021" in warnings  # traffic infractions left the register
        assert "never sum across" in warnings.lower()
        if "national" in table_id:
            assert "NULL" in warnings and "not in force" in warnings
            assert "offence_code" in warnings and "nested" in warnings
        else:
            assert "SSS" in warnings and "area_code" in warnings
            assert "not population-adjusted" in warnings
        if table_id == "offences_by_municipality_latest_year":
            assert "top(1)" in warnings and "403" in warnings
            assert "64,999" in warnings
        if "monthly" in table_id:
            assert "Preliminary" in warnings
        if table_id == "offences_total_by_municipality_yearly":
            assert "100,142 cells" in warnings
