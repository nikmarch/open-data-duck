from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "istat.regional_trade"
SDMX_BASE = "https://esploradati.istat.it/SDMXWS/rest/data/"
TABLES = {
    "regional_trade": SDMX_BASE + "IT1,DF_DCSE_CPA_ATECO2007_COE_A_Q_CONJ_REG,1.0/A..EV+IV.N.ALL.?format=csv",
    "regional_trade_history": SDMX_BASE
    + "IT1,DF_DCSE_CPA_AT2007_COE_OPT_A_REG_ALL_REG,1.0/"
    + "A..EV+IV.N.ALL.WORLD+EU27_2020+EXT_EU27_2020+US+CN+DE+FR+GB+ES+CH?format=csv",
}
COLUMNS = ["REF_AREA", "DATA_TYPE", "PARTNER_COUNTRY", "TIME_PERIOD", "OBS_VALUE"]
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_istat_regional_trade_declares_cc_by_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.istat.it/en/legal-notice/"
    assert "Istat" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.istat.latest"
    assert source["release"]["latest"]["url"] == TABLES["regional_trade"]
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_istat_regional_trade_tables_have_matching_validation_pairs() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    for table in source["tables"]:
        url = TABLES[table["id"]]
        assert table["ref"] == f"odd.istat.latest.{table['id']}"
        assert f"'{table['id']}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql
        assert table["ask_for"]
        assert not any("force_download" in warning for warning in table["warnings"])
        assert any("Smoke sample on 2026-12-18" in warning for warning in table["warnings"])
        assert any("NUTS-2021" in warning for warning in table["warnings"])
        for column in COLUMNS:
            assert column in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == 3
        assert f"read_csv_auto('{url}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert _load_source()["discovery"]["force_download"] is True
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT {', '.join(COLUMNS)}" in sql
        assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_istat_regional_trade_warns_about_double_counting() -> None:
    tables = {table["id"]: table for table in _load_source()["tables"]}
    current = tables["regional_trade"]["warnings"]
    assert any("ITDA" in warning and "ITD10" in warning for warning in current)
    assert any("WORLD" in warning and "aggregates" in warning for warning in current)
    assert any("19 region codes" in warning for warning in tables["regional_trade_history"]["warnings"])


def test_istat_regional_trade_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count("'{\"header\":true}' AS reader_options") == 2
