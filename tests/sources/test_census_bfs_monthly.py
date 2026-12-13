from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
CSV_URL = "https://www.census.gov/econ/bfs/csv/bfs_monthly.csv"
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
ALL_COLUMNS = ["sa", "naics_sector", "series", "geo", "year", *MONTHS]
SELECTED_COLUMNS = "sa, naics_sector, series, geo, year, jan, feb, mar"
SERIES_FILTER = (
    "WHERE sa = 'A' AND naics_sector = 'TOTAL' AND series = 'BA_BA' AND geo = 'AK'\n"
    "  AND year BETWEEN 2020 AND 2024"
)
BLOCKED_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete", "copy",
    "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "census.bfs-monthly")


def test_census_bfs_declares_monthly_csv_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert "release date" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-monthly-csv", "url": CSV_URL}
    assert source["discovery"]["namespace"] == "odd.census_bfs.latest"
    assert "'read_csv' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{CSV_URL}' AS path" in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "bfs_monthly"
    assert table["ref"] == "odd.census_bfs.latest.bfs_monthly"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["year"]
    assert validation["limit"] == 5
    assert f"read_csv('{CSV_URL}', header = true)" in validation["direct_sql"]
    assert "FROM odd.census_bfs.latest.bfs_monthly" in validation["odd_sql"]
    assert "read_csv(" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert SERIES_FILTER in sql
        assert "ORDER BY year" in sql
        assert "LIMIT 5" in sql


def test_census_bfs_reader_options_are_valid_json() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    assert json.loads(discover_sql[start:end]) == {"header": True}


def test_census_bfs_discover_sql_avoids_native_blocked_tokens() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")


def test_census_bfs_columns_hint_cover_every_column() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == ALL_COLUMNS
    assert "TRY_CAST" in columns_hint["jan"]
    assert "geo = 'US'" in columns_hint["naics_sector"]
    for code in ("BA_BA", "BA_HBA", "BF_SBF4Q", "BF_DUR8Q"):
        assert code in columns_hint["series"]


def test_census_bfs_ask_for_and_warnings_are_whole_strings() -> None:
    table = _load_source()["tables"][0]
    assert len(table["ask_for"]) == 6
    assert len(table["warnings"]) == 7
    for item in table["ask_for"] + table["warnings"]:
        assert isinstance(item, str)
    for warning in table["warnings"]:
        assert len(warning) > 60, warning
    warnings = "\n".join(table["warnings"])
    assert "UNPIVOT" in warnings
    assert "TRY_CAST" in warnings
    assert "revises history" in warnings
    assert "37,345 rows" in warnings
