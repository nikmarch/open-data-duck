from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.prc-hpi.house-prices"
NAMESPACE = "odd.eurostat_hpi.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"


def _columns(dimension: str) -> dict[str, str]:
    # Eurostat prc_hpi_* key order is freq.<dimension>.unit.geo
    return {
        "dataflow": "VARCHAR",
        "last_updated": "VARCHAR",
        "freq": "VARCHAR",
        dimension: "VARCHAR",
        "unit": "VARCHAR",
        "geo": "VARCHAR",
        "time_period": "VARCHAR",
        "obs_value": "DOUBLE",
        "obs_flag": "VARCHAR",
        "conf_status": "VARCHAR",
    }


TABLES = {
    "house_price_index_quarterly": {
        "dataset": "prc_hpi_q",
        "columns": _columns("purchase"),
        "direct_url": (
            f"{API}/prc_hpi_q/Q.TOTAL.RCH_A.DE+FR+IT+ES+NL+PL+EU27_2020"
            "?format=SDMX-CSV&startPeriod=2026-Q1&endPeriod=2026-Q1"
        ),
        "order_by": ["geo"],
        "limit": 7,
        "smoke": "EU27_2020 5.1",
    },
    "house_price_index_annual": {
        "dataset": "prc_hpi_a",
        "columns": _columns("purchase"),
        "direct_url": (
            f"{API}/prc_hpi_a/A.TOTAL.RCH_A_AVG.DE+FR+IT+ES+NL+PL+EU27_2020"
            "?format=SDMX-CSV&startPeriod=2025&endPeriod=2025"
        ),
        "order_by": ["geo"],
        "limit": 7,
        "smoke": "EU27_2020 5.5",
    },
    "house_sales_annual": {
        "dataset": "prc_hpi_hsna",
        "columns": _columns("purchase"),
        "direct_url": f"{API}/prc_hpi_hsna/A.TOTAL.NR.?format=SDMX-CSV&startPeriod=2024&endPeriod=2024",
        "order_by": ["geo"],
        "limit": 14,
        "smoke": "FR 920238",
    },
    "owner_occupied_housing_quarterly": {
        "dataset": "prc_hpi_ooq",
        "columns": _columns("expend"),
        "direct_url": (
            f"{API}/prc_hpi_ooq/Q.TOTAL+DW_ACQ.RCH_A.DE+FR+EU27_2020"
            "?format=SDMX-CSV&startPeriod=2026-Q1&endPeriod=2026-Q1"
        ),
        "order_by": ["geo", "expend"],
        "limit": 6,
        "smoke": "EU27_2020 TOTAL 3.9",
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


def _dataset_url(table_id: str) -> str:
    return f"{API}/{TABLES[table_id]['dataset']}?format=SDMX-CSV"


def test_hpi_declares_four_whole_dataset_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["property-housing"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    assert "CC BY 4.0" in source["attribution"]
    for expected in TABLES.values():
        assert expected["dataset"] in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv"
    assert source["release"]["latest"]["url"] == _dataset_url("house_price_index_quarterly")
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert TABLES[table_id]["dataset"] in table["description"]


def test_hpi_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"read_csv_auto('{expected['direct_url']}'" in validation["direct_sql"]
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
        assert f"LIMIT {expected['limit']};" in validation["direct_sql"]
        assert f"LIMIT {expected['limit']};" in validation["odd_sql"]
        # the facade reads the whole dataset, so the ODD side must filter unit itself
        assert "unit = '" in validation["odd_sql"]


def test_hpi_house_sales_direct_read_uses_wildcard_geo_key() -> None:
    url = TABLES["house_sales_annual"]["direct_url"]
    key = url.split("/prc_hpi_hsna/")[1].split("?")[0]
    assert key == "A.TOTAL.NR."
    assert "+" not in key


def test_hpi_discovery_rows_read_whole_datasets_with_typed_columns() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == len(TABLES) - 1
    assert discover_sql.count("'read_csv_auto' AS reader") == len(TABLES)
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert len(options) == len(TABLES)
    for (table_id, expected), opts in zip(TABLES.items(), options):
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{_dataset_url(table_id)}' AS path" in discover_sql
        assert opts == {"header": True, "columns": expected["columns"]}


def test_hpi_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_hpi_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == list(TABLES[table_id]["columns"])
        assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_hpi_warnings_cover_units_coverage_and_smoke() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert "filter" in warnings and "unit" in warnings
        assert TABLES[table_id]["smoke"] in warnings
    assert "2015=100" in "\n".join(tables["house_price_index_quarterly"]["warnings"])
    assert "DE, IT and ES" in "\n".join(tables["house_sales_annual"]["warnings"])
    assert "HTTP 400" in "\n".join(tables["house_sales_annual"]["warnings"])
    assert "not a house price index" in "\n".join(tables["owner_occupied_housing_quarterly"]["warnings"])


def test_hpi_namespace_is_distinct_from_other_eurostat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert namespaces["eurostat.crime"] == "odd.eurostat_crime.latest"
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
