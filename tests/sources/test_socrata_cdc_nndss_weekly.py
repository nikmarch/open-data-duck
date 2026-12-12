from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = (
    "https://data.cdc.gov/resource/x9gk-5huc.csv"
    "?$select=states,year,week,label,m1,m1_flag,m2,m2_flag,m3,m3_flag,m4,m4_flag,location1,location2,sort_order,geocode"
    "&$where=states=%27Alaska%27%20AND%20year=%272025%27&$order=sort_order&$limit=10000"
)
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


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "socrata.cdc.nndss-weekly")


def test_cdc_nndss_weekly_declares_bounded_soda_facade() -> None:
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
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "nndss_weekly"
    assert table["ref"] == "odd.cdc.latest.nndss_weekly"
    assert "condition name (label) or condition family" in table["ask_for"]
    assert any("provisional" in warning for warning in table["warnings"])
    assert any("row_count=6307" in warning for warning in table["warnings"])
    assert any("all_varchar" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["row_count"]
    assert validation["limit"] == 1
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert "FROM odd.cdc.latest.nndss_weekly" in validation["odd_sql"]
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


def test_cdc_nndss_weekly_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "all_varchar": True}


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
    assert "odd.cdc.latest.nndss_weekly" in cdc_tables
    assert len(cdc_tables) == len(set(cdc_tables))
