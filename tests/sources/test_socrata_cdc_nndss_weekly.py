from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
TABLE_REF = "odd.cdc.latest.nndss_weekly"
SELECTED_COLUMNS = [
    "states",
    "year",
    "week",
    "label",
    "m1",
    "m1_flag",
    "m2",
    "m2_flag",
    "m3",
    "m3_flag",
    "m4",
    "m4_flag",
    "location1",
    "location2",
    "sort_order",
    "geocode",
]
API_TEMPLATE = (
    "https://data.cdc.gov/resource/x9gk-5huc.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where={where}&$order=sort_order"
)
DIRECT_SAMPLE_URL = (
    "https://data.cdc.gov/resource/x9gk-5huc.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=states=%27Alaska%27%20AND%20year=%272025%27&$order=sort_order&$limit=10000"
)
SAMPLE_WHERE = "WHERE states = 'Alaska'\n  AND year = '2025';"


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "socrata.cdc.nndss-weekly")


def test_cdc_nndss_weekly_declares_api_backed_soda_facade() -> None:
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
    assert source["license_url"] == "https://www.cdc.gov/other/agencymaterials.html"
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.cdc.gov/resource/x9gk-5huc.csv"
    assert source["discovery"]["namespace"] == "odd.cdc.latest"
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{API_TEMPLATE}' AS path" in source["discovery"]["discover_sql"]
    assert source["discovery"]["discover_sql"].count(";") == 1
    assert table["id"] == "nndss_weekly"
    assert table["ref"] == TABLE_REF
    assert "condition name (label) or condition family" in table["ask_for"]
    assert any("provisional" in warning for warning in table["warnings"])
    assert any("row_count=6307" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["row_count"]
    assert validation["limit"] == 1
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{DIRECT_SAMPLE_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    # The sample filter moved from the discovery URL into the validation pair's WHERE.
    assert f"FROM {TABLE_REF}\n{SAMPLE_WHERE}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "count(*) AS row_count" in sql
        assert "round(sum(TRY_CAST(m1 AS DOUBLE)), 1) AS m1_sum" in sql
        assert "count(*) FILTER (WHERE m1_flag IS NOT NULL) AS flagged_m1" in sql
    for fragment in [
        "national notifiable diseases surveillance system",
        "mmwr",
        "provisional",
        "sort_order",
        "m1_flag",
    ]:
        assert fragment in metadata


def test_cdc_nndss_weekly_api_block_pushes_year_and_keeps_text_columns() -> None:
    table = _load_source()["tables"][0]
    api = table["api"]

    assert api["dialect"] == "socrata"
    assert api["path"] == API_TEMPLATE
    assert "$limit" not in api["path"] and "$offset" not in api["path"]
    assert api["filters"]["year"] == {"type": "text", "required": True}
    assert [name for name, spec in api["filters"].items() if spec.get("required")] == ["year"]
    assert set(api["filters"]) == {"year", "states", "label"}
    assert all(spec["type"] == "text" for spec in api["filters"].values())
    assert list(api["columns"]) == SELECTED_COLUMNS
    # Suppression flags and zero-padded codes survive only as text.
    assert set(api["columns"].values()) == {"VARCHAR"}
    assert "rows_estimate" not in table


def test_cdc_nndss_weekly_pushed_filter_narrows_the_wide_window() -> None:
    pushed_filter = _load_source()["tables"][0]["pushed_filter"]

    assert pushed_filter["wide"] == "year = '2025' AND states = 'Alaska'"
    assert pushed_filter["narrow"].startswith(pushed_filter["wide"])
    assert "label = 'Pertussis'" in pushed_filter["narrow"]


def test_cdc_nndss_weekly_warnings_name_pushed_columns() -> None:
    warnings = "\n".join(_load_source()["tables"][0]["warnings"]).casefold()

    assert "filters sent to the api" in warnings
    for column in ("year", "states", "label"):
        assert column in warnings
    assert "refuses to run without a year filter" in warnings
    assert "parameterized socrata paging" not in warnings


def test_cdc_nndss_weekly_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    for column in SELECTED_COLUMNS:
        assert column in columns_hint


def test_cdc_nndss_weekly_shares_cdc_namespace_without_table_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    cdc_tables = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == "odd.cdc.latest"
        for table in source.get("tables", [])
    ]
    assert TABLE_REF in cdc_tables
    assert len(cdc_tables) == len(set(cdc_tables))
