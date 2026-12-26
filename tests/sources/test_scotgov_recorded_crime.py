from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "scotgov.recorded_crime"
NAMESPACE = "odd.scotgov.latest"
URLS = {
    "recorded_crimes": "https://data.gov.scot/dataset/recorded_crimes_and_offences/resource/3716a560-80b0-4860-b11f-6a53d24deb21/download",
    "clear_up_rates": "https://data.gov.scot/dataset/crime_clear_up_rates/resource/f4bf7f39-06af-4794-98dd-192c8d78dbd2/download",
}
COLUMNS = [
    "GeographyCode",
    "GeographyName",
    "GeographyType",
    "DateCode",
    "Measurement",
    "Units",
    "Value",
    "Crime Or Offence",
]
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_scotgov_recorded_crime_declares_ogl_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Scottish Government" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == URLS["recorded_crimes"]
    assert [table["id"] for table in source["tables"]] == list(URLS)


def test_scotgov_recorded_crime_tables_have_matching_validation_pairs() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    for table in source["tables"]:
        url = URLS[table["id"]]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert f"'{table['id']}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql
        assert table["ask_for"]
        assert any("Smoke sample on 2026-12-18" in warning for warning in table["warnings"])
        assert not any("force_download" in warning for warning in table["warnings"])
        for column in COLUMNS:
            assert column in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert f"read_csv_auto('{url}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert _load_source()["discovery"]["force_download"] is True
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert 'SELECT GeographyName, DateCode, "Crime Or Offence", Value' in sql
            assert f"LIMIT {validation['limit']};" in sql
        assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_scotgov_recorded_crime_warns_about_measurement_and_levels() -> None:
    tables = {table["id"]: table for table in _load_source()["tables"]}
    crimes = tables["recorded_crimes"]
    assert any("Always filter Measurement" in warning for warning in crimes["warnings"])
    assert any("never sum across levels" in warning for warning in crimes["warnings"])
    assert "Measurement = 'Count'" in crimes["validations"][0]["odd_sql"]
    assert any("percentage" in warning for warning in tables["clear_up_rates"]["warnings"])


def test_scotgov_recorded_crime_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count("'{\"header\":true}' AS reader_options") == 2
