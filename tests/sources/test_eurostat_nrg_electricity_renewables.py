from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.nrg.electricity-renewables"
NAMESPACE = "odd.eurostat_nrg.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
TABLES = {
    "electricity_production_monthly": {
        "url": (
            f"{API}/nrg_cb_pem/M.TOTAL+RA000+N9000.GWH.EU27_2020+DE+FR"
            "?startPeriod=2025-06&endPeriod=2025-06&format=SDMX-CSV"
        ),
        # nrg_cb_pem key order is freq.siec.unit.geo
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "siec": "VARCHAR",
            "unit": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "order_by": ["geo", "siec"],
        "limit": 9,
        "key_order": "freq.siec.unit.geo",
        "smoke": "DE 0.0 / 25373.096 / 36231.772",
    },
    "renewable_share": {
        "url": (
            f"{API}/nrg_ind_ren/A.REN+REN_ELC.PC.EU27_2020+DE+FR+SE"
            "?startPeriod=2024&endPeriod=2024&format=SDMX-CSV"
        ),
        # nrg_ind_ren key order is freq.nrg_bal.unit.geo
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "nrg_bal": "VARCHAR",
            "unit": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "order_by": ["geo", "nrg_bal"],
        "limit": 8,
        "key_order": "freq.nrg_bal.unit.geo",
        "smoke": "SE 62.846 / 88.143",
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


def test_nrg_declares_two_bounded_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["energy"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    assert "nrg_cb_pem" in source["attribution"]
    assert "nrg_ind_ren" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "1099/2008" in source["authority"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv-sample"
    assert source["release"]["latest"]["url"] == TABLES["electricity_production_monthly"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "sample"
        assert table["rows_estimate"] == TABLES[table_id]["limit"]


def test_nrg_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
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
        assert f"ORDER BY {order}" in validation["direct_sql"]
        assert f"ORDER BY {order}" in validation["odd_sql"]
        assert f"LIMIT {expected['limit']};" in validation["direct_sql"]
        assert f"LIMIT {expected['limit']};" in validation["odd_sql"]


def test_nrg_discovery_rows_type_codes_as_text() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 1
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert len(options) == 2
    for (table_id, expected), opts in zip(TABLES.items(), options):
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['url']}' AS path" in discover_sql
        assert opts == {"header": True, "columns": expected["columns"]}
        # The annual table sniffs TIME_PERIOD as BIGINT; both facades pin it to VARCHAR.
        assert opts["columns"]["time_period"] == "VARCHAR"
    assert discover_sql.count("'read_csv_auto' AS reader") == 2


def test_nrg_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_nrg_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == list(TABLES[table_id]["columns"])
        assert all(isinstance(value, str) and value for value in columns_hint.values())
    hints = _tables()
    siec_hint = hints["electricity_production_monthly"]["columns_hint"]["siec"]
    for code in ("TOTAL", "N9000", "RA000", "RA100", "RA300", "RA400"):
        assert code in siec_hint
    nrg_bal_hint = hints["renewable_share"]["columns_hint"]["nrg_bal"]
    for code in ("REN", "REN_ELC", "REN_HEAT_CL", "REN_TRA"):
        assert code in nrg_bal_hint


def test_nrg_warnings_cover_key_order_codes_and_sample() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert TABLES[table_id]["key_order"] in warnings
        assert "INVALID_QUERY_NB_FILTERS" in warnings
        assert "INVALID_QUERY_DIMENSION_VALUE" in warnings
        assert "EXTRACTION_TOO_BIG" in warnings
        assert "fixed sample" in warnings
        assert TABLES[table_id]["smoke"] in warnings
    monthly = "\n".join(tables["electricity_production_monthly"]["warnings"])
    assert "Never sum across hierarchy levels" in monthly
    assert "net production" in monthly
    share = "\n".join(tables["renewable_share"]["warnings"])
    assert "Renewable Energy Directive" in share
    assert "nrg_cb_pem" in share
    assert "never average or sum" in share


def test_nrg_namespace_is_distinct_from_other_eurostat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert namespaces["eurostat.hicp"] == "odd.eurostat_hicp.latest"
    # eurostat.nrg.energy-prices adds its tables to the same namespace.
    assert {sid for sid, ns in namespaces.items() if ns == NAMESPACE} == {SOURCE_ID, "eurostat.nrg.energy-prices"}
