from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "destatis.justice"
NAMESPACE = "odd.destatis_justice.latest"
API_BASE = "https://genesis.destatis.de/genesis/api/rest"
TABLES = {
    "convicted": {
        "url": f"{API_BASE}/tables/24311-0002/data",
        "columns": ["jahr", "offence", "nationality", "sex", "age_group", "convicted", "status"],
        "dimensions": "['statistic', 'DINSG', 'content', 'NAT', 'GES', 'ALT118', 'STAT01', 'JAHR']",
        "order_by": ["jahr", "offence", "nationality"],
        "limit": 12,
    },
    "prosecutions_by_land": {
        "url": f"{API_BASE}/tables/24211-0010/data",
        "columns": ["land", "land_name", "jahr", "subject_area", "proceedings", "status"],
        "dimensions": "['statistic', 'content', 'JAHR', 'DLAND', 'SGSTA1']",
        "order_by": ["land", "subject_area"],
        "limit": 6,
    },
    "prisoners_by_land": {
        "url": f"{API_BASE}/tables/24321-0002/data",
        "columns": ["land", "land_name", "stichtag", "detention_type", "nationality", "sex", "age_group", "prisoners", "status"],
        "dimensions": "['statistic', 'content', 'NAT', 'GES', 'ARTDV1', 'STAG', 'ALT024', 'DLAND']",
        "order_by": ["land", "detention_type"],
        "limit": 6,
    },
    "offences": {
        "url": f"{API_BASE}/variables/STAT01/values",
        "columns": ["offence", "offence_name_en", "offence_name_de"],
        "order_by": ["offence"],
        "limit": 3,
    },
    "subject_areas": {
        "url": f"{API_BASE}/variables/SGSTA1/values",
        "columns": ["subject_area", "subject_area_name_en", "subject_area_name_de"],
        "order_by": ["subject_area"],
        "limit": 3,
    },
}
CUBES = ("convicted", "prosecutions_by_land", "prisoners_by_land")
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


def _discover_blocks() -> dict[str, str]:
    blocks = {}
    for block in _source()["discovery"]["discover_sql"].split("UNION ALL"):
        name = re.search(r"SELECT '([a-z_]+)' AS name", block)
        assert name, block
        assert "'sql' AS reader" in block
        blocks[name.group(1)] = block
    return blocks


def test_destatis_justice_is_a_keyless_dl_de_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "Destatis" in source["authority"]
    assert "24311-0002 / 24211-0010 / 24321-0002" in source["attribution"]
    assert "Datenlizenz Deutschland" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == TABLES["convicted"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_destatis_justice_uses_only_the_keyless_genesis_rest_path() -> None:
    source_text = Path("registry/sources/destatis.justice.yml").read_text()
    assert "genesisWS" not in source_text.replace("/genesisWS/rest/2020 need a user token", "")
    for url in re.findall(r"https://genesis\.destatis\.de[^'\s]*", source_text):
        assert url.startswith(API_BASE), url


def test_destatis_justice_discover_sql_flattens_json_stat_cubes() -> None:
    blocks = _discover_blocks()
    assert list(blocks) == list(TABLES)
    for table_id in CUBES:
        block = blocks[table_id]
        expected = TABLES[table_id]
        assert f"read_json(''{expected['url']}''" in block
        assert "value DOUBLE[], status VARCHAR[], dimension JSON" in block
        # The cube layout is asserted so a Destatis reshuffle fails loudly instead of mislabeling rows.
        assert f"d.id = {expected['dimensions'].replace(chr(39), chr(39) * 2)}" in block
        assert "unexpected JSON-stat dimension order" in block
        # category.index is not in display order: codes are sorted by their index position.
        assert "list_sort" in block
        # '.' (unknown or secret) must become NULL, not 0.
        assert "IN (''.'', ''...'', ''x'', ''/'') THEN NULL" in block
        for column in expected["columns"]:
            assert re.search(rf"\b{column}\b", block), (table_id, column)
    for table_id in ("offences", "subject_areas"):
        assert f"read_json(''{TABLES[table_id]['url']}''" in blocks[table_id]


def test_destatis_justice_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS path") == len(TABLES)


def test_destatis_justice_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == expected["columns"]
        assert table["ask_for"]
        assert any("Smoke sample on 2026-12-21" in warning for warning in table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"'{expected['url']}'" in validation["direct_sql"]
        assert validation["direct_sql"].startswith("LOAD httpfs;")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert f"ORDER BY {', '.join(expected['order_by'])}" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert sql.rstrip().endswith(f"LIMIT {expected['limit']};")


def test_destatis_justice_direct_controls_do_not_reuse_the_facade_flatten() -> None:
    tables = _tables()
    for table_id in CUBES:
        direct = tables[table_id]["validations"][0]["direct_sql"]
        assert "list_sort" not in direct
    assert "JOIN pos s ON s.dim = 'STAT01'" in tables["convicted"]["validations"][0]["direct_sql"]
    assert "d.value[(p_jahr * d.size[4] + p_land)" in tables["prosecutions_by_land"]["validations"][0]["direct_sql"]


def test_destatis_justice_warns_about_totals_breaks_and_throttling() -> None:
    tables = _tables()
    for table_id in CUBES:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "'%TOTAL%'" in warnings
        assert "zu viele Anfragen" in warnings
        assert "category.index" in warnings
        assert "Datenlizenz Deutschland" in warnings
    convicted = "\n".join(tables["convicted"]["warnings"])
    assert "series break" in convicted
    assert "Do not sum across levels" in convicted
    assert "becomes NULL" in convicted
    assert "eurostat.crime" in convicted
    prisoners = "\n".join(tables["prisoners_by_land"]["warnings"])
    assert "no '%TOTAL%' member for detention_type" in prisoners
    assert "Pretrial" in prisoners
    assert "leading zero" in tables["prosecutions_by_land"]["columns_hint"]["land"]
