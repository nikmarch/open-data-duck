from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.hicp"
NAMESPACE = "odd.eurostat_hicp.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
PERIOD_WINDOW = "?startPeriod={time_period:min}&endPeriod={time_period:max}&format=SDMX-CSV"
TABLES = {
    "hicp_monthly": {
        # prc_hicp_minr key order is freq.unit.coicop18.geo
        "template": f"{API}/prc_hicp_minr/M.{{unit}}.{{coicop18}}.{{geo}}{PERIOD_WINDOW}",
        "filters": {
            "unit": {"type": "text", "required": True},
            "coicop18": {"type": "text", "default": "TOTAL"},
            "geo": {"type": "text", "default": ""},
            "time_period": {"type": "period"},
        },
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "unit": "VARCHAR",
            "coicop18": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "validation_url": f"{API}/prc_hicp_minr/M.RCH_A+I15.TOTAL.EA+EU+DE+FR+IT?startPeriod=2025-12&endPeriod=2025-12&format=SDMX-CSV",
        "validation_where": ["unit IN ('RCH_A', 'I15')", "coicop18 = 'TOTAL'", "geo IN ('EA', 'EU', 'DE', 'FR', 'IT')", "time_period = '2025-12'"],
        "order_by": ["geo", "unit"],
        "limit": 10,
        "key_order": "freq.unit.coicop18.geo",
        "smoke": "EA 2.0, EU 2.3",
    },
    "hicp_item_weights": {
        # prc_hicp_inw key order is freq.coicop.geo
        "template": f"{API}/prc_hicp_inw/A.{{coicop}}.{{geo}}{PERIOD_WINDOW}",
        "filters": {
            "coicop": {"type": "text", "default": ""},
            "geo": {"type": "text", "default": ""},
            "time_period": {"type": "period"},
        },
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "coicop": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "validation_url": f"{API}/prc_hicp_inw/A.CP01+CP04+CP07.DE+FR+IT?startPeriod=2025&endPeriod=2025&format=SDMX-CSV",
        "validation_where": ["coicop IN ('CP01', 'CP04', 'CP07')", "geo IN ('DE', 'FR', 'IT')", "time_period = '2025'"],
        "order_by": ["geo", "coicop"],
        "limit": 9,
        "key_order": "freq.coicop.geo",
        "smoke": "DE 130.88 / 163.99 / 171.39",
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


def test_hicp_declares_two_sdmx_api_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["economy-labor"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    assert "prc_hicp_minr" in source["attribution"]
    assert "prc_hicp_inw" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"]["method"] == "sdmx-rest-api"
    assert source["release"]["latest"]["url"] == API
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "upstream-reported"
        assert table["rows_estimate"] > 100_000


def test_hicp_api_contract_builds_the_sdmx_key_from_where() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        api = table["api"]
        assert api["dialect"] == "sdmx"
        assert api["path"] == expected["template"]
        assert api["filters"] == expected["filters"]
        # SDMX-CSV headers carry provider labels, so the facade schema is declared and positional.
        assert api["columns"] == expected["columns"]
        assert "{where}" not in api["path"]
        for column in expected["filters"]:
            assert column in expected["columns"]
        assert "pushed_filter" in table
        for variant in ("wide", "narrow"):
            where = table["pushed_filter"][variant]
            for column, spec in expected["filters"].items():
                if spec.get("required"):
                    assert re.search(rf"\b{column} = '", where)
            assert "time_period" in where
        assert "BETWEEN" in table["pushed_filter"]["wide"]
        assert "time_period = '" in table["pushed_filter"]["narrow"]


def test_hicp_monthly_requires_unit_and_weights_do_not() -> None:
    tables = _tables()
    monthly = tables["hicp_monthly"]["api"]["filters"]
    weights = tables["hicp_item_weights"]["api"]["filters"]
    assert monthly["unit"]["required"] is True
    assert monthly["coicop18"]["default"] == "TOTAL"
    assert not any(spec.get("required") for spec in weights.values())
    # Every positional key slot without a required filter renders a wildcard or fixed default.
    for spec in (monthly["geo"], weights["coicop"], weights["geo"]):
        assert spec["default"] == ""


def test_hicp_targets_ecoicop_2018_dataset_not_frozen_v1() -> None:
    templates = [expected["template"] for expected in TABLES.values()]
    discover_sql = _load_source()["discovery"]["discover_sql"]
    for frozen in ("prc_hicp_manr", "prc_hicp_midx"):
        assert all(frozen not in template for template in templates)
        assert frozen not in discover_sql
    assert "prc_hicp_minr" in TABLES["hicp_monthly"]["template"]


def test_hicp_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"read_csv_auto('{expected['validation_url']}'" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        # The facade side selects the same key through WHERE that the direct side hard-codes in the URL.
        for predicate in expected["validation_where"]:
            assert predicate in validation["odd_sql"]
        columns_literal = ", ".join(f"'{c}': '{t}'" for c, t in expected["columns"].items())
        assert f"columns = {{{columns_literal}}}" in validation["direct_sql"]

        def _select_list(sql: str) -> str:
            return sql[sql.index("SELECT") : sql.index("FROM")]

        assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
        order = ", ".join(expected["order_by"])
        assert f"ORDER BY {order}" in validation["direct_sql"]
        assert f"ORDER BY {order}" in validation["odd_sql"]


def test_hicp_discovery_rows_use_the_api_reader() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 1
    assert discover_sql.count("'open_data_api_query' AS reader") == 2
    assert "reader_options" not in discover_sql
    for table_id, expected in TABLES.items():
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['template']}' AS path" in discover_sql


def test_hicp_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_hicp_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == list(TABLES[table_id]["columns"])
        assert all(isinstance(value, str) and value for value in columns_hint.values())
        for column in TABLES[table_id]["filters"]:
            assert "API" in columns_hint[column]


def test_hicp_warnings_cover_key_order_pushed_columns_and_sample() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert TABLES[table_id]["key_order"] in warnings
        assert "INVALID_QUERY_DIMENSION_VALUE" in warnings
        assert "EXTRACTION_TOO_BIG" in warnings
        assert "Filters sent to the API" in warnings
        assert "startPeriod/endPeriod" in warnings
        assert "fixed sample" not in warnings
        assert TABLES[table_id]["smoke"] in warnings
    monthly = "\n".join(tables["hicp_monthly"]["warnings"])
    assert "never average or sum" in monthly
    assert "prc_hicp_manr" in monthly
    assert "force_download" not in monthly
    assert "downloaded whole" in monthly
    assert "without a unit filter fails" in monthly
    assert "ECOICOP 2018" in "\n".join(tables["hicp_item_weights"]["warnings"])


def test_hicp_namespace_is_distinct_from_other_eurostat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert namespaces["eurostat.crime"] == "odd.eurostat_crime.latest"
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
