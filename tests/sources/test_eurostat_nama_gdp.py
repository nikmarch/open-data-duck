from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.nama.gdp"
NAMESPACE = "odd.eurostat_gdp.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
_TAIL = ["geo", "time_period", "obs_value", "obs_flag", "conf_status"]


def _columns(dimensions: list[str]) -> dict[str, str]:
    names = ["dataflow", "last_updated", *dimensions, *_TAIL]
    return {name: "DOUBLE" if name == "obs_value" else "VARCHAR" for name in names}


TABLES = {
    "gdp_quarterly": {
        "url": (
            f"{API}/namq_10_gdp/Q.CLV_PCH_PRE+CLV_PCH_SM.SCA.B1GQ.EA21+EU27_2020+DE+FR+IT"
            "?startPeriod=2026-Q3&endPeriod=2026-Q3&format=SDMX-CSV"
        ),
        "key_order": "freq.unit.s_adj.na_item.geo",
        "columns": _columns(["freq", "unit", "s_adj", "na_item"]),
        "order_by": ["geo", "unit"],
        "limit": 10,
        "smoke": "EA21 0.4 / 1.3",
    },
    "gdp_annual": {
        "url": (
            f"{API}/nama_10_gdp/A.CP_MEUR.B1GQ.EU27_2020+DE+FR+IT+ES+PL"
            "?startPeriod=2025&endPeriod=2025&format=SDMX-CSV"
        ),
        "key_order": "freq.unit.na_item.geo",
        "columns": _columns(["freq", "unit", "na_item"]),
        "order_by": ["geo"],
        "limit": 6,
        "smoke": "EU27_2020 18885192.6",
    },
    "gdp_nuts3": {
        "url": (
            f"{API}/nama_10r_3gdp/A.MIO_EUR+EUR_HAB.DE300+ES300+FR101+ITI43+PL911"
            "?startPeriod=2023&endPeriod=2023&format=SDMX-CSV"
        ),
        "key_order": "freq.unit.geo",
        "columns": _columns(["freq", "unit"]),
        "order_by": ["geo", "unit"],
        "limit": 10,
        "smoke": "Paris 264481.2 / 125300",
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


def test_gdp_declares_three_bounded_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["economy-labor"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    for code in ("namq_10_gdp", "nama_10_gdp", "nama_10r_3gdp", "CC BY 4.0"):
        assert code in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv-sample"
    assert source["release"]["latest"]["url"] == TABLES["gdp_quarterly"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"


def test_gdp_validation_pairs_match() -> None:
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


def test_gdp_discovery_rows_type_codes_as_text() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 2
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert len(options) == 3
    for (table_id, expected), opts in zip(TABLES.items(), options):
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['url']}' AS path" in discover_sql
        assert opts == {"header": True, "columns": expected["columns"]}
    assert discover_sql.count("'read_csv_auto' AS reader") == 3


def test_gdp_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_gdp_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == list(TABLES[table_id]["columns"])
        assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_gdp_warnings_cover_key_order_units_and_sample() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert expected["key_order"] in warnings
        assert "Always filter unit" in warnings
        assert "INVALID_QUERY_DIMENSION_VALUE" in warnings
        assert "fixed sample" in warnings
        assert expected["smoke"] in warnings


def test_gdp_namespace_is_distinct_from_other_eurostat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert namespaces["eurostat.crime"] == "odd.eurostat_crime.latest"
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
