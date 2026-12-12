from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.cdc.nhsn-hospital-respiratory-weekly"
TABLE_REF = "odd.cdc.latest.nhsn_hospital_respiratory_weekly"
SELECTED_COLUMNS = [
    "weekendingdate",
    "jurisdiction",
    "numinptbeds",
    "numinptbedsocc",
    "numicubeds",
    "numicubedsocc",
    "totalconfc19newadm",
    "totalconfflunewadm",
    "totalconfrsvnewadm",
    "pctinptbedsocc",
    "pcticubedsocc",
]
SAMPLE_URL = (
    "https://data.cdc.gov/resource/ua7e-t2fy.csv"
    "?$select=" + ",".join(SELECTED_COLUMNS)
    + "&$where=weekendingdate%20between%20%272025-01-04T00:00:00%27%20and%20%272025-12-27T00:00:00%27"
    "&$order=weekendingdate,jurisdiction&$limit=10000"
)


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_nhsn_hospital_respiratory_weekly_declares_bounded_socrata_facade() -> None:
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
    assert source["license_url"].startswith("https://data.cdc.gov/Public-Health-Surveillance/")
    assert "public domain" in source["attribution"].casefold()
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.cdc.gov/resource/ua7e-t2fy.csv"
    assert source["discovery"]["namespace"] == "odd.cdc.latest"
    assert "'nhsn_hospital_respiratory_weekly' AS name" in source["discovery"]["discover_sql"]
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "nhsn_hospital_respiratory_weekly"
    assert table["ref"] == TABLE_REF
    assert "week-ending date range" in table["ask_for"]
    assert any("3484 rows" in warning for warning in table["warnings"])
    assert any("voluntary between May 2024 and November 2024" in warning for warning in table["warnings"])
    assert any("double count" in warning for warning in table["warnings"])
    assert any("all_varchar = true" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["weekendingdate", "jurisdiction"]
    assert validation["limit"] == 5
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY weekendingdate, jurisdiction" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national healthcare safety network",
        "inpatient",
        "icu",
        "covid-19",
        "influenza",
        "rsv",
        "weekendingdate",
        "jurisdiction",
    ]:
        assert fragment in metadata


def test_nhsn_hospital_respiratory_weekly_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "all_varchar": True}


def test_nhsn_hospital_respiratory_weekly_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS


def test_nhsn_hospital_respiratory_weekly_shares_cdc_namespace_without_ref_collisions() -> None:
    registry = load_registry(REGISTRY_PATH)
    cdc_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == "odd.cdc.latest"
        for table in source["tables"]
        if table.get("ref")
    ]
    assert TABLE_REF in cdc_refs
    assert len(cdc_refs) == len(set(cdc_refs))
