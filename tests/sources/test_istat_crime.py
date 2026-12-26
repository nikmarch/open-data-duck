from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "istat.crime"
NAMESPACE = "odd.istat_crime.latest"
SDMX_BASE = "https://esploradati.istat.it/SDMXWS/rest/data/IT1,73_67_DF_DCCV_DELITTIPS_"
REGION_KEY = (
    "IT+ITC+ITC1+ITC2+ITC3+ITC4+ITD+ITD1+ITD2+ITD3+ITD4+ITD5+ITDA"
    "+ITE+ITE1+ITE2+ITE3+ITE4+ITF+ITF1+ITF2+ITF3+ITF4+ITF5+ITF6+ITG+ITG1+ITG2"
)
TABLES = {
    "reported_crimes": (SDMX_BASE + "1,1.0/A." + REGION_KEY + ".CRIMEN...?format=csv", "BIGINT", 18),
    "crime_rates": (SDMX_BASE + "9,1.0/A." + REGION_KEY + ".CRIMET...?format=csv", "DOUBLE", 18),
    "crime_rate_big_municipalities": (SDMX_BASE + "8,1.0/all?format=csv", "DOUBLE", 9),
}
SDMX_CSV_COLUMNS = [
    "DATAFLOW", "FREQ", "REF_AREA", "DATA_TYPE", "TYPE_CRIME", "Y_KNOWN_OFFENDER_IDEN",
    "REFERENCE_PERIOD_CRIME", "TIME_PERIOD", "OBS_VALUE", "OBS_STATUS", "NOTE_DS", "NOTE_REF_AREA",
    "NOTE_DATA_TYPE", "NOTE_TYPE_CRIME", "NOTE_Y_KNOWN_OFFENDER_IDEN", "NOTE_REFERENCE_PERIOD_CRIME",
    "NOTE_TIME_PERIOD", "BASE_PER", "UNIT_MEAS", "UNIT_MULT",
]
SELECTED_COLUMNS = "REF_AREA, TYPE_CRIME, TIME_PERIOD, OBS_VALUE"
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _expected_columns(obs_value_type: str) -> dict[str, str]:
    columns = {column: "VARCHAR" for column in SDMX_CSV_COLUMNS}
    columns["Y_KNOWN_OFFENDER_IDEN"] = "BIGINT"
    columns["TIME_PERIOD"] = "BIGINT"
    columns["OBS_VALUE"] = obs_value_type
    return columns


def _discovery_rows(discover_sql: str) -> dict[str, tuple[str, dict]]:
    rows = {}
    for statement in discover_sql.split("UNION ALL"):
        name = re.search(r"'([a-z_]+)' AS name", statement).group(1)
        path = re.search(r"'([^']+)' AS path", statement).group(1)
        options = re.search(r"'(\{.*\})' AS reader_options", statement, re.S).group(1)
        rows[name] = (path, json.loads(options))
    return rows


def test_istat_crime_declares_cc_by_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.istat.it/en/legal-notice/"
    assert "Istat" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "73_67_DF_DCCV_DELITTIPS_1" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == TABLES["reported_crimes"][0]
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_istat_crime_discovery_pins_ref_area_varchar_with_full_sdmx_schema() -> None:
    source = _load_source()
    rows = _discovery_rows(source["discovery"]["discover_sql"])
    assert list(rows) == list(TABLES)
    for table_id, (url, obs_value_type, _limit) in TABLES.items():
        path, options = rows[table_id]
        assert path == url
        assert options == {"header": True, "columns": _expected_columns(obs_value_type)}
        # Municipality codes such as 015146 carry a leading zero; the sniffer would type them BIGINT.
        assert options["columns"]["REF_AREA"] == "VARCHAR"
        assert "read_csv' AS reader" in source["discovery"]["discover_sql"]


def test_istat_crime_tables_have_matching_validation_pairs() -> None:
    source = _load_source()
    for table in source["tables"]:
        url, obs_value_type, limit = TABLES[table["id"]]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["ask_for"]
        assert not any("force_download" in warning for warning in table["warnings"])
        assert any("Smoke sample on 2026-12-19" in warning for warning in table["warnings"])
        assert any("hierarchical" in warning for warning in table["warnings"])
        for column in SDMX_CSV_COLUMNS[:10]:
            assert column in table["columns_hint"], (table["id"], column)
        assert obs_value_type in table["columns_hint"]["OBS_VALUE"]

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == limit
        assert f"read_csv('{url}', header = true, columns = {{" in validation["direct_sql"]
        assert f"'REF_AREA': 'VARCHAR'" in validation["direct_sql"]
        assert f"'OBS_VALUE': '{obs_value_type}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert _load_source()["discovery"]["force_download"] is True
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT {SELECTED_COLUMNS}" in sql
        assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_istat_crime_warns_about_mixed_geography_and_rates() -> None:
    tables = {table["id"]: table for table in _load_source()["tables"]}
    counts = tables["reported_crimes"]["warnings"]
    assert any("double counts" in warning and "length(REF_AREA) = 4" in warning for warning in counts)
    assert any("ITTER107" in warning and "NUTS 2021" in warning for warning in counts)
    assert any("106 provinces" in warning and "URL length" in warning for warning in counts)
    for table_id in ("crime_rates", "crime_rate_big_municipalities"):
        warnings = tables[table_id]["warnings"]
        assert any("per 100,000" in warning and "cannot be summed" in warning for warning in warnings)
        assert "'0'" in tables[table_id]["columns_hint"]["OBS_STATUS"]
    assert any("leading zero" in warning for warning in tables["crime_rate_big_municipalities"]["warnings"])


def test_istat_crime_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count(" AS reader_options") == 3
