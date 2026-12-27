from __future__ import annotations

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
STATE_API_TEMPLATE = (
    "https://data.cdc.gov/resource/xkb8-kh2a.csv"
    "?$select=" + ",".join(STATE_COLUMNS) + "&$where={where}&$order=state,year,month,indicator"
)
STATE_DIRECT_URL = (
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
COUNTY_API_TEMPLATE = (
    "https://data.cdc.gov/resource/gb4e-yj24.csv"
    "?$select=" + ",".join(COUNTY_COLUMNS) + "&$where={where}&$order=year,month,fips"
)
COUNTY_DIRECT_URL = (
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


def test_vsrr_discovery_exposes_both_api_templates() -> None:
    source = _load_source()
    discovery = source["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    assert f"'{STATE_TABLE_ID}' AS name" in discover_sql
    assert f"'{COUNTY_TABLE_ID}' AS name" in discover_sql
    assert discover_sql.count("'open_data_api_query' AS reader") == 2
    assert f"'{STATE_API_TEMPLATE}' AS path" in discover_sql
    assert f"'{COUNTY_API_TEMPLATE}' AS path" in discover_sql
    assert "UNION ALL" in discover_sql
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_vsrr_api_blocks_push_optional_filters() -> None:
    source = _load_source()
    state, county = _table(source, STATE_TABLE_ID), _table(source, COUNTY_TABLE_ID)

    for table, template, columns in (
        (state, STATE_API_TEMPLATE, STATE_COLUMNS),
        (county, COUNTY_API_TEMPLATE, COUNTY_COLUMNS),
    ):
        assert table["api"]["dialect"] == "socrata"
        assert table["api"]["path"] == template
        assert list(table["api"]["columns"]) == columns
        assert not any(spec.get("required") for spec in table["api"]["filters"].values())
        assert table["pushed_filter"]["narrow"].startswith(table["pushed_filter"]["wide"])
        assert any(
            "Filters sent to the API" in warning and "No WHERE reads the whole table" in warning
            for warning in table["warnings"]
        )
    # year is a number in the state dataset and text in the county dataset.
    assert state["api"]["filters"]["year"] == {"type": "integer"}
    assert state["api"]["columns"]["year"] == "BIGINT"
    assert county["api"]["filters"]["year"] == {"type": "text"}
    assert county["api"]["columns"]["year"] == "VARCHAR"
    assert county["api"]["columns"]["monthendingdate"] == "TIMESTAMP"
    # month and code2013 are numbers upstream but text in the facade, so DuckDB applies them.
    assert not {"month", "code2013"} & set(county["api"]["filters"])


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
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == STATE_COLUMNS
    assert any("12-month-ending" in warning and "never sum across months" in warning.casefold() for warning in table["warnings"])
    assert any("month name" in warning.casefold() and "alphabetically" in warning for warning in table["warnings"])
    assert any("not mutually exclusive" in warning for warning in table["warnings"])
    assert any("'YC'" in warning and "'US'" in warning for warning in table["warnings"])
    assert any("suppressed" in warning.casefold() for warning in table["warnings"])
    assert any("all_varchar = true" in warning for warning in table["warnings"])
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
    assert f"'{STATE_DIRECT_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {STATE_REF}" in validation["odd_sql"]
    # year is text in the direct all_varchar read and a number in the facade.
    assert "CAST(year AS BIGINT) AS year" in validation["direct_sql"]
    assert "WHERE state = 'US' AND year = '2025' AND" in validation["direct_sql"]
    assert "WHERE state = 'US' AND year = 2025 AND" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "month, indicator, data_value, predicted_value, percent_complete" in sql
        assert "AND indicator = 'Number of Drug Overdose Deaths'" in sql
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
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == COUNTY_COLUMNS
    assert any("12-month-ending" in warning and "never sum across months" in warning.casefold() for warning in table["warnings"])
    assert any("1-9" in warning and "NULL" in warning for warning in table["warnings"])
    assert any("lpad(fips, 5, '0')" in warning for warning in table["warnings"])
    assert any("month NAME in the state table" in warning for warning in table["warnings"])
    assert any("all_varchar = true" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "235,800 rows" in warning for warning in table["warnings"])
    for fragment in ["3,142 counties", "anchorage", "urban-rural", "data_as_of", "provisional"]:
        assert fragment in metadata

    assert validation["id"] == COUNTY_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["fips"]
    assert validation["limit"] == 10
    assert f"'{COUNTY_DIRECT_URL}'" in validation["direct_sql"]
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
