from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "tse.campaign-finance"
TABLE_REF = "odd.tse.latest.candidate_receipts"
ZIP_URL = (
    "https://cdn.tse.jus.br/estatistica/sead/odsele/prestacao_contas/"
    "prestacao_de_contas_eleitorais_candidatos_2024.zip"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows(release: str) -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release).rstrip().rstrip(";")
    # The native validator rejects any semicolon before the terminator.
    assert ";" not in discover_sql
    return duckdb.connect().execute(discover_sql).fetchall()


def _reader_columns() -> dict[str, str]:
    [(_, _, sql)] = _discovery_rows("x2024_AC")
    return dict(re.findall(r"'([A-Z_]+)': '([A-Z0-9(),]+)'", sql))


def test_tse_campaign_finance_is_a_cc_by_zipfs_source_defaulting_to_acre() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "BR"}]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    assert "Tribunal Superior Eleitoral" in source["attribution"]
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'x2024_AC' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "tse_campaign_finance_release", "example": "x2024_SP"}
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]


def test_tse_campaign_finance_release_picks_one_state_member() -> None:
    for release, uf in (("x2024_AC", "AC"), ("x2024_sp", "SP")):
        [(name, reader, sql)] = _discovery_rows(release)
        assert (name, reader) == ("candidate_receipts", "sql")
        assert f"'zip://{ZIP_URL}/receitas_candidatos_2024_{uf}.csv'" in sql
        assert "decimal_separator = ','" in sql

    # No municipal elections in DF, no national member, no years with unmasked candidate CPFs.
    for release in ("x2024_DF", "x2024_BRASIL", "x2022_AC", "2024_AC", "latest"):
        assert _discovery_rows(release) == []


def test_tse_campaign_finance_types_keep_amounts_numeric_and_ids_lossless() -> None:
    columns = _reader_columns()

    assert len(columns) == 60
    assert columns["VR_RECEITA"] == "DECIMAL(18,2)"
    assert columns["DT_RECEITA"] == "DATE"
    # Same type as in the other TSE tables, so the join needs no cast.
    assert columns["SQ_CANDIDATO"] == "BIGINT"
    for column in ("SG_UE", "NR_CPF_CNPJ_DOADOR", "NR_CNPJ_PRESTADOR_CONTA", "CD_ESFERA_PARTIDARIA_DOADOR"):
        assert columns[column] == "VARCHAR"


def test_tse_campaign_finance_metadata_matches_the_reader_and_warns_about_traps() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    columns = _reader_columns()

    assert list(table["columns_hint"]) == list(columns)
    assert table["rows_estimate"] > 0
    assert validation["id"] == "odd.tse.x2024_AC.candidate_receipts"
    assert f"FROM {validation['id']}" in validation["odd_sql"]
    assert f"'zip://{ZIP_URL}/receitas_candidatos_2024_AC.csv'" in validation["direct_sql"]
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]

    warnings = "\n".join(table["warnings"])
    for trap in (
        "SET VARIABLE tse_campaign_finance_release",
        "SQ_RECEITA = -1",
        "count(DISTINCT SQ_RECEITA)",
        "Recursos de outros candidatos",
        "CD_TIPO_ELEICAO = 2",
        "Personal data",
        "IBGE",
    ):
        assert trap in warnings
