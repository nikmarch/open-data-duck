from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "aneel.mmgd.installations"
NAMESPACE = "odd.aneel.latest"
REF = f"{NAMESPACE}.mmgd_installations"
PARQUET_URL = (
    "https://dadosabertos.aneel.gov.br/dataset/5e0fafd2-21b9-4d5b-b622-40438d40aba2/resource/"
    "cd29f6eb-e08d-4db7-b6fb-ed6e3b682d27/download/empreendimento-geracao-distribuida.parquet"
)
OWNER_COLUMNS = ["NumCPFCNPJ", "NomTitularEmpreendimento"]
# The 31 upstream columns in file order.
UPSTREAM_COLUMNS = [
    "DatGeracaoConjuntoDados", "AnmPeriodoReferencia", "NumCNPJDistribuidora", "SigAgente", "NomAgente",
    "CodClasseConsumo", "DscClasseConsumo", "CodSubGrupoTarifario", "DscSubGrupoTarifario", "CodUFibge",
    "SigUF", "CodRegiao", "NomRegiao", "CodMunicipioIbge", "NomMunicipio", "CodCEP", "SigTipoConsumidor",
    "NumCPFCNPJ", "CodEmpreendimento", "DthAtualizaCadastralEmpreend", "SigModalidadeEmpreendimento",
    "DscModalidadeHabilitado", "QtdUCRecebeCredito", "SigTipoGeracao", "DscFonteGeracao", "DscPorte",
    "MdaPotenciaInstaladaKW", "NomSubEstacao", "NumCoordESub", "NumCoordNSub", "NomTitularEmpreendimento",
]
FACADE_COLUMNS = [column for column in UPSTREAM_COLUMNS if column not in OWNER_COLUMNS]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def test_aneel_is_a_keyless_odbl_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://opendatacommons.org/licenses/odbl/1-0/"
    assert source["attribution"].startswith("Fonte: ANEEL")
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-url", "url": PARQUET_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["mmgd_installations"]


def test_aneel_is_classified_as_emerging_national_energy() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("energy", "emerging-national")


def test_aneel_warning_states_licence_attribution_and_share_alike() -> None:
    (table,) = _source()["tables"]
    (licence,) = [warning for warning in table["warnings"] if warning.startswith("License:")]
    assert "Open Database License (ODbL) 1.0" in licence
    assert "Fonte: ANEEL, Relação de empreendimentos de Mini e Micro Geração Distribuída" in licence
    assert "derived database that you publish must stay under ODbL 1.0" in licence


def test_aneel_facade_drops_owner_identifiers(tmp_path: Path) -> None:
    name, reader, path = _discovery_row()
    assert (name, reader) == ("mmgd_installations", "sql")
    assert ";" not in path
    assert not set(re.findall(r"[a-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert f"read_parquet('{PARQUET_URL}')" in path

    sample = tmp_path / "sample.parquet"
    con = duckdb.connect()
    columns = ", ".join(f"'x' AS {column}" for column in UPSTREAM_COLUMNS)
    con.execute(f"COPY (SELECT {columns}) TO '{sample}' (FORMAT parquet)")
    local_sql = path.replace(PARQUET_URL, str(sample))
    assert [row[0] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()] == FACADE_COLUMNS


def test_aneel_owner_identifiers_are_never_used_in_examples() -> None:
    (table,) = _source()["tables"]
    assert list(table["columns_hint"]) == FACADE_COLUMNS
    assert any(all(column in warning for column in OWNER_COLUMNS) for warning in table["warnings"])
    for validation in table["validations"]:
        for column in OWNER_COLUMNS:
            assert column not in validation["direct_sql"]
            assert column not in validation["odd_sql"]


def test_aneel_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["source_release_floats"] is True
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert f"FROM read_parquet('{PARQUET_URL}')\n" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_parquet" not in odd_sql
    assert direct_sql[direct_sql.index("WHERE SigUF") :] == odd_sql[odd_sql.index("WHERE SigUF") :]
