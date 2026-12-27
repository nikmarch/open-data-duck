from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.usdot.international-air-traffic"
NAMESPACE = "odd.usdot_aviation.latest"
TABLE_REF = f"{NAMESPACE}.international_air_traffic"
SELECTED_COLUMNS = [
    "data_dte",
    "year",
    "month",
    "usg_apt_id",
    "usg_apt",
    "usg_wac",
    "fg_apt_id",
    "fg_apt",
    "fg_wac",
    "airlineid",
    "carrier",
    "carriergroup",
    "type",
    "scheduled",
    "charter",
    "total",
    "primary_key",
]
API_TEMPLATE = (
    "https://data.transportation.gov/resource/udzf-9fvh.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where={where}&$order=primary_key"
)
DIRECT_SAMPLE_URL = (
    "https://data.transportation.gov/resource/udzf-9fvh.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=year=2024%20AND%20month=7"
    "&$order=primary_key&$limit=50000"
)
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_usdot_international_air_traffic_declares_socrata_facade() -> None:
    source = _load_source()
    table = source["tables"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "udzf-9fvh" in source["attribution"]
    assert "public domain" in source["attribution"].casefold()
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.transportation.gov/resource/udzf-9fvh.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert len(source["tables"]) == 1
    assert table["id"] == "international_air_traffic"
    assert table["ref"] == TABLE_REF


def test_usdot_international_air_traffic_validation_pair_matches() -> None:
    table = _load_source()["tables"][0]
    validation = table["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["row_count"]
    assert validation["limit"] == 1
    assert f"'{DIRECT_SAMPLE_URL}'" in validation["direct_sql"]
    assert "header = true" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}\nWHERE year = 2024\n  AND month = 7;" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]

    def _select_list(sql: str) -> str:
        return sql[sql.index("SELECT") : sql.index("FROM")]

    assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
    for fragment in [
        "count(*) AS row_count",
        "count(DISTINCT primary_key) AS distinct_keys",
        "FILTER (WHERE type = 'Passengers') AS passengers_total",
        "FILTER (WHERE type = 'Freight') AS freight_tons_total",
    ]:
        assert fragment in validation["direct_sql"]


def test_usdot_international_air_traffic_discovery_row_shape() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert "'international_air_traffic' AS name" in discover_sql
    assert "'open_data_api_query' AS reader" in discover_sql
    assert f"'{API_TEMPLATE}' AS path" in discover_sql
    assert discover_sql.count(";") == 1


def test_usdot_international_air_traffic_api_block_requires_year() -> None:
    table = _load_source()["tables"][0]
    api = table["api"]

    assert api["dialect"] == "socrata"
    assert api["path"] == API_TEMPLATE
    assert api["filters"]["year"] == {"type": "integer", "required": True}
    assert api["filters"]["month"] == {"type": "integer"}
    assert [name for name, spec in api["filters"].items() if spec.get("required")] == ["year"]
    assert list(api["columns"]) == SELECTED_COLUMNS
    assert {name for name, kind in api["columns"].items() if kind == "BIGINT"} == {"year", "month"}
    assert table["pushed_filter"]["narrow"].startswith(table["pushed_filter"]["wide"])


def test_usdot_international_air_traffic_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so the URL must not contain blocked keywords."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_usdot_international_air_traffic_columns_hint_cover_selected_columns() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert all(isinstance(value, str) and value for value in columns_hint.values())
    assert "tons" in columns_hint["total"]


def test_usdot_international_air_traffic_warnings_cover_measure_units_and_sample() -> None:
    table = _load_source()["tables"][0]
    for item in [*table["ask_for"], *table["warnings"]]:
        assert isinstance(item, str)
        assert len(item) > 20
    warnings = "\n".join(table["warnings"]).casefold()
    assert "filter or group by type" in warnings
    assert "tons of freight excluding mail" in warnings
    assert "not origin-destination" in warnings
    assert "filters sent to the api" in warnings
    assert "refuses to run without a year filter" in warnings
    assert "parameterized socrata paging" not in warnings
    assert "row_count=11451" in warnings
    assert any("measure type" in item for item in table["ask_for"])


def test_usdot_international_air_traffic_owns_namespace_without_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source.get("tables", [])
    ]
    assert refs == [TABLE_REF]
