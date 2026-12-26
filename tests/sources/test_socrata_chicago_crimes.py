from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.chicago.crimes"
NAMESPACE = "odd.chicago.latest"
TABLE_REF = f"{NAMESPACE}.crimes"
SELECTED_COLUMNS = [
    "id",
    "case_number",
    "date",
    "block",
    "iucr",
    "primary_type",
    "description",
    "location_description",
    "arrest",
    "domestic",
    "beat",
    "district",
    "ward",
    "community_area",
    "fbi_code",
    "x_coordinate",
    "y_coordinate",
    "latitude",
    "longitude",
    "year",
    "updated_on",
]
API_TEMPLATE = (
    "https://data.cityofchicago.org/resource/ijzp-q8t2.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where={where}&$order=id"
)
DIRECT_SAMPLE_URL = (
    "https://data.cityofchicago.org/resource/ijzp-q8t2.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=date%3E=%272024-01-01T00:00:00%27%20AND%20date%3C%272024-02-01T00:00:00%27"
    "%20AND%20community_area=%2732%27"
    "&$order=id&$limit=50000"
)
SAMPLE_WHERE = (
    "WHERE date >= TIMESTAMP '2024-01-01'\n"
    "  AND date < TIMESTAMP '2024-02-01'\n"
    "  AND community_area = 32;"
)
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_chicago_crimes_declares_bounded_soda_facade() -> None:
    source = _load_source()
    table = source["tables"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.chicago.gov/city/en/narr/foia/data_disclaimer.html"
    assert "ijzp-q8t2" in source["attribution"]
    assert "do not imply City endorsement" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.cityofchicago.org/resource/ijzp-q8t2.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert len(source["tables"]) == 1
    assert table["id"] == "crimes"
    assert table["ref"] == TABLE_REF


def test_chicago_crimes_validation_pair_matches() -> None:
    validation = _load_source()["tables"][0]["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["incidents"]
    assert validation["limit"] == 1
    assert f"read_csv_auto('{DIRECT_SAMPLE_URL}')" in validation["direct_sql"]
    # The sample filter moved from the discovery URL into the validation pair's WHERE.
    assert f"FROM {TABLE_REF}\n{SAMPLE_WHERE}" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]

    def _select_list(sql: str) -> str:
        return sql[sql.index("SELECT") : sql.index("FROM")]

    assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
    for fragment in [
        "count(*) AS incidents",
        "count(DISTINCT primary_type) AS crime_types",
        "FILTER (WHERE arrest) AS arrests",
        "FILTER (WHERE domestic) AS domestic_incidents",
    ]:
        assert fragment in validation["direct_sql"]


def test_chicago_crimes_direct_sample_uses_half_open_dates_and_quoted_text_area() -> None:
    assert "between" not in DIRECT_SAMPLE_URL
    assert "date%3E=%272024-01-01T00:00:00%27" in DIRECT_SAMPLE_URL
    assert "date%3C%272024-02-01T00:00:00%27" in DIRECT_SAMPLE_URL
    assert "community_area=%2732%27" in DIRECT_SAMPLE_URL
    assert "location," not in API_TEMPLATE
    assert "computed_region" not in API_TEMPLATE


def test_chicago_crimes_api_block_pushes_date_and_requires_it() -> None:
    table = _load_source()["tables"][0]
    api = table["api"]

    assert api["dialect"] == "socrata"
    assert api["path"] == API_TEMPLATE
    assert "$limit" not in api["path"] and "$offset" not in api["path"]
    assert api["filters"]["date"] == {"type": "timestamp", "required": True}
    assert [name for name, spec in api["filters"].items() if spec.get("required")] == ["date"]
    assert api["filters"]["community_area"]["type"] == "text"
    assert list(api["columns"]) == SELECTED_COLUMNS
    assert set(api["filters"]) <= set(api["columns"])
    assert "rows_estimate" not in table


def test_chicago_crimes_pushed_filter_narrows_the_wide_window() -> None:
    pushed_filter = _load_source()["tables"][0]["pushed_filter"]

    assert "community_area = 32" in pushed_filter["wide"]
    assert "community_area = 32" in pushed_filter["narrow"]
    assert "date < TIMESTAMP '2024-04-01'" in pushed_filter["wide"]
    assert "date < TIMESTAMP '2024-02-01'" in pushed_filter["narrow"]
    assert pushed_filter["narrow"] != pushed_filter["wide"]


def test_chicago_crimes_discovery_row_shape() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert "'crimes' AS name" in discover_sql
    assert "'open_data_api_query' AS reader" in discover_sql
    assert f"'{API_TEMPLATE}' AS path" in discover_sql
    assert discover_sql.count(";") == 1


def test_chicago_crimes_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so the URL must not contain blocked keywords."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_chicago_crimes_columns_hint_cover_selected_columns() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_chicago_crimes_warnings_cover_filters_and_sample() -> None:
    table = _load_source()["tables"][0]
    for item in [*table["ask_for"], *table["warnings"]]:
        assert isinstance(item, str)
        assert len(item) > 20
    warnings = "\n".join(table["warnings"]).casefold()
    assert "type-mismatch" in warnings
    assert "half-open" in warnings
    assert "not official ucr/nibrs" in warnings
    assert "incidents=692" in warnings
    assert "$limit" in warnings
    assert "filters sent to the api" in warnings
    for column in ("date", "primary_type", "community_area", "ward"):
        assert column in warnings


def test_chicago_crimes_shares_chicago_namespace_without_table_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source.get("tables", [])
    ]
    assert sorted(refs) == [f"{NAMESPACE}.building_permits", TABLE_REF]
