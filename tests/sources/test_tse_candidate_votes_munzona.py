from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "tse.candidate_votes_munzona"
NAMESPACE = "odd.tse.x2024"
ZIP_URL = "https://cdn.tse.jus.br/estatistica/sead/odsele/votacao_candidato_munzona/votacao_candidato_munzona_2024.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/votacao_candidato_munzona_2024_BRASIL.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_tse_is_a_pinned_2024_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "http://www.opendefinition.org/licenses/cc-by"
    assert "Tribunal Superior Eleitoral" in source["attribution"]
    assert "CC BY" in source["attribution"]
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["candidate_votes_munzona"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_tse_validation_pair_reads_the_same_zip_member_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    options = json.loads(_discovery_rows()[0][4])

    assert table["ref"] == f"{NAMESPACE}.candidate_votes_munzona"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"'{MEMBER_PATH}'" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert "encoding = 'latin-1'" in validation["direct_sql"]
    assert "dateformat = '%d/%m/%Y'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    assert "NR_TURNO = 2" in validation["odd_sql"]
    for column, column_type in options["columns"].items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_tse_discovery_row_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # The native validator rejects any semicolon before the terminator, so the
    # CSV delimiter is spelled as the JSON escape \u003b inside reader_options.
    assert discover_sql.rstrip().rstrip(";").count(";") == 0
    assert "\\u003b" in discover_sql

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("candidate_votes_munzona", "read_csv", MEMBER_PATH, None)
    options = json.loads(reader_options)
    assert options["header"] is True
    assert options["delim"] == ";"
    assert options["encoding"] == "latin-1"
    assert options["dateformat"] == "%d/%m/%Y"
    columns = options["columns"]
    assert len(columns) == 50
    assert (columns["DT_ELEICAO"], columns["DT_GERACAO"]) == ("DATE", "DATE")
    assert columns["QT_VOTOS_NOMINAIS"] == "BIGINT"
    assert columns["SG_UE"] == "VARCHAR"


def test_tse_columns_hint_matches_reader_and_warns_about_rounds_and_zones() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"])
    assert "NR_TURNO" in warnings
    assert "NR_ZONA" in warnings
    assert "Eleição Extraordinária" in warnings
    assert "IBGE" in warnings
    assert "#NULO" in warnings
