from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fema.openfema.nfip-claims"
TABLE_REF = "odd.fema.latest.nfip_claims"
SELECTED_COLUMNS = [
    "id",
    "state",
    "countyCode",
    "censusGeoid",
    "reportedZipCode",
    "reportedCity",
    "latitude",
    "longitude",
    "yearOfLoss",
    "dateOfLoss",
    "floodEvent",
    "causeOfDamage",
    "ratedFloodZone",
    "floodZoneCurrent",
    "amountPaidOnBuildingClaim",
    "amountPaidOnContentsClaim",
    "amountPaidOnIncreasedCostOfComplianceClaim",
    "netBuildingPaymentAmount",
    "buildingDamageAmount",
    "totalBuildingInsuranceCoverage",
    "totalContentsInsuranceCoverage",
    "buildingReplacementCost",
    "occupancyType",
    "primaryResidenceIndicator",
    "elevatedBuildingIndicator",
    "postFIRMConstructionIndicator",
    "originalConstructionDate",
    "numberOfFloorsInTheInsuredBuilding",
    "waterDepth",
    "nfipCommunityNumberCurrent",
    "nfipCommunityName",
    "asOfDate",
]
API_TEMPLATE = (
    "https://www.fema.gov/api/open/v3/NfipClaims.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$filter={where}&$orderby=id"
)
DIRECT_SAMPLE_URL = (
    "https://www.fema.gov/api/open/v3/NfipClaims.csv?%24filter=state%20eq%20%27AK%27%20and%20yearOfLoss%20eq%202012"
    "&%24orderby=id&%24top=1000"
)
SAMPLE_WHERE = "WHERE state = 'AK' AND yearOfLoss = 2012"
VALIDATION_COLUMNS = [
    "id",
    "state",
    "countyCode",
    "yearOfLoss",
    "CAST(dateOfLoss AS DATE) AS date_of_loss",
    "ratedFloodZone",
    "floodZoneCurrent",
    "amountPaidOnBuildingClaim",
    "amountPaidOnContentsClaim",
    "totalBuildingInsuranceCoverage",
]
TEXT_CODE_FILTERS = ["state", "countyCode", "censusGeoid", "reportedZipCode"]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fema_nfip_claims_declares_openfema_odata_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.fema.gov/about/openfema/terms-conditions"
    assert "do not imply FEMA endorsement" in source["attribution"]
    assert source["release"]["latest"]["method"] == "openfema-odata-api"
    assert source["release"]["latest"]["url"] == "https://www.fema.gov/api/open/v3/NfipClaims.csv"
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'v3' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "fema_nfip_claims_release", "example": "v3"}
    assert source["discovery"]["namespace"] == "odd.fema.latest"
    assert len(source["tables"]) == 1
    assert table["id"] == "nfip_claims"
    assert table["ref"] == TABLE_REF
    assert table["rows_basis"] == "upstream-reported"
    assert table["rows_estimate"] > 2_000_000
    for fragment in [
        "national flood insurance program",
        "redacted",
        "10,000 rows",
        "leading zeros",
        "flood zone",
        "null (not 0)",
        "not an official federal report",
        "currently unavailable",
    ]:
        assert fragment in metadata


def test_fema_nfip_claims_api_block_pushes_state_and_requires_it() -> None:
    table = _load_source()["tables"][0]
    api = table["api"]

    assert api["dialect"] == "odata"
    assert "version" not in api
    assert api["path"] == API_TEMPLATE
    assert "$top" not in api["path"] and "$skip" not in api["path"]
    assert api["path"].endswith("&$orderby=id")
    assert api["filters"]["state"] == {"type": "text", "required": True}
    assert [name for name, spec in api["filters"].items() if spec.get("required")] == ["state"]
    assert api["filters"]["yearOfLoss"] == {"type": "integer"}
    assert api["filters"]["dateOfLoss"] == {"type": "timestamp"}
    # Text upstream even where the digits look numeric; unquoted they are HTTP 400.
    for column in TEXT_CODE_FILTERS:
        assert api["filters"][column]["type"] == "text", column
    assert list(api["columns"]) == SELECTED_COLUMNS
    assert set(api["filters"]) <= set(api["columns"])
    for column in TEXT_CODE_FILTERS:
        assert api["columns"][column] == "VARCHAR", column
    for column in ("dateOfLoss", "originalConstructionDate", "asOfDate"):
        assert api["columns"][column] == "TIMESTAMP", column


