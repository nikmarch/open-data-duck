from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "epa.tri.basic-data-files"
TABLE_REF = "odd.epa_tri.latest.basic_releases"
PINNED_URL = "https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download/2024_AK/csv"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_epa_tri_declares_per_year_geography_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://edg.epa.gov/EPA_Data_License.html"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["pinned"] == {"duckdb_setting": "epa_tri_release", "example": "2024_AK"}
    assert source["discovery"]["namespace"] == "odd.epa_tri.latest"

    assert table["id"] == "basic_releases"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "2024_AK"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["on_site_release_total DESC", "trifd", "chemical"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{PINNED_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "SET VARIABLE epa_tri_release = '2024_AK';" in validation["odd_sql"]


def test_epa_tri_validation_pair_downloads_whole_files_without_a_user_set() -> None:
    """Envirofacts answers DuckDB's HEAD probe with HTTP 500. The direct control sets
    force_download; the facade gets it from discovery.force_download (#1434)."""
    assert _source()["discovery"]["force_download"] is True
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert "INSTALL httpfs;" in validation["direct_sql"]
    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]
    assert "force_download" not in "\n".join(table["warnings"])


def test_epa_tri_discovery_substitutes_year_and_geography_release() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'read_csv_auto' AS reader" in discover_sql
    assert (
        "'https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download/{release}/csv' AS path" in discover_sql
    )
    assert discover_sql.count("{release}") == 1
    for example in [source["release"]["pinned"]["example"], "2025_US"]:
        assert re.fullmatch(r"(19|20)\d{2}_[A-Z]{2}", example)


def test_epa_tri_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    """The native validator tokenizes source SQL on non-alphanumerics and rejects
    blocked tokens even inside string literals."""
    source = _source()
    for sql in [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]]:
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
        assert ";" not in sql.strip().rstrip(";")


def test_epa_tri_latest_release_is_registry_recorded_national_year() -> None:
    source = _source()
    latest = source["release"]["latest"]
    assert latest["url"].endswith("/mv_tri_basic_download/2025_US/csv")

    with duckdb.connect() as connection:
        assert connection.execute(latest["resolve_sql"]).fetchone() == ("2025_US",)
        discovered = connection.execute(
            source["discovery"]["discover_sql"].replace("{release}", "2025_US")
        ).fetchall()
    assert discovered == [("basic_releases", "read_csv_auto", latest["url"])]


def test_epa_tri_columns_hint_uses_published_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a header exactly as EPA publishes it."""
    table = _source()["tables"][0]
    hints = table["columns_hint"]

    for column in [
        "1. YEAR",
        "2. TRIFD",
        "3. FRS ID",
        "8. ST",
        "12. LATITUDE",
        "13. LONGITUDE",
        "17. STANDARD PARENT CO NAME",
        "37. CHEMICAL",
        "40. CAS#",
        "48. PFAS",
        "51. UNIT OF MEASURE",
        "66. ON-SITE RELEASE TOTAL",
        "108. TOTAL RELEASES",
    ]:
        assert column in hints
    for column in hints:
        assert re.fullmatch(r"\d{1,3}\. .+", column)

    warnings = "\n".join(table["warnings"]).casefold()
    assert "set variable epa_tri_release" in warnings
    assert "grams" in warnings
    assert "self-reported" in warnings
    assert "preliminary" in warnings
    assert "public domain" in warnings
