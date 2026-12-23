from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ibge.sidra"
NAMESPACE = "odd.ibge_sidra.latest"
API_BASE = "https://servicodados.ibge.gov.br/api/v3/agregados"
TABLE_URLS = {
    "population_estimates_municipality": f"{API_BASE}/6579/periodos/-6/variaveis/9324?localidades=N6%5Ball%5D&view=flat",
    "gdp_municipality": f"{API_BASE}/5938/periodos/-6/variaveis/37?localidades=N6%5Ball%5D&view=flat",
}
VALUE_COLUMNS = {
    "population_estimates_municipality": "resident_population",
    "gdp_municipality": "gdp_brl_thousands",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_ibge_sidra_is_a_no_key_json_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert "IBGE" in source["authority"]
    assert "IBGE" in source["attribution"]
    assert "auth" not in source
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_URLS)


def test_ibge_sidra_urls_use_servicodados_with_encoded_brackets() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    for url in TABLE_URLS.values():
        assert "[" not in url and "]" not in url
        assert "periodos/all" not in url
        assert f"read_json(''{url}''" in discover_sql
    assert "apisidra" not in discover_sql


def test_ibge_sidra_validation_pairs_are_table_level() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["municipality_code", "year"]
        assert validation["limit"] == 6
        assert f"'{TABLE_URLS[table_id]}'" in validation["direct_sql"]
        assert "NC = '6'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert "('3304557', '3550308', '5300108')" in sql
            assert VALUE_COLUMNS[table_id] in sql
            assert "municipality_name" not in sql
            assert "ORDER BY municipality_code, year" in sql
            assert "LIMIT 6" in sql


def test_ibge_sidra_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.rstrip().count(";") == 1

    con = duckdb.connect()
    rows = con.execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(table_id, "sql") for table_id in TABLE_URLS]
    for name, _, path in rows:
        assert ";" not in path
        assert TABLE_URLS[name] in path
        assert "WHERE NC = '6'" in path
        assert f"TRY_CAST(V AS BIGINT) AS {VALUE_COLUMNS[name]}" in path
        # Parse/bind check without touching the network.
        con.execute(f"EXPLAIN SELECT * FROM ({path.replace(TABLE_URLS[name], '/dev/null')}) LIMIT 0")


def test_ibge_sidra_columns_hint_and_warnings() -> None:
    for table_id, table in _tables().items():
        assert set(table["columns_hint"]) == {
            "municipality_code", "municipality_name", "year", VALUE_COLUMNS[table_id],
        }
        warnings = "\n".join(table["warnings"]).casefold()
        assert "periodos/-6" in warnings
        assert "periodos/all" in warnings
        assert "%5b" in warnings
    population_warnings = "\n".join(_tables()["population_estimates_municipality"]["warnings"])
    assert "2022 and 2023" in population_warnings
    assert "apisidra" in population_warnings


def test_ibge_sidra_is_classified_as_emerging_national() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify)[1] == "emerging-national"
