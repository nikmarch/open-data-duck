from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "argo_gdac.index"
NAMESPACE = "odd.argo_gdac.latest"
PROFILE_URL = "https://data-argo.ifremer.fr/ar_index_global_prof.txt.gz"
META_URL = "https://data-argo.ifremer.fr/ar_index_global_meta.txt.gz"
PROFILE_COLUMNS = [
    "file",
    "date",
    "latitude",
    "longitude",
    "ocean",
    "profiler_type",
    "institution",
    "date_update",
]
META_COLUMNS = ["file", "profiler_type", "institution", "date_update"]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_argo_gdac_is_a_cc_by_rolling_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Ifremer" in source["authority"]
    assert "10.17882/42182" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == PROFILE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["profile_index", "float_meta_index"]


def test_argo_gdac_discovery_skips_comment_header_for_both_files() -> None:
    """Both index files start with eight '#' comment lines above the CSV
    header, so the facade must bind skip = 8 like the direct control SQL."""
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'profile_index' AS name" in discover_sql
    assert "'float_meta_index' AS name" in discover_sql
    assert discover_sql.count("'read_csv' AS reader") == 2
    assert f"'{PROFILE_URL}' AS path" in discover_sql
    assert f"'{META_URL}' AS path" in discover_sql
    assert discover_sql.count("'{\"skip\":8,\"header\":true}' AS reader_options") == 2
    assert json.loads('{"skip":8,"header":true}') == {"skip": 8, "header": True}
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_argo_gdac_validation_pairs_are_pinned_to_historical_floats() -> None:
    for table_id, url, pin in (
        ("profile_index", PROFILE_URL, "file LIKE 'coriolis/6902746/profiles/%'"),
        ("float_meta_index", META_URL, "file LIKE 'coriolis/690274%'"),
    ):
        table = _tables()[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert f"read_csv('{url}', skip = 8, header = true)" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert pin in sql
            assert "LIMIT 5" in sql


def test_argo_gdac_columns_hint_matches_published_headers() -> None:
    """The source-contract canary checks columns_hint keys against the live
    schema, so they must be exactly the published CSV header names."""
    tables = _tables()
    assert list(tables["profile_index"]["columns_hint"]) == PROFILE_COLUMNS
    assert list(tables["float_meta_index"]["columns_hint"]) == META_COLUMNS

    warnings = "\n".join(tables["profile_index"]["warnings"]).casefold()
    assert "59 mb" in warnings
    assert "netcdf" in warnings
    assert "yyyymmddhhmiss" in warnings
    assert "skip = 8" in warnings
    assert "split_part" in warnings
