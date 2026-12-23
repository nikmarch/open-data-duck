from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ca_doj.openjustice"
NAMESPACE = "odd.ca_doj_openjustice.x2025"
BASE_URL = "https://data-openjustice.doj.ca.gov/sites/default/files/dataset/2026-07/"
ANNUAL_URL = f"{BASE_URL}Crimes_and_Clearances_with_Arson-1985-2025.csv"
MONTHLY_URL = f"{BASE_URL}Crimes_and_Clearances_with_Arson-1985-2025_by%20month.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Published headers of the annual CSV (70 columns) in file order; the monthly CSV adds Month after NCICCode.
ANNUAL_COLUMNS = [
    "Year", "County", "NCICCode", "Violent_sum", "Homicide_sum", "ForRape_sum", "Robbery_sum",
    "AggAssault_sum", "Property_sum", "Burglary_sum", "VehicleTheft_sum", "LTtotal_sum",
    "ViolentClr_sum", "HomicideClr_sum", "ForRapeClr_sum", "RobberyClr_sum", "AggAssaultClr_sum",
    "PropertyClr_sum", "BurglaryClr_sum", "VehicleTheftClr_sum", "LTtotalClr_sum",
    "TotalStructural_sum", "TotalMobile_sum", "TotalOther_sum", "GrandTotal_sum", "GrandTotClr_sum",
    "RAPact_sum", "ARAPact_sum", "FROBact_sum", "KROBact_sum", "OROBact_sum", "SROBact_sum",
    "HROBnao_sum", "CHROBnao_sum", "GROBnao_sum", "CROBnao_sum", "RROBnao_sum", "BROBnao_sum",
    "MROBnao_sum", "FASSact_sum", "KASSact_sum", "OASSact_sum", "HASSact_sum", "FEBURact_Sum",
    "UBURact_sum", "RESDBUR_sum", "RNBURnao_sum", "RDBURnao_sum", "RUBURnao_sum", "NRESBUR_sum",
    "NNBURnao_sum", "NDBURnao_sum", "NUBURnao_sum", "MVTact_sum", "TMVTact_sum", "OMVTact_sum",
    "PPLARnao_sum", "PSLARnao_sum", "SLLARnao_sum", "MVLARnao_sum", "MVPLARnao_sum", "BILARnao_sum",
    "FBLARnao_sum", "COMLARnao_sum", "AOLARnao_sum", "LT400nao_sum", "LT200400nao_sum",
    "LT200nao_sum", "LT50200nao_sum", "LT50nao_sum",
]
MONTHLY_COLUMNS = [*ANNUAL_COLUMNS[:3], "Month", *ANNUAL_COLUMNS[3:]]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_ca_doj_openjustice_is_a_keyless_public_domain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://oag.ca.gov/conditions"
    assert "public domain" in source["attribution"]
    assert "Criminal Justice Statistics Center" in source["authority"]
    assert source["release"]["latest"]["url"] == ANNUAL_URL
    assert source["release"]["latest"]["source_release"] == "2025"
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [
        f"{NAMESPACE}.crimes_clearances",
        f"{NAMESPACE}.crimes_clearances_monthly",
    ]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_ca_doj_openjustice_discovery_rows_parse_in_plain_duckdb() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")

    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        ("crimes_clearances", "read_csv", ANNUAL_URL, None),
        ("crimes_clearances_monthly", "read_csv", MONTHLY_URL, None),
    ]
    assert [json.loads(row[4]) for row in rows] == [
        {"header": True, "nullstr": [" ", ""], "sample_size": -1},
        {"header": True, "nullstr": [" ", ""]},
    ]


def test_ca_doj_openjustice_validation_pairs_are_pinned_and_mirror_each_other() -> None:
    cases = [
        ("crimes_clearances", ANNUAL_URL, "WHERE Year IN (2023, 2024, 2025)", "Year"),
        ("crimes_clearances_monthly", MONTHLY_URL, "WHERE Year = 2025 AND Month IN (1, 2, 3)", "Month"),
    ]
    for table_id, url, where, key in cases:
        table = _table(table_id)
        validation = table["validations"][0]
        assert table["rows_basis"] == "full"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "x2025"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == [key]
        assert validation["limit"] == 3
        assert f"read_csv('{url}', header = true, nullstr = [' ', '']" in validation["direct_sql"]
        assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        direct_select = validation["direct_sql"].split("SELECT", 1)[1].split("FROM", 1)[0]
        odd_select = validation["odd_sql"].split("SELECT", 1)[1].split("FROM", 1)[0]
        assert direct_select == odd_select
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert where in sql
            assert f"GROUP BY {key}" in sql
            assert f"ORDER BY {key}" in sql
            assert "LIMIT 3" in sql


def test_ca_doj_openjustice_columns_hints_are_published_headers() -> None:
    """The source-contract canary checks every columns_hint key as a real column name."""
    assert set(_table("crimes_clearances")["columns_hint"]) <= set(ANNUAL_COLUMNS)
    assert set(_table("crimes_clearances_monthly")["columns_hint"]) <= set(MONTHLY_COLUMNS)
    for table in _source()["tables"]:
        assert all(isinstance(value, str) and value for value in table["columns_hint"].values())


def test_ca_doj_openjustice_warnings_are_strings_and_cover_traps() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and len(item) > 20 for item in items), (table["id"], key)
    annual = "\n".join(_table("crimes_clearances")["warnings"]).casefold()
    assert "not an ncic ori code" in annual
    assert "2014" in annual
    assert "2026-07" in annual
    assert "nullstr" in annual
    monthly = "\n".join(_table("crimes_clearances_monthly")["warnings"]).casefold()
    assert "66 mb" in monthly
    assert "lt200nao_sum" in monthly


def test_ca_doj_openjustice_is_classified_as_us_crime_justice() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("crime-justice", "us-national")
