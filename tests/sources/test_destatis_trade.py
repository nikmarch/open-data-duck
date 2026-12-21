from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "destatis.trade"
NAMESPACE = "odd.destatis_trade.latest"
API_BASE = "https://genesis.destatis.de/genesis/api/rest"
ANNUAL_URL = f"{API_BASE}/tables/51000-0032/data"
MONTHLY_URL = f"{API_BASE}/tables/51000-0033/data"
PARTNERS_URL = f"{API_BASE}/variables/STLAH/values"
TRADE_COLUMNS = ["exports_eur_k", "imports_eur_k", "exports_tonnes", "imports_tonnes", "provisional"]
TABLES = {
    "laender_partner_annual": {
        "url": ANNUAL_URL,
        "columns": ["land", "land_name", "jahr", "partner", *TRADE_COLUMNS],
        "dimensions": "['statistic', 'content', 'DLANDX', 'JAHR', 'STLAH']",
        "order_by": ["land", "partner"],
        "limit": 4,
    },
    "laender_partner_monthly": {
        "url": MONTHLY_URL,
        "columns": ["land", "land_name", "jahr", "monat", "partner", *TRADE_COLUMNS],
        "dimensions": "['statistic', 'content', 'MONAT', 'DLANDX', 'JAHR', 'STLAH']",
        "order_by": ["monat"],
        "limit": 3,
    },
    "partners": {
        "url": PARTNERS_URL,
        "columns": ["partner", "partner_name_en", "partner_name_de"],
        "order_by": ["partner"],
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


def test_destatis_trade_is_a_keyless_dl_de_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "Destatis" in source["authority"]
    assert "51000-0032 / 51000-0033" in source["attribution"]
    assert "Datenlizenz Deutschland" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == ANNUAL_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_destatis_trade_uses_only_the_keyless_genesis_rest_path() -> None:
    source_text = Path("registry/sources/destatis.trade.yml").read_text()
    # The token-gated /genesisWS/rest/2020 tablefile endpoints must never be used.
    assert "genesisWS" not in source_text.replace("/genesisWS/rest/2020 need a user token", "")
    for url in re.findall(r"https://genesis\.destatis\.de[^'\s]*", source_text):
        assert url.startswith(API_BASE), url


def test_destatis_trade_discover_sql_flattens_json_stat_cubes() -> None:
    blocks = _discover_blocks()
    assert list(blocks) == list(TABLES)
    for table_id in ("laender_partner_annual", "laender_partner_monthly"):
        block = blocks[table_id]
        expected = TABLES[table_id]
        assert f"read_json(''{expected['url']}''" in block
        assert "maximum_object_size = 200000000" in block
        # Typed read keeps the 5.7M-cell monthly value array as DOUBLE[] instead of JSON.
        assert "value DOUBLE[], status VARCHAR[], dimension JSON" in block
        # The cube layout is asserted, so a Destatis reshuffle fails loudly instead of mislabeling rows.
        assert f"d.id = {expected['dimensions'].replace(chr(39), chr(39) * 2)}" in block
        assert "unexpected JSON-stat dimension order" in block
        # category.index is not in display order: codes are sorted by their index position.
        for dim in ("DLANDX", "JAHR", "STLAH"):
            assert f"$.{dim}.category.index" in block
        assert "list_sort" in block
        for code in ("WERTA$QMU", "WERTE$QMU", "GEWA$QMU", "GEWE$QMU"):
            assert code in block
        # '...' (not yet available) becomes NULL and 'p' feeds the provisional flag.
        assert "= ''...'' THEN NULL" in block
        assert "''p'') AS provisional" in block
        for column in expected["columns"]:
            assert f"AS {column}" in block or f"{column}," in block or f"{column}\n" in block, (table_id, column)
    assert "MONAT" in blocks["laender_partner_monthly"]
    assert "MONAT" not in blocks["laender_partner_annual"]
    assert f"read_json(''{PARTNERS_URL}''" in blocks["partners"]


def test_destatis_trade_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS path") == len(TABLES)


def test_destatis_trade_tables_have_matching_validation_pairs() -> None:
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


def test_destatis_trade_direct_controls_do_not_reuse_the_facade_flatten() -> None:
    tables = _tables()
    annual = tables["laender_partner_annual"]["validations"][0]["direct_sql"]
    monthly = tables["laender_partner_monthly"]["validations"][0]["direct_sql"]
    # Independent decoders: annual joins every offset to a position table, monthly
    # computes the row-major offset of each requested cell; neither uses list_sort.
    assert "JOIN pos s ON s.dim = 'STLAH'" in annual
    assert "d.value[((((p_content * d.size[3] + p_monat)" in monthly
    assert "list_sort" not in annual and "list_sort" not in monthly


def test_destatis_trade_warns_about_land_allocation_and_throttling() -> None:
    tables = _tables()
    for table_id in ("laender_partner_annual", "laender_partner_monthly"):
        table = tables[table_id]
        warnings = "\n".join(table["warnings"])
        assert "Land of origin" in warnings and "Land of destination" in warnings
        assert "'17' (Foreign countries)" in warnings and "'18'" in warnings
        assert "no world-total partner code" in warnings
        assert "zu viele Anfragen" in warnings
        assert "category.index" in warnings
        assert "genesisWS/rest/2020 need a user token" in warnings
        assert "eurostat.comext" in warnings
        assert "leading zero" in table["columns_hint"]["land"]
    monthly = "\n".join(tables["laender_partner_monthly"]["warnings"])
    assert "52 MB" in monthly and "CREATE TABLE" in monthly
    assert "startyear" in monthly
    assert "STLAH" in tables["partners"]["description"]
