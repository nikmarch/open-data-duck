from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "sinesp.vde"
NAMESPACE = "odd.sinesp.x2025"
TABLE_REF = f"{NAMESPACE}.events_monthly"
FILE_URL = (
    "https://www.gov.br/mj/pt-br/assuntos/sua-seguranca/seguranca-publica/estatistica/download/"
    "dnsp-base-de-dados/bancovde-2025.xlsx/@@download/file"
)
READ_XLSX = f"read_xlsx('{FILE_URL}', all_varchar = true)"
COLUMNS = [
    "uf", "municipio", "evento", "month", "abrangencia", "agente", "arma", "faixa_etaria",
    "feminino", "masculino", "nao_informado", "total_vitima", "total", "total_peso",
]
UPSTREAM_COLUMNS = [
    "uf", "municipio", "evento", "data_referencia", "agente", "arma", "faixa_etaria",
    "feminino", "masculino", "nao_informado", "total_vitima", "total", "total_peso", "abrangencia",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _path() -> str:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"].rstrip().rstrip(";")).fetchall()
    ((name, reader, path),) = rows
    assert (name, reader) == ("events_monthly", "sql")
    return path


def _tokens(sql: str) -> set[str]:
    # Native ValidateSourceControlledSql splits on every non-alphanumeric char.
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_sinesp_vde_is_a_keyless_cc_by_xlsx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministério da Justiça e Segurança Pública")
    assert source["license_url"].startswith("https://dados.gov.br/")
    assert "CC BY" in source["attribution"]
    assert "file date" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == FILE_URL
    assert "auth" not in source
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_sinesp_vde_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    path = _path()
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    assert len(duckdb.connect().extract_statements(path)) == 1
    # all_varchar: read_xlsx otherwise guesses DOUBLE for arma (empty first ~1,700 rows) and fails.
    assert READ_XLSX in path


def test_sinesp_vde_facade_converts_excel_serials_and_counts() -> None:
    # all_varchar = true: every upstream column arrives as VARCHAR.
    fixture = (
        f"(SELECT {', '.join(f'CAST({c} AS VARCHAR) AS {c}' for c in UPSTREAM_COLUMNS)} FROM (VALUES "
        "('SP', 'SÃO PAULO', 'Homicídio doloso', '45658', NULL, NULL, NULL, '4', '35', '1', '40', NULL, NULL, 'Estadual'), "
        "('SP', 'NÃO INFORMADO', 'Apreensão de Cocaína', '45992', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '12.5', 'Estadual'), "
        "('DF', 'NÃO INFORMADO', 'Arma de Fogo Apreendida', '45689', NULL, 'Pistola', NULL, NULL, NULL, NULL, NULL, '7', NULL, 'Polícia Federal')) "
        f"AS t({', '.join(UPSTREAM_COLUMNS)}))"
    )
    con = duckdb.connect()
    relation = con.sql(_path().replace(READ_XLSX, fixture))
    assert relation.columns == COLUMNS
    assert [str(t) for t in relation.types] == [
        "VARCHAR", "VARCHAR", "VARCHAR", "DATE", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR",
        "BIGINT", "BIGINT", "BIGINT", "BIGINT", "BIGINT", "DOUBLE",
    ]
    rows = {row[2]: row for row in relation.fetchall()}
    homicide = rows["Homicídio doloso"]
    assert str(homicide[3]) == "2025-01-01"
    assert homicide[8:12] == (4, 35, 1, 40)
    assert str(rows["Apreensão de Cocaína"][3]) == "2025-12-01"
    assert rows["Apreensão de Cocaína"][13] == 12.5
    assert rows["Arma de Fogo Apreendida"][6] == "Pistola"
    assert rows["Arma de Fogo Apreendida"][12] == 7


def test_sinesp_vde_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["id"] == "events_monthly"
    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == COLUMNS

    (validation,) = table["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["month"]
    direct, odd = validation["direct_sql"], validation["odd_sql"]
    assert READ_XLSX in direct
    assert "INSTALL excel;" in direct
    assert f"FROM {TABLE_REF}\n" in odd
    assert "read_xlsx" not in odd
    # gov.br returns 403 to HEAD; without force_download the read never finishes. The direct
    # control sets it, the facade gets it from discovery.force_download (#1434).
    assert _source()["discovery"]["force_download"] is True
    assert "SET force_download = true;" in direct
    assert "force_download" not in odd
    for sql in (direct, odd):
        assert "municipio = 'SÃO PAULO' AND evento = 'Homicídio doloso' AND abrangencia = 'Estadual'" in sql
        assert "ORDER BY month" in sql
        assert f"LIMIT {validation['limit']};" in sql


def test_sinesp_vde_warnings_cover_pitfalls() -> None:
    (table,) = _source()["tables"]
    warnings = "\n".join(table["warnings"])
    assert "force_download" not in warnings
    assert "NÃO INFORMADO" in warnings
    assert "state-level only" in warnings
    assert "zero-filled" in warnings
    assert "abrangencia" in warnings
    assert "BRASÍLIA" in warnings
    assert "IBGE" in warnings
    assert "CC BY-ND" in warnings
    assert "policia_colombia.crime" in warnings
