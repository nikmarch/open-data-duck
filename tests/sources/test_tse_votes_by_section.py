from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "tse.votes_by_section"
NAMESPACE = "odd.tse.latest"
BASE_URL = "https://cdn.tse.jus.br/estatistica/sead/odsele/votacao_secao/"
DEFAULT_RELEASE = "x2024_AC"
DEFAULT_MEMBER_PATH = f"zip://{BASE_URL}votacao_secao_2024_AC.zip/votacao_secao_2024_AC.csv"
COLUMNS = [
    "DT_GERACAO", "HH_GERACAO", "ANO_ELEICAO", "CD_TIPO_ELEICAO", "NM_TIPO_ELEICAO", "NR_TURNO",
    "CD_ELEICAO", "DS_ELEICAO", "DT_ELEICAO", "TP_ABRANGENCIA", "SG_UF", "SG_UE", "NM_UE",
    "CD_MUNICIPIO", "NM_MUNICIPIO", "NR_ZONA", "NR_SECAO", "CD_CARGO", "DS_CARGO", "NR_VOTAVEL",
    "NM_VOTAVEL", "QT_VOTOS", "NR_LOCAL_VOTACAO", "SQ_CANDIDATO", "NM_LOCAL_VOTACAO",
    "DS_LOCAL_VOTACAO_ENDERECO",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows(release: str) -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_tse_votes_by_section_is_a_cc_by_zipfs_source_defaulting_to_acre_2024() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    assert "Tribunal Superior Eleitoral" in source["attribution"]
    assert "CC BY" in source["attribution"]
    assert source["release"]["latest"]["resolve_sql"].strip() == f"SELECT '{DEFAULT_RELEASE}' AS release;"
    assert source["release"]["latest"]["source_release"] == "2024_AC"
    assert source["release"]["latest"]["url"] == f"{BASE_URL}votacao_secao_2024_AC.zip"
    assert source["release"]["pinned"] == {"duckdb_setting": "tse_votes_by_section_release", "example": "x2024_SP"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["votes_by_section"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_tse_votes_by_section_validation_pair_pins_the_acre_2024_release() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    options = json.loads(_discovery_rows(DEFAULT_RELEASE)[0][4])

    assert table["ref"] == f"{NAMESPACE}.votes_by_section"
    assert validation["id"] == f"odd.tse.{DEFAULT_RELEASE}.votes_by_section"
    assert validation["release"] == DEFAULT_RELEASE
    assert validation["source_release"] == "2024_AC"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 10
    assert validation["order_by"] == ["NR_TURNO", "NR_VOTAVEL"]
    assert f"'{DEFAULT_MEMBER_PATH}'" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert "encoding = 'latin-1'" in validation["direct_sql"]
    assert "dateformat = '%d/%m/%Y'" in validation["direct_sql"]
    assert f"FROM {validation['id']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        # A section is unique only on municipality + zone + section; the pair filters all three.
        assert "CD_MUNICIPIO = 1392 AND NR_ZONA = 9 AND NR_SECAO = 11" in sql
        assert "DS_CARGO = 'Prefeito'" in sql
    for column, column_type in options["columns"].items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_tse_votes_by_section_discovery_is_safe_and_maps_release_to_one_state_file() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # The native validator rejects any semicolon before the terminator, so the
    # CSV delimiter is spelled as the JSON escape \u003b inside reader_options.
    assert discover_sql.rstrip().rstrip(";").count(";") == 0
    assert "\\u003b" in discover_sql

    [(name, reader, path, layer, reader_options)] = _discovery_rows(DEFAULT_RELEASE)
    assert (name, reader, path, layer) == ("votes_by_section", "read_csv", DEFAULT_MEMBER_PATH, None)
    options = json.loads(reader_options)
    assert options["header"] is True
    assert options["delim"] == ";"
    assert options["encoding"] == "latin-1"
    assert options["dateformat"] == "%d/%m/%Y"
    assert list(options["columns"]) == COLUMNS
    assert options["columns"]["QT_VOTOS"] == "BIGINT"
    assert (options["columns"]["DT_ELEICAO"], options["columns"]["DT_GERACAO"]) == ("DATE", "DATE")
    assert options["columns"]["SG_UE"] == "VARCHAR"

    # Every smoked election year resolves to the same-named CSV member; the UF is upper-cased.
    for release, expected in (
        ("x2022_sp", "votacao_secao_2022_SP.zip/votacao_secao_2022_SP.csv"),
        ("x2020_AC", "votacao_secao_2020_AC.zip/votacao_secao_2020_AC.csv"),
        ("x2018_MG", "votacao_secao_2018_MG.zip/votacao_secao_2018_MG.csv"),
    ):
        [(_, _, release_path, _, _)] = _discovery_rows(release)
        assert release_path == f"zip://{BASE_URL}{expected}"

    # Unsmoked years and malformed releases yield no table instead of a 404 path.
    for release in ("x2026_AC", "x2016_AC", "x2024_ACC", "2024_AC", "latest"):
        assert _discovery_rows(release) == []


def test_tse_votes_by_section_columns_hint_matches_reader_and_warns_about_release_and_sentinels() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows(DEFAULT_RELEASE)[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    assert table["rows_estimate"] == 156259
    assert table["rows_basis"] == "full"
    warnings = "\n".join(table["warnings"])
    assert "SET VARIABLE tse_votes_by_section_release" in warnings
    assert "x2024_AC" in warnings
    assert "(CD_MUNICIPIO, NR_ZONA, NR_SECAO)" in warnings
    assert "NR_TURNO" in warnings
    assert "VOTO BRANCO" in warnings and "VOTO NULO" in warnings
    assert "legenda" in warnings
    assert "IBGE" in warnings
    assert "candidate_votes_munzona" in warnings
    ask_for = "\n".join(table["ask_for"])
    assert "state" in ask_for and "election year" in ask_for
