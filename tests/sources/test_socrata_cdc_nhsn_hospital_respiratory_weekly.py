from __future__ import annotations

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
API_TEMPLATE = (
    "https://data.cdc.gov/resource/ua7e-t2fy.csv"
    "?$select=" + ",".join(SELECTED_COLUMNS) + "&$where={where}&$order=weekendingdate,jurisdiction"
)
DIRECT_SAMPLE_URL = (
    "https://data.cdc.gov/resource/ua7e-t2fy.csv"
    "?$select=" + ",".join(SELECTED_COLUMNS)
    + "&$where=weekendingdate%20between%20%272025-01-04T00:00:00%27%20and%20%272025-12-27T00:00:00%27"
    "&$order=weekendingdate,jurisdiction&$limit=10000"
)
SAMPLE_WHERE = "WHERE weekendingdate >= TIMESTAMP '2025-01-01'\n  AND weekendingdate < TIMESTAMP '2026-01-01'"


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_nhsn_hospital_respiratory_weekly_declares_api_backed_socrata_facade() -> None:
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
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{API_TEMPLATE}' AS path" in source["discovery"]["discover_sql"]
    assert source["discovery"]["discover_sql"].count(";") == 1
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
    assert f"'{DIRECT_SAMPLE_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    # The direct side casts the text export so it matches the facade's TIMESTAMP column.
    assert "CAST(weekendingdate AS TIMESTAMP) AS weekendingdate" in validation["direct_sql"]
    # The calendar-year window moved from the discovery URL into the facade WHERE.
    assert f"FROM {TABLE_REF}\n{SAMPLE_WHERE}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS[1:]) in sql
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


def test_nhsn_hospital_respiratory_weekly_api_block_pushes_week_and_jurisdiction() -> None:
    table = _load_source()["tables"][0]
    api = table["api"]

    assert api["dialect"] == "socrata"
    assert api["path"] == API_TEMPLATE
    assert "$limit" not in api["path"] and "$offset" not in api["path"]
    assert api["filters"] == {
        "weekendingdate": {"type": "timestamp"},
        "jurisdiction": {"type": "text"},
    }
    # Small table (~22k rows): no required filter, a bare SELECT reads the whole table.
    assert not any(spec.get("required") for spec in api["filters"].values())
    assert list(api["columns"]) == SELECTED_COLUMNS
    assert api["columns"]["weekendingdate"] == "TIMESTAMP"
    assert {api["columns"][column] for column in SELECTED_COLUMNS[1:]} == {"VARCHAR"}
    assert "rows_estimate" not in table


def test_nhsn_hospital_respiratory_weekly_pushed_filter_narrows_the_wide_window() -> None:
    pushed_filter = _load_source()["tables"][0]["pushed_filter"]

    assert pushed_filter["wide"] == (
        "weekendingdate >= TIMESTAMP '2025-01-01' AND weekendingdate < TIMESTAMP '2026-01-01'"
    )
    assert pushed_filter["narrow"].startswith(pushed_filter["wide"])
    assert "jurisdiction = 'AK'" in pushed_filter["narrow"]


def test_nhsn_hospital_respiratory_weekly_warnings_name_pushed_columns() -> None:
    warnings = "\n".join(_load_source()["tables"][0]["warnings"]).casefold()

    assert "filters sent to the api" in warnings
    for column in ("weekendingdate", "jurisdiction"):
        assert column in warnings
    assert "no where reads the whole table" in warnings
    assert "parameterized socrata paging" not in warnings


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
