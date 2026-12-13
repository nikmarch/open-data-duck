from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ban.adresses"
NAMESPACE = "odd.ban.latest"
CSV_URL = "https://adresse.data.gouv.fr/data/ban/adresses/latest/csv/adresses-75.csv.gz"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_ban_is_an_etalab_licensed_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence"
    assert "Base Adresse Nationale" in source["authority"]
    assert "Licence Ouverte" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["adresses_75"]


def test_ban_adresses_validation_pair_targets_paris_file() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.adresses_75"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    assert f"read_csv('{CSV_URL}', delim = ';', header = true, all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE code_postal = '75001' AND nom_voie = 'Rue de Rivoli'" in validation[sql_field]
        assert "ORDER BY id" in validation[sql_field]
        assert "LIMIT 5" in validation[sql_field]


def test_ban_discovery_keeps_codes_as_text_and_passes_native_sql_validator() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'sql' AS reader" in discover_sql
    assert f"read_csv(''{CSV_URL}'', delim = chr(59), header = true, all_varchar = true)" in discover_sql
    # The native validator rejects semicolons even inside string literals.
    assert discover_sql.count(";") == 1
    assert "TRY_CAST(code_postal" not in discover_sql
    assert "TRY_CAST(code_insee" not in discover_sql
    for column in ("numero", "x", "y", "lon", "lat", "certification_commune"):
        assert f"TRY_CAST({column} AS" in discover_sql

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_ban_table_hints_and_warnings() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]

    assert len(hints) == 23
    for column in ("id", "numero", "rep", "nom_voie", "code_postal", "code_insee", "lon", "lat", "cad_parcelles"):
        assert column in hints
    warnings = "\n".join(table["warnings"])
    assert "adresses-france.csv.gz" in warnings
    assert "DVF" in warnings
    assert "152,628" in warnings
