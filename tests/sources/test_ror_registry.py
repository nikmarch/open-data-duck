from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ror.registry"
TABLE_REF = "odd.ror.latest.organizations"
PINNED_RECORD = "24378467"
PINNED_MEMBER = (
    f"zip://https://zenodo.org/records/{PINNED_RECORD}/files/"
    "v2.16-2026-11-19-ror-data.zip/v2.16-2026-11-19-ror-data.csv"
)
SOURCE_SQL_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_ror_source_declares_cc0_zenodo_zipfs_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "CC0" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    for legacy in ("duckdb", "description", "homepage", "ai"):
        assert legacy not in source
    assert source["release"]["pinned"] == {"duckdb_setting": "ror_release", "example": PINNED_RECORD}
    assert "zenodo.org/api/communities/ror-data/records?sort=newest&size=1" in source["release"]["latest"]["resolve_sql"]
    assert source["discovery"]["namespace"] == "odd.ror.latest"


def test_ror_source_controlled_sql_avoids_blocked_tokens() -> None:
    source = _source()
    for sql in (source["release"]["latest"]["resolve_sql"], source["discovery"]["discover_sql"]):
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & SOURCE_SQL_BLOCKED_TOKENS


def test_ror_discovery_reads_csv_member_from_zenodo_download_url() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'organizations' AS name" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    # zipfs needs the human download URL; the /api/.../content URL fails to find the central directory.
    assert "'zip://https://zenodo.org/records/{release}/files/'" in discover_sql
    assert "/content" not in discover_sql
    assert "read_json_auto('https://zenodo.org/api/records/{release}')" in discover_sql
    assert "-ror-data.zip" in discover_sql


def test_ror_organizations_table_pairs_facade_and_direct_validation() -> None:
    (table,) = _source()["tables"]
    (validation,) = table["validations"]

    assert table["id"] == "organizations"
    assert table["ref"] == TABLE_REF
    for column in ("id", "status", "types", "names.types.ror_display", "locations.geonames_details.country_code"):
        assert column in table["columns_hint"]
    assert any("double-quote" in warning for warning in table["warnings"])
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == PINNED_RECORD
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert PINNED_MEMBER in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert f"SET VARIABLE ror_release = '{PINNED_RECORD}'" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "\"locations.geonames_details.country_code\" = 'IS'" in sql
        assert "status = 'active'" in sql
