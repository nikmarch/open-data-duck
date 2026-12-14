from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "noaa.ncei.climate-normals"
NAMESPACE = "odd.noaa_normals.latest"
MONTHLY_BASE = "https://www.ncei.noaa.gov/data/normals-monthly/1991-2020/access/"
ANNUAL_BASE = "https://www.ncei.noaa.gov/data/normals-annualseasonal/1991-2020/access/"
INVENTORY_URL = "https://www.ncei.noaa.gov/data/normals-monthly/1991-2020/doc/inventory_30yr.txt"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
TABLE_IDS = ["monthly_normals_by_station", "annual_seasonal_normals_by_station", "station_inventory"]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered(release: str) -> dict[str, tuple[str, str]]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.sql(sql).fetchall()  # type: ignore[union-attr]
    return {name: (reader, path) for name, reader, path in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_climate_normals_is_a_public_domain_station_selected_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.noaa.gov/information-policies-and-instructions/copyrights-and-credits"
    assert "Arguez" in source["attribution"]
    assert "endorsement" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["resolve_sql"] == "SELECT 'USW00094728' AS release;"
    assert source["release"]["pinned"]["duckdb_setting"] == "noaa_normals_stations"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == TABLE_IDS


def test_climate_normals_tables_have_matching_validation_pairs() -> None:
    for table in _source()["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "USW00094728"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "read_text" not in validation["odd_sql"]
        assert "LIMIT 5" in validation["direct_sql"] and "LIMIT 5" in validation["odd_sql"]

    monthly, annual, inventory = _source()["tables"]
    assert f"'{MONTHLY_BASE}USW00094728.csv'" in monthly["validations"][0]["direct_sql"]
    assert f"'{ANNUAL_BASE}USW00094728.csv'" in annual["validations"][0]["direct_sql"]
    assert f"'{INVENTORY_URL}'" in inventory["validations"][0]["direct_sql"]
    assert any("noaa_normals_stations" in warning for warning in monthly["warnings"])
    assert any("404" in warning for warning in monthly["warnings"])
    assert any("2,140 columns" in warning for warning in annual["warnings"])


def test_climate_normals_discovery_defaults_to_central_park_and_never_globs() -> None:
    rows = _discovered("USW00094728")

    assert list(rows) == TABLE_IDS
    assert all(reader == "sql" for reader, _ in rows.values())
    assert rows["monthly_normals_by_station"][1] == (
        f"SELECT * FROM read_csv(['{MONTHLY_BASE}USW00094728.csv'], header = true, union_by_name = true)"
    )
    assert rows["annual_seasonal_normals_by_station"][1] == (
        f"SELECT * FROM read_csv(['{ANNUAL_BASE}USW00094728.csv'], header = true, union_by_name = true)"
    )
    assert f"read_text('{INVENTORY_URL}')" in rows["station_inventory"][1]
    for _, path in rows.values():
        assert "*" not in path.replace("SELECT *", "")
        assert ";" not in path


def test_climate_normals_discovery_sanitizes_station_lists() -> None:
    rows = _discovered("usw00094728, USW00026451,,../x y*")
    monthly_path = rows["monthly_normals_by_station"][1]

    assert monthly_path == (
        "SELECT * FROM read_csv(["
        f"'{MONTHLY_BASE}USW00094728.csv', '{MONTHLY_BASE}USW00026451.csv', '{MONTHLY_BASE}XY.csv'"
        "], header = true, union_by_name = true)"
    )


def test_climate_normals_source_sql_avoids_native_blocked_tokens() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert discover_sql.strip().count(";") == 1
    assert not _tokens(discover_sql) & BLOCKED_SOURCE_SQL_TOKENS
    assert not _tokens(source["release"]["latest"]["resolve_sql"]) & BLOCKED_SOURCE_SQL_TOKENS
    for _, path in _discovered("USW00094728,USW00026451").values():
        assert not _tokens(path) & BLOCKED_SOURCE_SQL_TOKENS
        # Generated table SQL must parse as one SELECT statement.
        statements = duckdb.extract_statements(path)
        assert len(statements) == 1
        assert statements[0].type == duckdb.StatementType.SELECT
