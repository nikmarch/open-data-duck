from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.cdc.nchs-provisional-covid-deaths"
NAMESPACE = "odd.cdc.latest"

TABLE_ID = "nchs_provisional_covid_deaths_weekly"
TABLE_REF = f"{NAMESPACE}.{TABLE_ID}"
COLUMNS = [
    "data_as_of",
    "start_date",
    "end_date",
    "group",
    "year",
    "month",
    "mmwr_week",
    "week_ending_date",
    "state",
    "covid_19_deaths",
    "total_deaths",
    "percent_of_expected_deaths",
    "pneumonia_deaths",
    "pneumonia_and_covid_19_deaths",
    "influenza_deaths",
    "pneumonia_influenza_or_covid_19_deaths",
    "footnote",
]
# `group` is a SoQL reserved word and must be backtick-quoted (%60group%60) in SODA parameters.
SODA_SELECT = ",".join("%60group%60" if column == "group" else column for column in COLUMNS)
API_TEMPLATE = (
    "https://data.cdc.gov/resource/r8kw-7aab.csv"
    "?$select=" + SODA_SELECT + "&$where={where}&$order=%60group%60,state,start_date"
)
DIRECT_URL = (
    "https://data.cdc.gov/resource/r8kw-7aab.csv"
    "?$select=" + SODA_SELECT + "&$order=%60group%60,state,start_date&$limit=100000"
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


def _table(source: dict) -> dict:
    return next(table for table in source["tables"] if table["id"] == TABLE_ID)


def test_nchs_covid_deaths_source_is_public_domain_keyless_socrata() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "public domain" in source["attribution"].casefold()
    assert "provisional" in source["attribution"].casefold()
    assert "r8kw-7aab" in source["attribution"]
    assert "National Center for Health Statistics" in source["authority"]
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.cdc.gov/resource/r8kw-7aab.csv"
    assert "auth" not in source
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]


def test_nchs_covid_deaths_discovery_quotes_group_in_api_template() -> None:
    source = _load_source()
    discovery = source["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    assert f"'{TABLE_ID}' AS name" in discover_sql
    assert discover_sql.count("'open_data_api_query' AS reader") == 1
    assert f"'{API_TEMPLATE}' AS path" in discover_sql
    assert "%60group%60" in discover_sql
    assert "$select=data_as_of,start_date,end_date,group," not in discover_sql
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_nchs_covid_deaths_api_block_pushes_state_and_dates() -> None:
    table = _table(_load_source())
    api = table["api"]

    assert api["dialect"] == "socrata"
    assert api["path"] == API_TEMPLATE
    # `group` needs SoQL backticks, and month/mmwr_week are numbers upstream but text here:
    # neither can be sent, so DuckDB applies them.
    assert api["filters"] == {
        "state": {"type": "text"},
        "year": {"type": "text"},
        "week_ending_date": {"type": "timestamp"},
        "start_date": {"type": "timestamp"},
        "end_date": {"type": "timestamp"},
    }
    assert list(api["columns"]) == COLUMNS
    assert {name for name, kind in api["columns"].items() if kind == "TIMESTAMP"} == {
        "data_as_of", "start_date", "end_date", "week_ending_date",
    }
    assert table["pushed_filter"]["narrow"].startswith(table["pushed_filter"]["wide"])


def test_nchs_covid_deaths_table_documents_grain_mixing_and_suppression() -> None:
    source = _load_source()
    table = _table(source)
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            table["description"],
            "\n".join(table["ask_for"]),
            "\n".join(table["warnings"]),
            "\n".join(table["columns_hint"].values()),
        ]
    ).casefold()

    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == COLUMNS
    assert any('"group"' in warning and "%60group%60" in warning and "HTTP 400" in warning for warning in table["warnings"])
    assert any("'By Week'" in warning and "'By Month'" in warning and "'By Year'" in warning and "'By Total'" in warning for warning in table["warnings"])
    assert any("'2024/2025'" in warning and "51 weeks" in warning for warning in table["warnings"])
    assert any("'United States'" in warning and "'New York City'" in warning and "'Puerto Rico'" in warning for warning in table["warnings"])
    assert any("do not add cause columns together" in warning for warning in table["warnings"])
    assert any("provisional" in warning.casefold() and "data_as_of" in warning for warning in table["warnings"])
    assert any("1-9" in warning and "NULL means suppressed, not zero" in warning for warning in table["warnings"])
    assert any("all_varchar = true" in warning for warning in table["warnings"])
    assert any("Filters sent to the API" in warning and "No WHERE reads the whole table" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "24,570 rows" in warning for warning in table["warnings"])
    assert any("nhsn-hospital-respiratory-weekly" in warning and "nchs-leading-causes-of-death" in warning for warning in table["warnings"])
    for fragment in [
        "mmwr week",
        "percent of expected deaths",
        "all causes",
        "influenza",
        "pneumonia",
        "u07.1",
        "new york city",
        "week_ending_date",
        "reserved word",
    ]:
        assert fragment in metadata

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["week_ending_date"]
    assert validation["limit"] == 10
    assert f"'{DIRECT_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    # The direct side casts the text export so it matches the facade's TIMESTAMP column.
    assert "SELECT CAST(week_ending_date AS TIMESTAMP) AS week_ending_date," in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert (
            "state, covid_19_deaths, influenza_deaths, pneumonia_deaths, total_deaths, percent_of_expected_deaths"
            in sql
        )
        assert "WHERE \"group\" = 'By Week' AND state = 'United States' AND year = '2025'" in sql
        assert "ORDER BY week_ending_date" in sql
        assert "LIMIT 10" in sql


def test_nchs_covid_deaths_shares_cdc_namespace_without_ref_collisions() -> None:
    registry = load_registry(REGISTRY_PATH)
    cdc_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == NAMESPACE
        for table in source["tables"]
        if table.get("ref")
    ]
    assert TABLE_REF in cdc_refs
    assert len(cdc_refs) == len(set(cdc_refs))

    validation_ids = [
        validation["id"]
        for source in registry["sources"]
        if source["id"] == SOURCE_ID
        for table in source["tables"]
        for validation in table.get("validations", [])
    ]
    assert validation_ids == [TABLE_REF]
