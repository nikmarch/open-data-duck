from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.crime"
NAMESPACE = "odd.eurostat_crime.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
TABLES = {
    "crime_regional": {
        "url": (
            f"{API}/crim_gen_reg/A.NR+P_HTHAB.ICCS0101.DE300+ES300+FR101+ITI43"
            "?startPeriod=2023&endPeriod=2023&format=SDMX-CSV"
        ),
        # crim_gen_reg key order is freq.unit.iccs.geo
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "unit": "VARCHAR",
            "iccs": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "order_by": ["geo", "unit"],
        "smoke": "Berlin 45 / 1.24",
    },
    "offences_by_category": {
        "url": (
            f"{API}/crim_off_cat/A.ICCS0101+ICCS0401.NR.DE+FR+IT+ES"
            "?startPeriod=2023&endPeriod=2023&format=SDMX-CSV"
        ),
        # crim_off_cat key order is freq.iccs.unit.geo
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "iccs": "VARCHAR",
            "unit": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "order_by": ["geo", "iccs"],
        "smoke": "DE 661",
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


def test_crime_declares_two_bounded_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    assert "crim_gen_reg" in source["attribution"]
    assert "crim_off_cat" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv-sample"
    assert source["release"]["latest"]["url"] == TABLES["crime_regional"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"


def test_crime_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == 8
        assert f"read_csv_auto('{expected['url']}'" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        columns_literal = ", ".join(f"'{c}': '{t}'" for c, t in expected["columns"].items())
        assert f"columns = {{{columns_literal}}}" in validation["direct_sql"]

        def _select_list(sql: str) -> str:
            return sql[sql.index("SELECT") : sql.index("FROM")]

        assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
        order = ", ".join(expected["order_by"])
        assert f"ORDER BY {order}" in validation["direct_sql"]
        assert f"ORDER BY {order}" in validation["odd_sql"]


def test_crime_discovery_rows_type_codes_as_text() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 1
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert len(options) == 2
    for (table_id, expected), opts in zip(TABLES.items(), options):
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['url']}' AS path" in discover_sql
        assert opts == {"header": True, "columns": expected["columns"]}
    assert discover_sql.count("'read_csv_auto' AS reader") == 2


def test_crime_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_crime_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == list(TABLES[table_id]["columns"])
        assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_crime_warnings_cover_key_order_units_and_sample() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert "P_HTHAB" in warnings
        assert "never sum" in warnings
        assert "INVALID_QUERY_DIMENSION_VALUE" in warnings
        assert "fixed sample" in warnings
        assert TABLES[table_id]["smoke"] in warnings
    assert "freq.unit.iccs.geo" in "\n".join(tables["crime_regional"]["warnings"])
    assert "freq.iccs.unit.geo" in "\n".join(tables["offences_by_category"]["warnings"])


def test_crime_namespace_is_distinct_from_other_eurostat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert namespaces["eurostat.its"] == "odd.eurostat_its.latest"
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
