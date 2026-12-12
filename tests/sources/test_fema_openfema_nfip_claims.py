from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = (
    "https://www.fema.gov/api/open/v3/NfipClaims.csv?%24filter=state%20eq%20%27AK%27%20and%20yearOfLoss%20eq%202012"
    "&%24orderby=id&%24top=1000"
)
SELECTED_COLUMNS = [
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


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "fema.openfema.nfip-claims")


def test_fema_nfip_claims_declares_openfema_api_csv_facade() -> None:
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
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.fema.gov/about/openfema/terms-conditions"
    assert "do not imply FEMA endorsement" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-openfema-api-csv-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'v3' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "fema_nfip_claims_release", "example": "v3"}
    assert source["discovery"]["namespace"] == "odd.fema.latest"
    assert "'nfip_claims' AS name" in source["discovery"]["discover_sql"]
    assert "'read_csv' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert "WHERE '{release}' = 'v3'" in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "nfip_claims"
    assert table["ref"] == "odd.fema.latest.nfip_claims"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "v3"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    assert "INSTALL httpfs;" in validation["direct_sql"]
    assert f"read_csv('{SAMPLE_URL}', all_varchar = false)" in validation["direct_sql"]
    assert "SET VARIABLE fema_nfip_claims_release = 'v3';" in validation["odd_sql"]
    assert "FROM odd.fema.latest.nfip_claims" in validation["odd_sql"]
    assert "read_csv(" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        for column in SELECTED_COLUMNS:
            assert column in sql
        assert "ORDER BY id" in sql
        assert "LIMIT 5" in sql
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


def test_fema_nfip_claims_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"all_varchar": False}


def test_fema_nfip_claims_columns_hint_cover_validation_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in [
        "id",
        "state",
        "countyCode",
        "yearOfLoss",
        "dateOfLoss",
        "ratedFloodZone",
        "floodZoneCurrent",
        "amountPaidOnBuildingClaim",
        "amountPaidOnContentsClaim",
        "totalBuildingInsuranceCoverage",
        "censusGeoid",
        "reportedZipCode",
        "asOfDate",
    ]:
        assert column in columns_hint, column
    assert "leading zeros" in columns_hint["countyCode"]
    assert "NULL" in columns_hint["amountPaidOnBuildingClaim"]
    assert "cast to DATE" in columns_hint["dateOfLoss"]


def test_fema_nfip_claims_shares_the_fema_latest_namespace() -> None:
    registry = load_registry(REGISTRY_PATH)
    fema_refs = {
        table["ref"]
        for source in registry["sources"]
        if source["id"].startswith("fema.openfema.")
        for table in source["tables"]
    }
    assert "odd.fema.latest.nfip_claims" in fema_refs
    assert "odd.fema.latest.disaster_declarations" in fema_refs
    assert len(fema_refs) == len({ref.rsplit(".", 1)[-1] for ref in fema_refs})


def test_fema_nfip_claims_warnings_are_not_split_on_commas() -> None:
    source = _load_source()
    table = source["tables"][0]
    assert len(table["warnings"]) == 8
    assert len(table["ask_for"]) == 8
    for item in table["warnings"] + table["ask_for"]:
        assert isinstance(item, str)
        # A YAML inline-list split leaves bare column-name fragments behind.
        assert len(item) > 4, item
    for warning in table["warnings"]:
        assert len(warning) > 60, warning
