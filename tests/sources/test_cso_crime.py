from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cso.crime"
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
TABLES = {
    "station_annual": {
        "cube": "CJA11",
        "columns": ["Year", "C03037V05454", "Garda Station", "C02480V03003", "Type of Offence", "VALUE"],
    },
    "division_quarterly": {
        "cube": "CJQ06",
        "columns": [
            "TLIST(Q1)",
            "Quarter",
            "C02481V03160",
            "Garda Division",
            "C02480V03003",
            "Type of Offence",
            "VALUE",
        ],
    },
}
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_cso_crime_declares_cc_by_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "Central Statistics Office Ireland" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Under Reservation" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.cso_crime.latest"
    assert source["release"]["latest"]["url"] == CUBE_URL.format(cube="CJA11")
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cso_crime_tables_have_matching_validation_pairs() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    for table in source["tables"]:
        expected = TABLES[table["id"]]
        url = CUBE_URL.format(cube=expected["cube"])
        assert table["ref"] == f"odd.cso_crime.latest.{table['id']}"
        assert f"'{table['id']}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql
        assert table["ask_for"]
        assert any("Smoke sample on 2026-12-18" in warning for warning in table["warnings"])
        assert any("Fraud" in warning for warning in table["warnings"])
        for column in expected["columns"]:
            assert column in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["C02480V03003"]
        assert validation["limit"] == 5
        assert f"read_csv_auto('{url}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        select_list = ", ".join(f'"{column}"' for column in expected["columns"])
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT {select_list}" in sql
        assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_cso_crime_warns_about_codes_and_offence_hierarchy() -> None:
    tables = {table["id"]: table for table in _load_source()["tables"]}
    assert any("station code" in warning for warning in tables["station_annual"]["warnings"])
    assert any("never sum across levels" in warning for warning in tables["division_quarterly"]["warnings"])
    assert any("archive" in warning for warning in tables["division_quarterly"]["warnings"])


def test_cso_crime_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count("'{\"header\":true}' AS reader_options") == 2
