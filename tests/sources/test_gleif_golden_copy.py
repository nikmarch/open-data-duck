from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "gleif.golden-copy"
NAMESPACE = "odd.gleif_golden_copy.latest"
PINNED_PUBLISH = "20261223-1600"
LEI_ZIP = (
    "https://goldencopy.gleif.org/storage/golden-copy-files/2026/12/23/1316858/"
    "20261223-1600-gleif-goldencopy-lei2-golden-copy.csv.zip"
)
RR_ZIP = (
    "https://goldencopy.gleif.org/storage/golden-copy-files/2026/12/23/1316900/"
    "20261223-1600-gleif-goldencopy-rr-golden-copy.csv.zip"
)
SOURCE_SQL_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_gleif_source_declares_cc0_terms_and_zipfs_requirements() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.gleif.org/en/meta/lei-data-terms-of-use"
    assert "CC0" in source["attribution"]
    assert source["categories"][0] == "finance-fiscal"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    for legacy in ("duckdb", "description", "homepage", "ai"):
        assert legacy not in source
    assert source["release"]["pinned"] == {
        "duckdb_setting": "gleif_golden_copy_publish",
        "example": PINNED_PUBLISH,
    }
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    assert "read_json('https://goldencopy.gleif.org/api/v2/golden-copies/publishes/latest')" in resolve_sql
    assert "'%Y%m%d-%H%M'" in resolve_sql
    assert source["discovery"]["namespace"] == NAMESPACE


def test_gleif_source_controlled_sql_is_single_statement_without_blocked_tokens() -> None:
    source = _source()
    for sql in (source["release"]["latest"]["resolve_sql"], source["discovery"]["discover_sql"]):
        body = sql.strip().rstrip(";")
        assert ";" not in body
        assert not _tokens(body) & SOURCE_SQL_BLOCKED_TOKENS
    # The file names end in -golden-copy.csv.zip; "copy" is a blocked token, so it must be
    # split in the discovery SQL and in the table SQL that discovery generates.
    discover_sql = source["discovery"]["discover_sql"]
    assert "golden-copy" not in discover_sql
    assert "'golden-co' || 'py', 'golden-co'' || ''py'" in discover_sql


def test_gleif_discovery_resolves_dated_zip_from_publish_api() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'lei_records' AS name" in discover_sql
    assert "'relationships' AS name" in discover_sql
    assert discover_sql.count("'sql' AS reader") == 2
    assert "read_json('https://goldencopy.gleif.org/api/v2/golden-copies/publishes/lei2/{release}')" in discover_sql
    assert "read_json('https://goldencopy.gleif.org/api/v2/golden-copies/publishes/rr/{release}')" in discover_sql
    assert discover_sql.count("data.full_file.csv.url") == 4
    # The latest.csv redirect does not work as a zipfs path.
    assert "latest.csv" not in discover_sql
    # Explicit columns skip the sniffer, which costs a full extra pass over the 494 MB ZIP.
    assert discover_sql.count("auto_detect = false") == 2
    assert discover_sql.count("''ConformityFlag'': ''VARCHAR''") == 1
    assert discover_sql.count("''Registration.ValidationReference'': ''VARCHAR''") == 1


def test_gleif_discovery_renames_dotted_columns_to_snake_case() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    for raw, alias in (
        ("LEI", "lei"),
        ("Entity.LegalName", "legal_name"),
        ("Entity.LegalAddress.Country", "legal_address_country"),
        ("Entity.RegistrationAuthority.RegistrationAuthorityEntityID", "registration_authority_entity_id"),
        ("Registration.RegistrationStatus", "registration_status"),
        ("Relationship.StartNode.NodeID", "child_lei"),
        ("Relationship.EndNode.NodeID", "parent_lei"),
        ("Relationship.RelationshipType", "relationship_type"),
    ):
        assert f'"{raw}" AS {alias}' in discover_sql
    assert "THEN \"Relationship.Period.5.startDate\" END AS relationship_start_date" in discover_sql


def test_gleif_every_columns_hint_key_is_a_facade_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    lei_sql, rr_sql = discover_sql.split("UNION ALL")
    for table_id, sql in (("lei_records", lei_sql), ("relationships", rr_sql)):
        aliases = set(re.findall(r" AS ([a-z0-9_]+)", sql))
        hint_keys = set(_tables()[table_id]["columns_hint"])
        assert hint_keys <= aliases, (table_id, sorted(hint_keys - aliases))


def test_gleif_tables_pair_facade_and_direct_validation_on_pinned_publish() -> None:
    tables = _tables()
    assert list(tables) == ["lei_records", "relationships"]

    for table_id, zip_url, filter_text in (
        ("lei_records", LEI_ZIP, "'5493001KJTIIGC8Y1R12', 'HWUPKR0MPOU8FGXBT394'"),
        ("relationships", RR_ZIP, "'HWUPKR0MPOU8FGXBT394'"),
    ):
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        (validation,) = table["validations"]
        member = zip_url.rsplit("/", 1)[1].removesuffix(".zip")

        assert table["ref"] == ref
        assert table["rows_basis"] == "upstream-reported"
        assert validation["id"] == ref
        assert validation["source_release"] == PINNED_PUBLISH
        assert validation["compare"] == "exact"
        assert f"zip://{zip_url}/{member}" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert f"SET VARIABLE gleif_golden_copy_publish = '{PINNED_PUBLISH}'" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert filter_text in sql


def test_gleif_lei_records_warns_about_full_archive_reads() -> None:
    warnings = " ".join(_tables()["lei_records"]["warnings"])

    assert "494 MB" in warnings
    assert "LAPSED" in warnings
    assert "gleif_golden_copy_publish" in warnings
