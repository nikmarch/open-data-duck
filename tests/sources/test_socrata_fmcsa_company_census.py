from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.fmcsa.company-census"
TABLE_REF = "odd.fmcsa.latest.company_census"
SELECTED_COLUMNS = [
    "dot_number",
    "legal_name",
    "dba_name",
    "status_code",
    "carrier_operation",
    "business_org_desc",
    "classdef",
    "hm_ind",
    "phy_street",
    "phy_city",
    "phy_state",
    "phy_zip",
    "phy_cnty",
    "phy_country",
    "power_units",
    "truck_units",
    "bus_units",
    "fleetsize",
    "total_drivers",
    "total_cdl",
    "mcs150_date",
    "mcs150_mileage",
    "mcs150_mileage_year",
    "add_date",
    "safety_rating",
    "safety_rating_date",
    "review_type",
    "review_date",
    "recordable_crash_rate",
    "docket1prefix",
    "docket1",
    "docket1_status_code",
]
SAMPLE_URL = (
    "https://data.transportation.gov/resource/az4n-8mr2.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=phy_state=%27AK%27%20AND%20status_code=%27A%27%20AND%20carrier_operation=%27A%27"
    "&$order=dot_number&$limit=5000"
)
EXCLUDED_UPSTREAM_COLUMNS = ["company_officer_1", "phone", "cell_phone", "email_address"]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fmcsa_company_census_declares_bounded_soda_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.transportation.gov/web-policies"
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.transportation.gov/resource/az4n-8mr2.csv"
    assert source["discovery"]["namespace"] == "odd.fmcsa.latest"
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "company_census"
    assert table["ref"] == TABLE_REF
    assert any("phy_state" in item for item in table["ask_for"])
    assert any("docket" in item for item in table["ask_for"])
    assert any("MCS-150" in warning for warning in table["warnings"])
    assert any("all_varchar" in warning for warning in table["warnings"])
    assert any("lexically" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "row_count=436" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["row_count"]
    assert validation["limit"] == 1
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "header = true" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "count(*) AS row_count" in sql
        assert "count(DISTINCT dot_number) AS dot_numbers" in sql
        assert "sum(TRY_CAST(power_units AS BIGINT)) AS power_units_sum" in sql
        assert "sum(TRY_CAST(total_drivers AS BIGINT)) AS total_drivers_sum" in sql
        assert "count(*) FILTER (WHERE hm_ind = 'Y') AS hazmat_carriers" in sql
        assert "count(*) FILTER (WHERE docket1 IS NOT NULL) AS with_docket" in sql
    for fragment in [
        "federal motor carrier safety administration",
        "mcmis",
        "usdot",
        "mcs-150",
        "az4n-8mr2",
        "interstate",
    ]:
        assert fragment in metadata


def test_fmcsa_company_census_columns_hint_cover_selected_columns() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_fmcsa_company_census_facade_excludes_contact_fields() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    select_clause = f"$select={','.join(SELECTED_COLUMNS)}&"
    assert select_clause in validation["direct_sql"]
    assert select_clause in source["discovery"]["discover_sql"]
    for column in EXCLUDED_UPSTREAM_COLUMNS:
        assert column not in table["columns_hint"]
        assert column not in SELECTED_COLUMNS
    assert any("company_officer_1" in warning for warning in table["warnings"])


def test_fmcsa_company_census_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "all_varchar": True}


def test_fmcsa_company_census_metadata_strings_are_not_split_on_commas() -> None:
    table = _load_source()["tables"][0]
    for item in [*table["ask_for"], *table["warnings"]]:
        assert isinstance(item, str)
        assert len(item) > 20


def test_fmcsa_company_census_owns_fmcsa_namespace_without_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    fmcsa_tables = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == "odd.fmcsa.latest"
        for table in source.get("tables", [])
    ]
    assert TABLE_REF in fmcsa_tables
    assert len(fmcsa_tables) == len(set(fmcsa_tables))
