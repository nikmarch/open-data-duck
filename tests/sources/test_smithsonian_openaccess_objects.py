from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "smithsonian.openaccess.objects"
NAMESPACE = "odd.smithsonian_openaccess.latest"
SHARD_URL = "https://smithsonian-open-access.s3-us-west-2.amazonaws.com/metadata/edan/nmah/00.txt"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_smithsonian_open_access_is_a_cc0_latest_ndjson_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/legalcode"
    assert "Smithsonian Institution" in source["authority"]
    assert "registry.opendata.aws/smithsonian-open-access" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == SHARD_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["objects"]


def test_smithsonian_objects_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.objects"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    assert f"read_json_auto('{SHARD_URL}', format = 'newline_delimited')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "content.descriptiveNonRepeating.metadata_usage.access AS access" in sql
        assert "title ILIKE '%telegraph%'" in sql
        assert "ORDER BY id" in sql
        assert "LIMIT 5" in sql


def test_smithsonian_discovery_reads_the_fixed_nmah_smoke_shard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'objects' AS name" in discover_sql
    assert "'read_json_auto' AS reader" in discover_sql
    assert f"'{SHARD_URL}' AS path" in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_smithsonian_columns_hint_covers_top_level_edan_columns() -> None:
    table = _source()["tables"][0]

    assert set(table["columns_hint"]) == {
        "id", "version", "unitCode", "linkedId", "type", "content", "url", "hash", "docSignature",
        "timestamp", "lastTimeUpdated", "title",
    }
    warnings = "\n".join(table["warnings"]).casefold()
    assert "fixed smoke shard" in warnings
    assert "metadata only" in warnings
    assert "5,169" in warnings
