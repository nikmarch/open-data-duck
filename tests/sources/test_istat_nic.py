from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "istat.nic"
NAMESPACE = "odd.istat_nic.latest"
DATAFLOW = "167_745_DF_DCSP_NIC1B2025_1"
URL = (
    "https://esploradati.istat.it/SDMXWS/rest/data/IT1,"
    + DATAFLOW
    + ",1.0/M....?format=csv&startPeriod=2026-01"
)
SDMX_CSV_COLUMNS = [
    "DATAFLOW", "FREQ", "REF_AREA", "DATA_TYPE", "MEASURE", "ECOICOP_2", "TIME_PERIOD", "OBS_VALUE",
    "OBS_STATUS", "NOTE_DS", "NOTE_REF_AREA", "NOTE_DATA_TYPE", "NOTE_MEASURE", "NOTE_ECOICOP_2",
    "NOTE_TIME_PERIOD", "BASE_PER", "UNIT_MEAS", "UNIT_MULT",
]
SELECTED_COLUMNS = "REF_AREA, MEASURE, TIME_PERIOD, OBS_VALUE"
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _expected_columns() -> dict[str, str]:
    columns = {column: "VARCHAR" for column in SDMX_CSV_COLUMNS}
    columns["OBS_VALUE"] = "DOUBLE"
    return columns


def _discovery_row(discover_sql: str) -> tuple[str, str, dict]:
    name = re.search(r"'([a-z_]+)' AS name", discover_sql).group(1)
    path = re.search(r"'([^']+)' AS path", discover_sql).group(1)
    options = re.search(r"'(\{.*\})' AS reader_options", discover_sql, re.S).group(1)
    return name, path, json.loads(options)


def test_istat_nic_declares_cc_by_sdmx_csv_facade() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.istat.it/en/legal-notice/"
    assert "Istat" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert DATAFLOW in source["attribution"]
    assert "NIC" in source["name"] and "base 2025" in source["name"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == URL
    assert [table["id"] for table in source["tables"]] == ["nic_monthly"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_istat_nic_does_not_collide_with_other_istat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    istat_sources = [source for source in registry["sources"] if source["id"].startswith("istat.")]
    assert {source["id"] for source in istat_sources} >= {"istat.crime", "istat.regional_trade", SOURCE_ID}
    namespaces = {source["discovery"]["namespace"] for source in istat_sources}
    assert NAMESPACE in namespaces
    refs = [table["ref"] for source in istat_sources for table in source["tables"]]
    assert len(refs) == len(set(refs))


def test_istat_nic_discovery_pins_codes_varchar_with_full_sdmx_schema() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    name, path, options = _discovery_row(discover_sql)
    assert name == "nic_monthly"
    assert path == URL
    assert "startPeriod=2026-01" in path
    assert options == {"header": True, "columns": _expected_columns()}
    # DATA_TYPE ('85') and MEASURE ('4', '6', '7') are codes; the sniffer would type them BIGINT.
    for code_column in ("REF_AREA", "DATA_TYPE", "MEASURE", "ECOICOP_2", "TIME_PERIOD"):
        assert options["columns"][code_column] == "VARCHAR"
    assert "read_csv' AS reader" in discover_sql


def test_istat_nic_table_has_matching_validation_pair() -> None:
    source = _load_source()
    (table,) = source["tables"]
    assert table["ref"] == f"{NAMESPACE}.nic_monthly"
    assert table["ask_for"]
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_basis"] == "full"
    assert not any("force_download" in warning for warning in table["warnings"])
    assert any("Smoke sample on 2026-12-22" in warning for warning in table["warnings"])
    for column in SDMX_CSV_COLUMNS[:10]:
        assert column in table["columns_hint"], column
    assert "DOUBLE" in table["columns_hint"]["OBS_VALUE"]
    assert "NULL" in table["columns_hint"]["OBS_VALUE"]
    assert "'g'" in table["columns_hint"]["OBS_STATUS"]

    (validation,) = table["validations"]
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["limit"] == 10
    assert validation["order_by"] == ["REF_AREA", "MEASURE"]
    assert f"read_csv('{URL}', header = true, columns = {{" in validation["direct_sql"]
    assert "'MEASURE': 'VARCHAR'" in validation["direct_sql"]
    assert "'OBS_VALUE': 'DOUBLE'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert _load_source()["discovery"]["force_download"] is True
    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert f"SELECT {SELECTED_COLUMNS}" in sql
        assert "MEASURE IN ('4', '7')" in sql
    assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_istat_nic_warns_about_measures_geography_and_base_change() -> None:
    (table,) = _load_source()["tables"]
    warnings = table["warnings"]
    assert any("share OBS_VALUE" in warning and "always filter MEASURE" in warning for warning in warnings)
    assert any("length(REF_AREA) = 4" in warning and "length(REF_AREA) = 5" in warning for warning in warnings)
    assert any("Base 2025 = 100" in warning and "Do not splice bases" in warning for warning in warnings)
    assert any("ECOICOP ver.2 has 13 divisions" in warning for warning in warnings)
    assert any("not the FOI" in warning and "HICP" in warning for warning in warnings)
    assert any("ITC32" in warning and "ITF43" in warning and "'g'" in warning for warning in warnings)
    assert "'4'" in table["columns_hint"]["MEASURE"] and "'7'" in table["columns_hint"]["MEASURE"]
    assert "'00ST'" in table["columns_hint"]["ECOICOP_2"] and "'13'" in table["columns_hint"]["ECOICOP_2"]
    assert "NUTS 2021" in table["columns_hint"]["REF_AREA"]


def test_istat_nic_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count(" AS reader_options") == 1
