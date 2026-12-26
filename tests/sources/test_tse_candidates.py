from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "tse.candidates"
TABLE_REF = "odd.tse.latest.candidates"
ZIP_URL = "https://cdn.tse.jus.br/estatistica/sead/odsele/consulta_cand/consulta_cand_2024.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/consulta_cand_2024_BRASIL.csv"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().rstrip(";")
    # The native validator rejects any semicolon before the terminator.
    assert ";" not in discover_sql
    [row] = duckdb.connect().execute(discover_sql).fetchall()
    return row


def test_tse_candidates_is_a_cc_by_zipfs_source() -> None:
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
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]


def test_tse_candidates_discovery_reads_the_national_member_with_pinned_types() -> None:
    name, reader, path, layer, reader_options = _discovery_row()
    options = json.loads(reader_options)
    columns = options.pop("columns")

    assert (name, reader, path, layer) == ("candidates", "read_csv", MEMBER_PATH, None)
    assert options == {"header": True, "delim": ";", "encoding": "latin-1", "dateformat": "%d/%m/%Y"}
    assert len(columns) == 51
    # Same type as in the TSE votes tables, so the join needs no cast.
    assert columns["SQ_CANDIDATO"] == "BIGINT"
    assert columns["DT_NASCIMENTO"] == "DATE"
    # Leading zeros or '#NULO' sentinels: a numeric type would lose data or fail.
    for column in ("SG_UE", "CD_COR_RACA", "NR_TITULO_ELEITORAL_CANDIDATO", "NR_CNPJ_CANDIDATO"):
        assert columns[column] == "VARCHAR"


def test_tse_candidates_metadata_matches_the_reader_and_warns_about_traps() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    columns = json.loads(_discovery_row()[4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    assert table["rows_estimate"] > 0
    assert validation["id"] == TABLE_REF
    assert MEMBER_PATH in validation["direct_sql"]
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]

    warnings = "\n".join(table["warnings"])
    for trap in ("count(DISTINCT SQ_CANDIDATO)", "LIKE 'ELEITO%'", "CD_TIPO_ELEICAO = 2", "'#NE'", "Personal data", "IBGE"):
        assert trap in warnings
