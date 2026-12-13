from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cms.medicare-part-d-prescribers"
TABLE_REF = "odd.cms.latest.part_d_prescribers_geography_drug"
DCAT_TITLE = "Medicare Part D Prescribers - by Geography and Drug : %"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_part_d_source_declares_cms_dcat_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "dcat"
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "do not imply cms endorsement" in source["attribution"].casefold()
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "dcat-latest-csv",
        "url": "https://data.cms.gov/data.json",
    }
    assert source["discovery"]["namespace"] == "odd.cms.latest"
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]


def test_part_d_discovery_resolves_latest_csv_distribution_from_dcat() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "read_json('https://data.cms.gov/data.json', maximum_object_size = 50000000)" in discover_sql
    assert f"d.title LIKE '{DCAT_TITLE}'" in discover_sql
    assert "dist.format = 'CSV'" in discover_sql
    assert "'part_d_prescribers_geography_drug' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert "ORDER BY modified DESC, title DESC" in discover_sql


def test_part_d_geography_drug_pairs_facade_and_direct_validation() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert f"d.title LIKE '{DCAT_TITLE}'" in validation["direct_sql"]
    assert "dist.format = 'CSV'" in validation["direct_sql"]
    assert "read_csv_auto(getvariable('cms_part_d_prescribers_geography_drug_csv_url'))" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        for column in table["columns_hint"]:
            assert column in sql
        assert "WHERE Prscrbr_Geo_Desc = 'Alaska'" in sql
        assert "AND Gnrc_Name = 'Semaglutide'" in sql
        assert "ORDER BY Brnd_Name" in sql


def test_part_d_metadata_warns_about_suppression_and_scope() -> None:
    table = _source()["tables"][0]
    warnings = "\n".join(table["warnings"]).casefold()

    assert "blank is not" in warnings
    assert "part d prescription drug claims only" in warnings
    assert "format csv" in warnings
    assert "2024-12-01" in warnings
