from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ssmsi.delinquance"
NAMESPACE = "odd.ssmsi_delinquance.latest"
RESOURCE = "https://www.data.gouv.fr/api/1/datasets/r/{}"
COMMUNES_ID = "604d71b8-337d-4869-9226-49e01bae87df"
DEPARTEMENTS_ID = "2b27a675-e3bf-41ef-a852-5fb9ab483967"
REGIONS_ID = "75753852-aca0-4c53-bfd4-a29513358d2f"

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


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_ssmsi_delinquance_is_an_open_licence_data_gouv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["authority"].startswith("Ministère de l'Intérieur")
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
    assert "SSMSI" in source["attribution"]
    assert "Licence Ouverte" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ssmsi_delinquance_discovery_uses_stable_resource_redirects() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char
    # and rejects any semicolon, so the CSV delimiter is spelled chr(59).
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = {row[0]: row for row in _discovery_rows()}
    assert set(rows) == {"communes", "departements", "regions"}
    assert rows["communes"] == ("communes", "read_parquet", RESOURCE.format(COMMUNES_ID))

    for name, resource_id in (("departements", DEPARTEMENTS_ID), ("regions", REGIONS_ID)):
        _, reader, path = rows[name]
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"read_csv('{RESOURCE.format(resource_id)}', delim = chr(59)" in path
        assert "decimal_separator = ','" in path
        assert "'taux_pour_mille': 'DOUBLE'" in path
        # The nested facade SQL must parse as one statement (no network: parse only).
        assert len(duckdb.connect().extract_statements(path)) == 1


def test_ssmsi_delinquance_tables_have_matching_validation_pairs() -> None:
    tables = _tables()
    assert list(tables) == ["communes", "departements", "regions"]

    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "https://www.data.gouv.fr/api/1/datasets/r/" in direct_sql
        assert direct_sql[direct_sql.index("WHERE") :] == odd_sql[odd_sql.index("WHERE") :]

    assert "VARCHAR" in tables["communes"]["columns_hint"]["CODGEO_2026"]
    assert "Code_departement" in tables["departements"]["columns_hint"]


def test_ssmsi_delinquance_warnings_cover_suppression_and_units() -> None:
    communes = "\n".join(_tables()["communes"]["warnings"])
    assert "ndiff" in communes
    assert "undercounts" in communes
    assert "never add different indicators" in communes
    assert "police_uk.street_crimes" in communes
    assert "comma decimal" in "\n".join(_tables()["departements"]["warnings"])
