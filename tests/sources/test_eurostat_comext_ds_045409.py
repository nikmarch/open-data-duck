from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.comext.ds-045409"
NAMESPACE = "odd.eurostat_comext.latest"
TABLE_REF = f"{NAMESPACE}.ds_045409"
SAMPLE_URL = (
    "https://ec.europa.eu/eurostat/api/comext/dissemination/sdmx/2.1/data/DS-045409/"
    "M.FR.US.27.1.VALUE_IN_EUROS?startPeriod=2024-01&endPeriod=2024-03&format=SDMX-CSV"
)
COLUMNS = {
    "dataflow": "VARCHAR",
    "last_updated": "VARCHAR",
    "freq": "VARCHAR",
    "reporter": "VARCHAR",
    "partner": "VARCHAR",
    "product": "VARCHAR",
    "flow": "VARCHAR",
    "indicators": "VARCHAR",
    "time_period": "VARCHAR",
    "obs_value": "DOUBLE",
}
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_comext_declares_bounded_sdmx_csv_facade() -> None:
    source = _load_source()
    table = source["tables"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    assert "DS-045409" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert len(source["tables"]) == 1
    assert table["id"] == "ds_045409"
    assert table["ref"] == TABLE_REF


def test_comext_validation_pair_matches() -> None:
    validation = _load_source()["tables"][0]["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["time_period"]
    assert validation["limit"] == 3
    assert f"read_csv_auto('{SAMPLE_URL}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for column, column_type in COLUMNS.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]

    def _select_list(sql: str) -> str:
        return sql[sql.index("SELECT") : sql.index("FROM")]

    assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])


def test_comext_discovery_row_types_codes_as_text() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert "'ds_045409' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{SAMPLE_URL}' AS path" in discover_sql
    assert discover_sql.count(";") == 1
    match = re.search(r"'(\{.*\})' AS reader_options", discover_sql)
    assert match is not None
    options = json.loads(match.group(1))
    assert options == {"header": True, "columns": COLUMNS}


def test_comext_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_comext_columns_hint_cover_facade_columns() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == list(COLUMNS)
    assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_comext_warnings_cover_filters_and_sample() -> None:
    table = _load_source()["tables"][0]
    for item in [*table["ask_for"], *table["warnings"]]:
        assert isinstance(item, str)
        assert len(item) > 20
    warnings = "\n".join(table["warnings"]).casefold()
    assert "startperiod/endperiod" in warnings
    assert "leading zeros" in warnings
    assert "fixed sample" in warnings
    assert "1222911016" in warnings


def test_comext_namespace_is_distinct_from_eurostat_dissemination() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
