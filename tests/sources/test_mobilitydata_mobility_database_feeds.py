from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mobilitydata.mobility-database.feeds"
NAMESPACE = "odd.mobilitydata_mobility_database.latest"
CSV_URL = "https://files.mobilitydatabase.org/feeds_v2.csv"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_mobility_database_is_a_cc0_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/legalcode"
    assert "MobilityData" in source["authority"]
    assert "provider's terms" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["feeds"]


def test_mobility_database_feeds_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.feeds"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    assert f"read_csv('{CSV_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert '"location.country_code" AS country_code' in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "ORDER BY id" in validation[sql_field]
        assert "LIMIT 5" in validation[sql_field]
        assert "status = 'active'" in validation[sql_field]


def test_mobility_database_discovery_renames_dotted_columns_and_hides_contact_email() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'sql' AS reader" in discover_sql
    assert f"read_csv(''{CSV_URL}'', header = true, all_varchar = true)" in discover_sql
    assert discover_sql.count(";") == 1
    assert "feed_contact_email" not in discover_sql
    for upstream, alias in [
        ("location.country_code", "country_code"),
        ("urls.direct_download", "direct_download"),
        ("urls.license", "license_url"),
        ("location.bounding_box.minimum_latitude", "bbox_min_lat"),
        ("redirect.id", "redirect_id"),
    ]:
        assert f'"{upstream}"' in discover_sql
        assert f"AS {alias}" in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_mobility_database_columns_hint_uses_facade_column_names() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]

    for column in [
        "id", "data_type", "entity_type", "country_code", "subdivision_name", "municipality", "provider",
        "is_official", "direct_download", "authentication_type", "latest_url", "license_url",
        "bbox_min_lat", "bbox_max_lon", "status", "redirect_id",
    ]:
        assert column in hints
    assert all("." not in column for column in hints)
    assert "feed_contact_email" not in hints

    warnings = "\n".join(table["warnings"]).casefold()
    assert "not cc0" in warnings
    assert "8,137" in warnings