def test_fema_nfip_claims_pushed_filter_narrows_the_wide_window() -> None:
    pushed_filter = _load_source()["tables"][0]["pushed_filter"]

    assert pushed_filter["narrow"] == "state = 'AK' AND yearOfLoss = 2012"
    assert pushed_filter["wide"] == "state = 'AK' AND yearOfLoss BETWEEN 2011 AND 2012"


def test_fema_nfip_claims_validation_pair_matches() -> None:
    validation = _load_source()["tables"][0]["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "v3"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    assert "INSTALL httpfs;" in validation["direct_sql"]
    assert f"read_csv('{DIRECT_SAMPLE_URL}', all_varchar = false)" in validation["direct_sql"]
    assert "SET VARIABLE fema_nfip_claims_release = 'v3';" in validation["odd_sql"]
    # The old fixed-sample filter moved from the discovery URL into the validation pair's WHERE.
    assert f"FROM {TABLE_REF}\n{SAMPLE_WHERE}" in validation["odd_sql"]
    assert "read_csv(" not in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]

    def _select_list(sql: str) -> str:
        return sql[sql.index("SELECT") : sql.index("FROM")]

    assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        for column in VALIDATION_COLUMNS:
            assert column in sql
        assert SAMPLE_WHERE in sql
        assert "ORDER BY id" in sql
        assert "LIMIT 5" in sql


def test_fema_nfip_claims_discovery_row_shape() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert "'nfip_claims' AS name" in discover_sql
    assert "'open_data_api_query' AS reader" in discover_sql
    assert f"'{API_TEMPLATE}' AS path" in discover_sql
    assert "WHERE '{release}' = 'v3'" in discover_sql
    assert "reader_options" not in discover_sql
    assert discover_sql.count(";") == 1


def test_fema_nfip_claims_columns_hint_cover_selected_columns() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert all(isinstance(value, str) and value for value in columns_hint.values())
    assert "leading zeros" in columns_hint["countyCode"]
    assert "leading zeros" in columns_hint["reportedZipCode"]
    assert "NULL" in columns_hint["amountPaidOnBuildingClaim"]
    assert "cast to DATE" in columns_hint["dateOfLoss"]


def test_fema_nfip_claims_warnings_name_the_pushed_columns() -> None:
    table = _load_source()["tables"][0]
    assert len(table["warnings"]) == 9
    assert len(table["ask_for"]) == 8
    for item in table["warnings"] + table["ask_for"]:
        assert isinstance(item, str)
        # A YAML inline-list split leaves bare column-name fragments behind.
        assert len(item) > 4, item
    for warning in table["warnings"]:
        assert len(warning) > 60, warning
    pushed = next(warning for warning in table["warnings"] if warning.startswith("Filters sent to the API ($filter)"))
    for column in table["api"]["filters"]:
        assert column in pushed, column
    warnings = "\n".join(table["warnings"])
    assert "refuses to run without a state filter" in warnings
    assert "case-sensitive" in warnings
    assert "Invalid data type" in warnings
    assert "half-open" in warnings
    assert "Florida 2017 returned 31,430 rows" in warnings


def test_fema_nfip_claims_shares_the_fema_latest_namespace() -> None:
    registry = load_registry(REGISTRY_PATH)
    fema_refs = {
        table["ref"]
        for source in registry["sources"]
        if source["id"].startswith("fema.openfema.")
        for table in source["tables"]
    }
    assert TABLE_REF in fema_refs
    assert "odd.fema.latest.disaster_declarations" in fema_refs
    assert len(fema_refs) == len({ref.rsplit(".", 1)[-1] for ref in fema_refs})
