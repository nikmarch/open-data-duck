from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "datagouv.elections"
NAMESPACE = "odd.elections_fr.latest"
BUCKET = "https://data-pipeline-open.s3.sbg.io.cloud.ovh.net/elections/"

BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_datagouv_elections_is_an_open_licence_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert "Ministère de l'Intérieur" in source["authority"]
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
    assert "Licence Ouverte" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_datagouv_elections_discovery_reads_the_two_parquet_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert sorted(rows) == [
        ("candidate_results", "read_parquet", f"{BUCKET}candidats_results.parquet"),
        ("general_results", "read_parquet", f"{BUCKET}general_results.parquet"),
    ]


def test_datagouv_elections_tables_have_matching_validation_pairs() -> None:
    tables = _tables()
    assert list(tables) == ["candidate_results", "general_results"]

    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert {"id_election", "id_brut_miom", "code_commune", "code_bv"} <= set(table["columns_hint"])
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert BUCKET in direct_sql
        # Validations must use a closed past round; the files grow in place.
        assert "id_election = '2022_pres_t2'" in odd_sql
        assert direct_sql[direct_sql.index("WHERE") :] == odd_sql[odd_sql.index("WHERE") :]


def test_datagouv_elections_warnings_cover_round_filter_and_join() -> None:
    candidate = "\n".join(_tables()["candidate_results"]["warnings"])
    assert "Always filter id_election" in candidate
    assert "id_election + id_brut_miom" in candidate
    assert "nuance is NULL" in candidate
    assert "ssmsi.delinquance" in candidate
    assert "Always filter id_election" in "\n".join(_tables()["general_results"]["warnings"])
