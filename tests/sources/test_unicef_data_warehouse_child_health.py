from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry
from odd.source_coverage import load_plan, registry_sources, build_report


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unicef.data-warehouse.child-health"
NAMESPACE = "odd.unicef.latest"
API = "https://sdmx.data.unicef.org/ws/public/sdmxapi/rest/data"

TABLES = {
    "child_mortality": {
        "url": f"{API}/UNICEF,CME,1.0/.CME_MRY0T4+CME_MRY0+CME_MRM0+CME_TMY0T4+CME_SBR.?format=csv",
        "columns": [
            "REF_AREA", "INDICATOR", "SEX", "WEALTH_QUINTILE", "DATA_SOURCE", "COUNTRY_NOTES",
            "UNIT_MEASURE", "TIME_PERIOD", "OBS_VALUE", "REF_PERIOD", "LOWER_BOUND", "UPPER_BOUND",
            "OBS_STATUS",
        ],
        "order_by": ["OBS_VALUE DESC", "REF_AREA"],
        "limit": 7,
        "smoke": "NGA 116.8",
    },
    "immunization_coverage": {
        "url": f"{API}/UNICEF,IMMUNISATION,1.0/.IM_DTP1+IM_DTP3+IM_MCV1+IM_MCV2.?format=csv",
        "columns": [
            "REF_AREA", "INDICATOR", "VACCINE", "AGE", "UNIT_MULTIPLIER", "UNIT_MEASURE", "SOURCE_LINK",
            "SERIES_FOOTNOTE", "TIME_PERIOD", "OBS_VALUE", "SOWC_FLAG_A", "OBS_STATUS", "OBS_CONF",
            "DATA_SOURCE", "TIME_PERIOD_METHOD", "COVERAGE_TIME", "FREQ_COLL", "OBS_FOOTNOTE",
        ],
        "order_by": ["REF_AREA", "INDICATOR"],
        "limit": 10,
        "smoke": "NOR 97",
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


def test_unicef_declares_two_keyed_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["health", "demographics"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "data.unicef.org" in source["license_url"]
    for expected in ("CC BY 3.0 IGO", "UN IGME", "WUENIC"):
        assert expected in source["attribution"]
    assert source["release"]["latest"]["url"] == TABLES["child_mortality"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"


def test_unicef_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"read_csv_auto('{expected['url']}', header = true)" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]

        def _after_from(sql: str) -> str:
            return sql[sql.index("WHERE") :]

        def _select_list(sql: str) -> str:
            return sql[sql.index("SELECT") : sql.index("FROM")]

        assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
        assert _after_from(validation["direct_sql"]) == _after_from(validation["odd_sql"])
        assert f"ORDER BY {', '.join(expected['order_by'])}" in validation["odd_sql"]
        assert f"LIMIT {expected['limit']};" in validation["odd_sql"]


def test_unicef_child_mortality_validation_pins_headline_totals() -> None:
    odd_sql = _tables()["child_mortality"]["validations"][0]["odd_sql"]
    assert "SEX = '_T' AND WEALTH_QUINTILE = '_T'" in odd_sql
    assert "INDICATOR = 'CME_MRY0T4'" in odd_sql


def test_unicef_discovery_rows_read_keyed_series() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == len(TABLES) - 1
    assert discover_sql.count("'read_csv_auto' AS reader") == len(TABLES)
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert options == [{"header": True}] * len(TABLES)
    for table_id, expected in TABLES.items():
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['url']}' AS path" in discover_sql


def test_unicef_discover_sql_avoids_blocked_tokens() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_unicef_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == TABLES[table_id]["columns"]
        assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_unicef_warnings_cover_filters_and_smoke() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert "length(REF_AREA) = 3" in warnings
        assert TABLES[table_id]["smoke"] in warnings
    mortality = "\n".join(tables["child_mortality"]["warnings"])
    assert "SEX = '_T' AND WEALTH_QUINTILE = '_T'" in mortality
    assert "CME_TMY0T4 is a count" in mortality
    assert "zero-dose" in "\n".join(tables["immunization_coverage"]["warnings"])


def test_unicef_namespace_is_unique_and_classified_global() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = [source.get("discovery", {}).get("namespace") for source in registry["sources"]]
    assert namespaces.count(NAMESPACE) == 1

    plan = load_plan(Path("docs/source-coverage.yml"))
    assert plan.classify["unicef."] == "global"
    report = build_report(registry_sources(Path("registry/sources")), plan)
    assert SOURCE_ID not in report.unclassified
