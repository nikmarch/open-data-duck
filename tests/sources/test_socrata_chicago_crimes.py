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
SAMPLE_URL = (
    "https://data.cityofchicago.org/resource/ijzp-q8t2.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=date%3E=%272024-01-01T00:00:00%27%20AND%20date%3C%272024-02-01T00:00:00%27"
    "%20AND%20community_area=%2732%27"
    "&$order=id&$limit=50000"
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
    assert f"read_csv_auto('{SAMPLE_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF};" in validation["odd_sql"]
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


def test_chicago_crimes_sample_uses_half_open_dates_and_quoted_text_area() -> None:
    assert "between" not in SAMPLE_URL
    assert "date%3E=%272024-01-01T00:00:00%27" in SAMPLE_URL
    assert "date%3C%272024-02-01T00:00:00%27" in SAMPLE_URL
    assert "community_area=%2732%27" in SAMPLE_URL
    assert "location," not in SAMPLE_URL
    assert "computed_region" not in SAMPLE_URL


def test_chicago_crimes_discovery_row_shape() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert "'crimes' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{SAMPLE_URL}' AS path" in discover_sql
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


def test_chicago_crimes_shares_chicago_namespace_without_table_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source.get("tables", [])
    ]
    assert sorted(refs) == [f"{NAMESPACE}.building_permits", TABLE_REF]
