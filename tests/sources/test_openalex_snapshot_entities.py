from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "openalex.snapshot-entities"
NAMESPACE = "odd.openalex.latest"
BASE_URL = "https://openalex.s3.amazonaws.com/data/jsonl"
PINNED_PARTITIONS = {
    "works": f"{BASE_URL}/works/updated_date=2026-10-10/part_0072.gz",
    "institutions": f"{BASE_URL}/institutions/updated_date=2026-10-14/part_0000.gz",
    "sources": f"{BASE_URL}/sources/updated_date=2026-10-11/part_0000.gz",
    "topics": f"{BASE_URL}/topics/updated_date=2026-10-14/part_0000.gz",
    "publishers": f"{BASE_URL}/publishers/updated_date=2026-10-14/part_0000.gz",
    "funders": f"{BASE_URL}/funders/updated_date=2026-10-14/part_0000.gz",
}


def _registry() -> dict:
    return load_registry(REGISTRY_PATH)


def _source() -> dict:
    return next(source for source in _registry()["sources"] if source["id"] == SOURCE_ID)


def test_openalex_snapshot_entities_extends_the_authors_source_family() -> None:
    """The six new entities share the `odd.openalex.latest` namespace with the
    already-integrated `openalex.authors` source instead of inventing a second
    OpenAlex provider segment."""
    registry = _registry()
    authors = next(source for source in registry["sources"] if source["id"] == "openalex.authors")
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == authors["authority"]
    assert source["license_url"] == authors["license_url"]
    assert source["attribution"] == authors["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-s3-jsonl-smoke"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert authors["discovery"]["namespace"] == NAMESPACE

    table_ids = [table["id"] for table in source["tables"]]
    assert table_ids == ["works", "institutions", "sources", "topics", "publishers", "funders"]
    assert "authors" not in table_ids


def test_openalex_snapshot_entities_pin_one_partition_per_table() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.count("UNION ALL") == len(PINNED_PARTITIONS) - 1
    assert discover_sql.count("'read_json_auto' AS reader") == len(PINNED_PARTITIONS)

    for table in source["tables"]:
        table_id = table["id"]
        url = PINNED_PARTITIONS[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql

        validation = table["validations"][0]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["row_count"]
        assert validation["limit"] == 1
        assert f"read_json_auto('{url}')" in validation["direct_sql"]
        # The source PR gate runner has no cached httpfs; the direct control must install it.
        assert validation["direct_sql"].startswith("INSTALL httpfs;\nLOAD httpfs;")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "LOAD httpfs" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert "count(*) AS row_count" in sql
            assert "min(id) AS first_id" in sql


def test_openalex_snapshot_entities_warn_about_deltas_and_works_size() -> None:
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}

    for table in tables.values():
        warnings = "\n".join(table["warnings"]).casefold()
        assert "fixed" in warnings and "smoke sample" in warnings
        assert any(warning.startswith("Smoke sample:") for warning in table["warnings"])
        assert "entity type" in table["ask_for"]
        assert "limit" in table["ask_for"]
        for column in ("id", "updated_date"):
            assert column in table["columns_hint"]

    works_warnings = "\n".join(tables["works"]["warnings"]).casefold()
    assert "never glob all of works" in works_warnings
    assert "incremental deltas" in works_warnings
    assert "part number" in " ".join(tables["works"]["ask_for"])
    for column in ("doi", "title", "publication_year", "type", "cited_by_count", "open_access", "authorships", "referenced_works"):
        assert column in tables["works"]["columns_hint"]

    assert "works_count" in tables["institutions"]["columns_hint"]
    assert "ror" in tables["institutions"]["columns_hint"]
    assert "issn_l" in tables["sources"]["columns_hint"]
    assert "domain" in tables["topics"]["columns_hint"]
    assert "hierarchy_level" in tables["publishers"]["columns_hint"]
    assert "awards_count" in tables["funders"]["columns_hint"]
