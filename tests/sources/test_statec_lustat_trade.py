from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statec.lustat.trade"
SDMX_BASE = "https://lustat.statec.lu/rest/data/LU1,DSD_INT_TRAD@"
TABLES = {
    "trade_by_partner": SDMX_BASE + "DF_E4103,1.0/all?format=csvfilewithlabels",
    "trade_by_sitc": SDMX_BASE + "DF_E4102,1.0/all?format=csvfilewithlabels",
    "trade_by_bec": SDMX_BASE + "DF_E4104,1.0/all?format=csvfilewithlabels",
}
DIMENSION = {
    "trade_by_partner": "C_PART",
    "trade_by_sitc": "SITC06",
    "trade_by_bec": "BEC_R4",
}
COMMON_COLUMNS = ["MEASURE", "TIME_PERIOD", "OBS_VALUE", "UNIT_MULT"]
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_statec_lustat_trade_declares_cc0_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "STATEC" in source["attribution"]
    assert "CC0" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.statec_lustat_trade.latest"
    assert source["release"]["latest"]["url"] == TABLES["trade_by_partner"]
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_statec_lustat_trade_tables_have_matching_validation_pairs() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    for table in source["tables"]:
        url = TABLES[table["id"]]
        dimension = DIMENSION[table["id"]]
        assert table["ref"] == f"odd.statec_lustat_trade.latest.{table['id']}"
        assert f"'{table['id']}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert table["ask_for"]
        assert not any("force_download" in warning for warning in table["warnings"])
        assert any("Smoke sample on 2026-12-22" in warning for warning in table["warnings"])
        assert any("provisional" in warning for warning in table["warnings"])
        for column in COMMON_COLUMNS + [dimension]:
            assert column in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] in (2, 3)
        assert f"read_csv_auto('{url}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert _load_source()["discovery"]["force_download"] is True
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT TIME_PERIOD, MEASURE, " in sql
            assert f" {dimension}" in sql.split("FROM", 1)[0]
            assert "OBS_VALUE, UNIT_MULT" in sql
            assert "MEASURE = " in sql
        assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_statec_lustat_trade_warns_about_totals_and_flow_codes() -> None:
    tables = {table["id"]: table for table in _load_source()["tables"]}
    partner = tables["trade_by_partner"]["warnings"]
    assert any("P6" in warning and "exports" in warning for warning in partner)
    assert any("_T World" in warning and "aggregates" in warning for warning in partner)
    assert any("eurostat.comext" in warning for warning in partner)
    assert any("'_T'" in warning and "do not sum" in warning for warning in tables["trade_by_sitc"]["warnings"])
    assert any("'_T'" in warning and "hierarchy levels" in warning for warning in tables["trade_by_bec"]["warnings"])


def test_statec_lustat_trade_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count("'{\"header\":true}' AS reader_options") == 3
