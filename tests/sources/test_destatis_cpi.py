from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "destatis.cpi"
NAMESPACE = "odd.destatis_cpi.latest"
API_BASE = "https://genesis.destatis.de/genesis/api/rest"
TABLES = {
    "cpi_headline_monthly": {
        "urls": [f"{API_BASE}/tables/61111-0002/data"],
        "columns": [
            "jahr", "monat", "period", "index_2020_100", "pct_change_yoy", "pct_change_mom",
            "index_status", "yoy_status", "mom_status",
        ],
        "order_by": ["jahr"],
        "limit": 2,
    },
    "cpi_coicop_monthly": {
        "urls": [f"{API_BASE}/tables/61111-0004/data"],
        "columns": ["coicop", "coicop_level", "jahr", "monat", "period", "index_2020_100", "status"],
        "order_by": ["coicop", "jahr"],
        "limit": 6,
    },
    "coicop_codes": {
        "urls": [f"{API_BASE}/variables/CC13A{level}/values" for level in (2, 3, 4, 5)],
        "columns": ["coicop", "coicop_level", "coicop_name_en", "coicop_name_de"],
        "order_by": ["coicop"],
        "limit": 3,
    },
}
CUBES = ("cpi_headline_monthly", "cpi_coicop_monthly")
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple[str, str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_destatis_cpi_is_a_keyless_dl_de_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "Destatis" in source["authority"]
    assert "Verbraucherpreisindex" in source["authority"]
    assert "61111-0002 / 61111-0004" in source["attribution"]
    assert "Datenlizenz Deutschland" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == TABLES["cpi_headline_monthly"]["urls"][0]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_destatis_cpi_uses_only_the_keyless_genesis_rest_path() -> None:
    source_text = Path("registry/sources/destatis.cpi.yml").read_text()
    assert "genesisWS" not in source_text.replace("/genesisWS/rest/2020 need a user token", "")
    for url in re.findall(r"https://genesis\.destatis\.de[^'\s]*", source_text):
        assert url.startswith(API_BASE), url


def test_destatis_cpi_discovery_rows_are_source_controlled_sql_per_table() -> None:
    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (_, reader, path) in rows.items():
        expected = TABLES[table_id]
        assert reader == "sql"
        for url in expected["urls"]:
            assert f"'{url}'" in path, (table_id, url)
        for column in expected["columns"]:
            assert re.search(rf"\b{column}\b", path), (table_id, column)
        # Every table path must be a single statement (the extension embeds it verbatim).
        assert ";" not in path


def test_destatis_cpi_discover_sql_flattens_json_stat_cubes() -> None:
    rows = _discovery_rows()
    for table_id in CUBES:
        path = rows[table_id][2]
        assert "value DOUBLE[], status VARCHAR[], dimension JSON" in path
        # category.index is not in display order: codes are sorted by their index position.
        assert "list_sort" in path
        assert "make_date(" in path
        # Unpublished future months arrive as '...' with value 0 and must not become rows.
        assert "WHERE index_status <> '...'" in path or "WHERE status <> '...'" in path

    headline = rows["cpi_headline_monthly"][2]
    # One cube, three content measures pivoted to columns, layout asserted.
    assert "d.id = ['statistic', 'DINSG', 'content', 'MONAT', 'JAHR']" in headline
    assert "unexpected JSON-stat dimension order" in headline
    for measure in ("PREIS1$QMU", "PREIS1$CH0004", "PREIS1$CH0005"):
        assert f'$.content.category.index."{measure}"' in headline
    # '-' means a rate of exactly zero and stays 0 for the rates, while '.' becomes NULL.
    assert "IN ('e', '()', 'p', '-') THEN c.v[c.p_yoy" in headline
    assert "IN ('e', '()', 'p') THEN c.v[c.p_idx" in headline

    coicop = rows["cpi_coicop_monthly"][2]
    # Four cubes with differing dimension orders: each is identified by its sorted dimension set
    # and decoded with its own strides instead of a hard-coded offset formula.
    assert "CASE list_sort(d.id)" in coicop
    for level in (2, 3, 4, 5):
        assert f"WHEN ['CC13A{level}', 'DINSG', 'JAHR', 'MONAT', 'content', 'statistic'] THEN 'CC13A{level}'" in coicop
    assert "unexpected JSON-stat dimensions in cube" in coicop
    assert "list_position(dims, 'MONAT')" in coicop
    assert "list_position(dims, cc_dim)" in coicop
    assert "list_aggregate(sz[i_c + 1:], 'product')" in coicop
    assert "len(v) = sz[i_m] * sz[i_j] * sz[i_c]" in coicop
    # Zero-filled non-final cells become NULL, never 0.
    assert "IN ('-', '.', '...', 'x', '/') THEN NULL" in coicop
    assert "CAST(substr(cc_dim, 6) AS INTEGER) AS coicop_level" in coicop

    codes = rows["coicop_codes"][2]
    assert "filename = true" in codes
    assert "regexp_extract(filename, 'CC13A([2-5])/values', 1)" in codes


def test_destatis_cpi_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS path") == len(TABLES)


def test_destatis_cpi_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == expected["columns"]
        assert table["ask_for"]
        assert table["rows_basis"] == "full"
        assert any("Smoke sample on 2026-12-22" in warning for warning in table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert validation["direct_sql"].startswith("LOAD httpfs;")
        assert any(f"'{url}'" in validation["direct_sql"] for url in expected["urls"])
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert f"ORDER BY {', '.join(expected['order_by'])}" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert sql.rstrip().endswith(f"LIMIT {expected['limit']};")


def test_destatis_cpi_direct_controls_do_not_reuse_the_facade_flatten() -> None:
    tables = _tables()
    for table_id in CUBES:
        direct = tables[table_id]["validations"][0]["direct_sql"]
        assert "list_sort" not in direct
        assert "list_position" not in direct
    headline = tables["cpi_headline_monthly"]["validations"][0]["direct_sql"]
    assert "d.value[(p_idx * d.size[4] + p_mon) * d.size[5] + p_jahr + 1]" in headline
    coicop = tables["cpi_coicop_monthly"]["validations"][0]["direct_sql"]
    # The direct control pins the 3-digit cube by code and uses that cube's own size order.
    assert "WHERE d.code = 'DS_004'" in coicop
    assert "d.value[(p_mon * d.size[5] + p_jahr) * d.size[6] + p_cc + 1]" in coicop
    assert "3 AS coicop_level" in coicop


def test_destatis_cpi_validation_filters_hit_published_months_only() -> None:
    tables = _tables()
    for table_id in CUBES:
        odd_sql = tables[table_id]["validations"][0]["odd_sql"]
        assert "jahr IN (2025, 2026)" in odd_sql
        assert "monat = 11" in odd_sql
    coicop_sql = tables["cpi_coicop_monthly"]["validations"][0]["odd_sql"]
    assert "coicop IN ('CC13-011', 'CC13-045', 'CC13-072')" in coicop_sql
    assert "coicop_level" in coicop_sql


def test_destatis_cpi_warns_about_levels_nulls_vpi_and_throttling() -> None:
    tables = _tables()
    for table_id in CUBES:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "zu viele Anfragen" in warnings
        assert "category.index" in warnings
        assert "Datenlizenz Deutschland" in warnings
        assert "HICP" in warnings
        assert "'...'" in warnings
    headline = "\n".join(tables["cpi_headline_monthly"]["warnings"])
    assert "exactly 0.0" in headline
    assert "2020 = 100" in headline
    assert "flash estimate" in headline.lower()
    coicop = "\n".join(tables["cpi_coicop_monthly"]["warnings"])
    assert "Always filter coicop_level" in coicop
    assert "cannot be summed" in coicop
    assert "become NULL, never 0" in coicop
    assert "'()'" in coicop
    assert "2-digit cube orders its dimensions differently" in coicop
    assert "Always filter on one level" in tables["cpi_coicop_monthly"]["columns_hint"]["coicop_level"]
    assert "filter on coicop_level" in "\n".join(tables["coicop_codes"]["warnings"])
