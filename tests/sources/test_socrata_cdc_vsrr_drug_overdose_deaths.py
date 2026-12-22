from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.cdc.vsrr-drug-overdose-deaths"
NAMESPACE = "odd.cdc.latest"

STATE_TABLE_ID = "vsrr_drug_overdose_deaths_state"
STATE_REF = f"{NAMESPACE}.{STATE_TABLE_ID}"
STATE_COLUMNS = [
    "state",
    "state_name",
    "year",
    "month",
    "period",
    "indicator",
    "data_value",
    "predicted_value",
    "percent_complete",
    "percent_pending_investigation",
    "footnote",
    "footnote_symbol",
]
STATE_URL = (
    "https://data.cdc.gov/resource/xkb8-kh2a.csv"
    "?$select=" + ",".join(STATE_COLUMNS) + "&$order=state,year,month,indicator&$limit=500000"
)

COUNTY_TABLE_ID = "vsrr_drug_overdose_deaths_county"
COUNTY_REF = f"{NAMESPACE}.{COUNTY_TABLE_ID}"
COUNTY_COLUMNS = [
    "data_as_of",
    "year",
    "month",
    "st_abbrev",
    "state_name",
    "countyname",
    "fips",
    "statefips",
    "countyfips",
    "code2013",
    "provisional_drug_overdose",
    "footnote",
    "percentage_of_records_pending",
    "historicaldatacompletenessnote",
    "monthendingdate",
    "start_date",
    "end_date",
]
COUNTY_URL = (
    "https://data.cdc.gov/resource/gb4e-yj24.csv"
    "?$select=" + ",".join(COUNTY_COLUMNS) + "&$order=year,month,fips&$limit=500000"
)

# Mirrors the native ValidateSourceControlledSql token blocklist for discover_sql.
BLOCKED_SQL_TOKENS = {
    "attach",
    "load",
    "install",
    "create",
    "update",
    "delete",
    "insert",
    "call",
    "set",
    "copy",
    "drop",
    "alter",
    "pragma",
    "export",
    "import",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(source: dict, table_id: str) -> dict:
    return next(table for table in source["tables"] if table["id"] == table_id)


def test_vsrr_source_is_public_domain_keyless_socrata() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "public domain" in source["attribution"].casefold()
    assert "provisional" in source["attribution"].casefold()
    assert "xkb8-kh2a" in source["attribution"] and "gb4e-yj24" in source["attribution"]
    assert "National Center for Health Statistics" in source["authority"]
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.cdc.gov/resource/xkb8-kh2a.csv"
    assert "auth" not in source
    assert [table["id"] for table in source["tables"]] == [STATE_TABLE_ID, COUNTY_TABLE_ID]


def test_vsrr_discovery_exposes_both_bounded_soda_exports() -> None:
    source = _load_source()
    discovery = source["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    assert f"'{STATE_TABLE_ID}' AS name" in discover_sql
    assert f"'{COUNTY_TABLE_ID}' AS name" in discover_sql
    assert discover_sql.count("'read_csv_auto' AS reader") == 2
    assert f"'{STATE_URL}' AS path" in discover_sql
    assert f"'{COUNTY_URL}' AS path" in discover_sql
    assert "UNION ALL" in discover_sql
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS

    options = re.findall(r"'(\{.*?\})' AS reader_options", discover_sql)
    assert len(options) == 2
    for raw in options:
        assert json.loads(raw) == {"header": True, "all_varchar": True}


def test_vsrr_state_table_documents_twelve_month_ending_semantics() -> None:
    source = _load_source()
    table = _table(source, STATE_TABLE_ID)
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            table["description"],
            "\n".join(table["ask_for"]),
            "\n".join(table["warnings"]),
            "\n".join(table["columns_hint"].values()),
        ]
    ).casefold()

    assert table["ref"] == STATE_REF
    assert table["rows_estimate"] == 88821
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == STATE_COLUMNS
    assert any("12-month-ending" in warning and "never sum across months" in warning.casefold() for warning in table["warnings"])
    assert any("month name" in warning.casefold() and "alphabetically" in warning for warning in table["warnings"])
    assert any("not mutually exclusive" in warning for warning in table["warnings"])
    assert any("'YC'" in warning and "'US'" in warning for warning in table["warnings"])
    assert any("suppressed" in warning.casefold() for warning in table["warnings"])
    assert any("all_varchar = true" in warning for warning in table["warnings"])
    assert any("$limit=500000" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "88,821 rows" in warning for warning in table["warnings"])
    assert any("nchs-leading-causes-of-death" in warning for warning in table["warnings"])
    for fragment in [
        "heroin",
        "t40.4",
        "cocaine",
        "psychostimulants",
        "predicted_value",
        "percent_complete",
        "new york city",
        "provisional",
    ]:
        assert fragment in metadata

    assert validation["id"] == STATE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["month"]
    assert validation["limit"] == 12
    assert f"'{STATE_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {STATE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT state, year, month, indicator, data_value, predicted_value, percent_complete" in sql
        assert "WHERE state = 'US' AND year = '2025' AND indicator = 'Number of Drug Overdose Deaths'" in sql
        assert "ORDER BY month" in sql
        assert "LIMIT 12" in sql


def test_vsrr_county_table_documents_suppression_and_fips_padding() -> None:
    source = _load_source()
    table = _table(source, COUNTY_TABLE_ID)
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            table["description"],
            "\n".join(table["ask_for"]),
            "\n".join(table["warnings"]),
            "\n".join(table["columns_hint"].values()),
        ]
    ).casefold()

    assert table["ref"] == COUNTY_REF
    assert table["rows_estimate"] == 235800
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == COUNTY_COLUMNS
    assert any("12-month-ending" in warning and "never sum across months" in warning.casefold() for warning in table["warnings"])
    assert any("1-9" in warning and "NULL" in warning for warning in table["warnings"])
    assert any("lpad(fips, 5, '0')" in warning for warning in table["warnings"])
    assert any("month NAME in the state table" in warning for warning in table["warnings"])
    assert any("all_varchar = true" in warning for warning in table["warnings"])
    assert any("$limit=500000" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "235,800 rows" in warning for warning in table["warnings"])
    for fragment in ["3,142 counties", "anchorage", "urban-rural", "data_as_of", "provisional"]:
        assert fragment in metadata

    assert validation["id"] == COUNTY_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["fips"]
    assert validation["limit"] == 10
    assert f"'{COUNTY_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {COUNTY_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT st_abbrev, countyname, fips, year, month, provisional_drug_overdose" in sql
        assert "WHERE st_abbrev = 'AK' AND year = '2025' AND month = '12'" in sql
        assert "ORDER BY fips" in sql
        assert "LIMIT 10" in sql


def test_vsrr_shares_cdc_namespace_without_ref_collisions() -> None:
    registry = load_registry(REGISTRY_PATH)
    cdc_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == NAMESPACE
        for table in source["tables"]
        if table.get("ref")
    ]
    assert STATE_REF in cdc_refs
    assert COUNTY_REF in cdc_refs
    assert len(cdc_refs) == len(set(cdc_refs))

    validation_ids = [
        validation["id"]
        for source in registry["sources"]
        if source["id"] == SOURCE_ID
        for table in source["tables"]
        for validation in table.get("validations", [])
    ]
    assert sorted(validation_ids) == sorted([STATE_REF, COUNTY_REF])
