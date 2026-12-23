from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "destatis.population"
NAMESPACE = "odd.destatis_population.latest"
API_BASE = "https://genesis.destatis.de/genesis/api/rest"
TABLES = {
    "population_land_age_sex": {
        "url": f"{API_BASE}/tables/12411-0013/data",
        "columns": ["land", "land_name", "reference_date", "sex", "age", "age_years", "persons", "status"],
        "dimensions": "['statistic', 'content', 'GES', 'DLAND', 'STAG', 'ALT103']",
        "open_age": ("ALT090UM", 90),
        "order_by": ["land", "age"],
        "limit": 8,
    },
    "population_germany_age": {
        "url": f"{API_BASE}/tables/12411-0005/data",
        "columns": ["reference_date", "age", "age_years", "persons", "status"],
        "dimensions": "['statistic', 'DINSG', 'content', 'STAG', 'ALT013']",
        "open_age": ("ALT085UM", 85),
        "order_by": ["age"],
        "limit": 4,
    },
}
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


def test_destatis_population_is_a_keyless_dl_de_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "Destatis" in source["authority"]
    assert "12411" in source["authority"]
    assert "12411-0013 / 12411-0005" in source["attribution"]
    assert "Datenlizenz Deutschland" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == TABLES["population_land_age_sex"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_destatis_population_uses_only_the_keyless_genesis_rest_path() -> None:
    source_text = Path("registry/sources/destatis.population.yml").read_text()
    assert "genesisWS" not in source_text.replace("/genesisWS/rest/2020 need a user token", "")
    for url in re.findall(r"https://genesis\.destatis\.de[^'\s]*", source_text):
        assert url.startswith(API_BASE), url
    # The login-redirecting host is mentioned only as a warning, never read.
    assert "read_json(''https://www-genesis" not in source_text


def test_destatis_population_discover_sql_flattens_json_stat_cubes() -> None:
    blocks = _discover_blocks()
    assert list(blocks) == list(TABLES)
    for table_id, expected in TABLES.items():
        block = blocks[table_id]
        assert f"read_json(''{expected['url']}''" in block
        assert "value DOUBLE[], status VARCHAR[], dimension JSON" in block
        # The cube layout is asserted so a Destatis reshuffle fails loudly instead of mislabeling rows.
        assert f"d.id = {expected['dimensions'].replace(chr(39), chr(39) * 2)}" in block
        assert "unexpected JSON-stat dimension order" in block
        # category.index is not in display order: codes are sorted by their index position.
        assert "list_sort" in block
        # Suppressed cells become NULL; '-' (nothing) keeps its 0.
        assert "IN (''.'', ''...'', ''x'', ''/'') THEN NULL" in block
        assert "CAST(c.v[j + 1] AS BIGINT)" in block
        # age_years: NULL for the total, the open-ended class pinned to its lower bound.
        open_code, open_years = expected["open_age"]
        assert f"WHEN age = ''%TOTAL%'' THEN NULL WHEN age = ''{open_code}'' THEN {open_years}" in block
        assert "CAST(substr(age, 4, 3) AS INTEGER)" in block
        assert "CAST(stag_code AS DATE) AS reference_date" in block
        for column in expected["columns"]:
            assert re.search(rf"\b{column}\b", block), (table_id, column)
    assert "WHEN ''09'' THEN ''Bayern''" in blocks["population_land_age_sex"]
    assert "land" not in blocks["population_germany_age"].split("cells AS")[1]


def test_destatis_population_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS path") == len(TABLES)


def test_destatis_population_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == expected["columns"]
        assert table["rows_basis"] == "full"
        assert table["ask_for"]
        assert any("Smoke sample on 2026-12-22" in warning for warning in table["warnings"])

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
        assert "2024-12-31" in validation["direct_sql"] and "2024-12-31" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert sql.rstrip().endswith(f"LIMIT {expected['limit']};")


def test_destatis_population_direct_controls_do_not_reuse_the_facade_flatten() -> None:
    tables = _tables()
    for table_id in TABLES:
        direct = tables[table_id]["validations"][0]["direct_sql"]
        assert "list_sort" not in direct
        assert "substr(age" not in direct
    land = tables["population_land_age_sex"]["validations"][0]
    assert "JOIN pos a ON a.dim = 'ALT103'" in land["direct_sql"]
    assert "sex = '%TOTAL%'" in land["odd_sql"]
    germany = tables["population_germany_age"]["validations"][0]
    assert "d.value[p_stag * d.size[5] + p_alt + 1]" in germany["direct_sql"]


def test_destatis_population_warns_about_totals_breaks_and_throttling() -> None:
    tables = _tables()
    for table_id in TABLES:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "'%TOTAL%'" in warnings
        assert "zu viele Anfragen" in warnings
        assert "category.index" in warnings
        assert "Datenlizenz Deutschland" in warnings
        assert "2011" in warnings and "2022" in warnings
        assert "eurostat.dissemination-api" in warnings
    land = "\n".join(tables["population_land_age_sex"]["warnings"])
    assert "East German" in land
    assert "0 (not NULL)" in land
    assert "no Germany row" in land
    assert "'ALT090UM'" in land
    assert "leading zero" in tables["population_land_age_sex"]["columns_hint"]["land"]
    germany = "\n".join(tables["population_germany_age"]["warnings"])
    assert "no sex and no Land dimension" in germany
    assert "'ALT085UM'" in germany
