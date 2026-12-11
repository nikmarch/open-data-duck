from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_fema_public_assistance_funded_projects_uses_bounded_api_csv_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(
        source
        for source in registry["sources"]
        if source["id"] == "fema.openfema.public-assistance-funded-projects"
    )
    table = source["tables"][0]
    validation = table["validations"][0]
    expected_columns = set(table["columns_hint"])

    assert source["source_type"] == "other"
    assert source["release"]["latest"]["method"] == "static-openfema-api-csv-sample"
    assert "PublicAssistanceFundedProjectsDetails.csv?%24select=" in source["release"]["latest"]["url"]
    assert source["discovery"]["namespace"] == "odd.fema.latest"
    assert "PublicAssistanceFundedProjectsDetails.csv?%24select=" in source["discovery"]["discover_sql"]
    assert "'{\"all_varchar\":false}' AS reader_options" in source["discovery"]["discover_sql"]

    assert table["ref"] == "odd.fema.latest.public_assistance_funded_projects"
    assert validation["id"] == table["ref"]
    assert validation["description"].endswith("stable project rows.")
    assert validation["order_by"] == ["stateAbbreviation", "disasterNumber", "county"]
    assert "count(*) AS projects" not in validation["odd_sql"]
    assert "FROM odd.fema.latest.public_assistance_funded_projects" in validation["odd_sql"]
    assert "read_csv('https://www.fema.gov/api/open/v2/PublicAssistanceFundedProjectsDetails.csv" in validation[
        "direct_sql"
    ]
    assert "all_varchar = false" in validation["direct_sql"]
    assert "read_parquet" not in validation["direct_sql"]

    for column in expected_columns:
        assert column in validation["direct_sql"]
        assert column in validation["odd_sql"]
