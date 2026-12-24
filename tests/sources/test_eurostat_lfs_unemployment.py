from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.lfs.unemployment"
NAMESPACE = "odd.eurostat_unemployment.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
_TAIL = ["geo", "time_period", "obs_value", "obs_flag", "conf_status"]


def _columns(dimensions: list[str]) -> dict[str, str]:
    names = ["dataflow", "last_updated", *dimensions, *_TAIL]
    return {name: "DOUBLE" if name == "obs_value" else "VARCHAR" for name in names}


TABLES = {
    "unemployment_monthly": {
        "url": (
            f"{API}/une_rt_m/M.SA.TOTAL+Y_LT25.PC_ACT.T.EA21+EU27_2020+DE+FR+ES"
            "?startPeriod=2026-10&endPeriod=2026-10&format=SDMX-CSV"
        ),
        "key_order": "freq.s_adj.age.unit.sex.geo",
        "columns": _columns(["freq", "s_adj", "age", "unit", "sex"]),
        "order_by": ["geo", "age"],
        "limit": 10,
        "smoke": "EA21 6.6 / 15.7",
    },
    "unemployment_regional": {
        "url": (
            f"{API}/lfst_r_lfu3rt/A.TOTAL.T.Y15-74.PC.DE30+ES30+FR10+ITI4+PL91"
            "?startPeriod=2025&endPeriod=2025&format=SDMX-CSV"
        ),
        "key_order": "freq.isced11.sex.age.unit.geo",
        "columns": _columns(["freq", "isced11", "sex", "age", "unit"]),
        "order_by": ["geo"],
        "limit": 5,
        "smoke": "DE30 Berlin 6.5",
    },
}
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _load_source()["tables"]}


def test_unemployment_declares_two_bounded_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["economy-labor"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    for code in ("une_rt_m", "lfst_r_lfu3rt", "CC BY 4.0"):
        assert code in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv-sample"
    assert source["release"]["latest"]["url"] == TABLES["unemployment_monthly"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"


def test_unemployment_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"read_csv_auto('{expected['url']}'" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        columns_literal = ", ".join(f"'{c}': '{t}'" for c, t in expected["columns"].items())
        assert f"columns = {{{columns_literal}}}" in validation["direct_sql"]

        def _select_list(sql: str) -> str:
            return sql[sql.index("SELECT") : sql.index("FROM")]

        assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
        order = ", ".join(expected["order_by"])
        assert f"ORDER BY {order}\nLIMIT {expected['limit']};" in validation["direct_sql"]
        assert f"ORDER BY {order}\nLIMIT {expected['limit']};" in validation["odd_sql"]


def test_unemployment_discovery_rows_type_codes_as_text() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 1
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert len(options) == 2
    for (table_id, expected), opts in zip(TABLES.items(), options):
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['url']}' AS path" in discover_sql
        assert opts == {"header": True, "columns": expected["columns"]}
        # sex sniffs as BOOLEAN (T/F) unless typed explicitly.
        assert opts["columns"]["sex"] == "VARCHAR"
    assert discover_sql.count("'read_csv_auto' AS reader") == 2


def test_unemployment_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_unemployment_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == list(TABLES[table_id]["columns"])
        assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_unemployment_warnings_cover_key_order_and_sample() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert expected["key_order"] in warnings
        assert "INVALID_QUERY_DIMENSION_VALUE" in warnings
        assert "BOOLEAN" in warnings
        assert "fixed sample" in warnings
        assert expected["smoke"] in warnings


def test_unemployment_namespace_is_distinct_from_other_eurostat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
