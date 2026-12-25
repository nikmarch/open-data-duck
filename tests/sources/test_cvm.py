from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
COMPANIES_ID = "cvm.cia-aberta-cadastro"
FUNDS_ID = "cvm.fi-inf-diario"
NAMESPACE = "odd.cvm.latest"
COMPANIES_URL = "https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv"
FUNDS_URL = "https://dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The 47 upstream headers of cad_cia_aberta.csv, in file order.
KEPT_COLUMNS = (
    "CNPJ_CIA;DENOM_SOCIAL;DENOM_COMERC;DT_REG;DT_CONST;DT_CANCEL;MOTIVO_CANCEL;SIT;DT_INI_SIT;CD_CVM;SETOR_ATIV;"
    "TP_MERC;CATEG_REG;DT_INI_CATEG;SIT_EMISSOR;DT_INI_SIT_EMISSOR;CONTROLE_ACIONARIO;TP_ENDER;LOGRADOURO;COMPL;"
    "BAIRRO;MUN;UF;PAIS;CEP"
).split(";")
CONTACT_COLUMNS = (
    "DDD_TEL;TEL;DDD_FAX;FAX;EMAIL;TP_RESP;RESP;DT_INI_RESP;LOGRADOURO_RESP;COMPL_RESP;BAIRRO_RESP;MUN_RESP;"
    "UF_RESP;PAIS_RESP;CEP_RESP;DDD_TEL_RESP;TEL_RESP;DDD_FAX_RESP;FAX_RESP;EMAIL_RESP"
).split(";")
AUDITOR_COLUMNS = ["CNPJ_AUDITOR", "AUDITOR"]
FUND_COLUMNS = [
    "tp_fundo_classe", "cnpj_fundo_classe", "id_subclasse", "dt_comptc", "vl_total", "vl_quota",
    "vl_patrim_liq", "captc_dia", "resg_dia", "nr_cotst",
]


def _source(source_id: str) -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == source_id)


def _facade_sql(source_id: str, release: str = "") -> str:
    discover_sql = _source(source_id)["discovery"]["discover_sql"].replace("{release}", release)
    with duckdb.connect() as connection:
        ((_name, reader, path),) = connection.execute(discover_sql).fetchall()
    assert reader == "sql"
    return path


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


@pytest.mark.parametrize("source_id", [COMPANIES_ID, FUNDS_ID])
def test_cvm_sources_follow_the_share_alike_licence_decision(source_id: str) -> None:
    source = _source(source_id)
    (table,) = source["tables"]

    assert source["license_url"] == "https://opendatacommons.org/licenses/odbl/1-0/"
    assert "ODbL" in source["attribution"]
    licence = [warning for warning in table["warnings"] if "ODbL" in warning]
    assert len(licence) == 1
    assert "share-alike" in licence[0]
    assert "Credit 'Fonte: CVM - Portal de Dados Abertos (dados.cvm.gov.br)" in licence[0]
    assert "derived database you publish from this table must stay under ODbL" in licence[0]


@pytest.mark.parametrize("source_id", [COMPANIES_ID, FUNDS_ID])
def test_cvm_sources_are_queryable_brazilian_finance_tables(source_id: str) -> None:
    source = _source(source_id)
    (table,) = source["tables"]
    (validation,) = table["validations"]

    assert source["status"] == "candidate"
    assert source["geography"] == [{"level": "country", "code": "BR"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table['id']}"
    assert table["rows_estimate"] > 0
    assert validation["compare"] == "exact"
    assert f"FROM {table['ref']}\n" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(source_id, source_categories(source_id), plan.classify) == (
        "finance-fiscal",
        "emerging-national",
    )


def test_cvm_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    sqls = [_source(COMPANIES_ID)["discovery"]["discover_sql"], _source(FUNDS_ID)["discovery"]["discover_sql"]]
    sqls.append(_source(FUNDS_ID)["release"]["latest"]["resolve_sql"])
    for sql in sqls:
        assert sql.count(";") == 1
        assert not _tokens(sql) & BLOCKED_TOKENS
    for path in [_facade_sql(COMPANIES_ID), _facade_sql(FUNDS_ID, "202101"), _facade_sql(FUNDS_ID, "202611")]:
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS


def test_cvm_companies_facade_types_rows_and_drops_contact_data(tmp_path: Path) -> None:
    header = KEPT_COLUMNS + CONTACT_COLUMNS + AUDITOR_COLUMNS
    row = dict.fromkeys(header, "")
    row |= dict.fromkeys(CONTACT_COLUMNS, "PRIVATE")
    row |= {
        "CNPJ_CIA": "00.000.000/0001-00", "DENOM_SOCIAL": "COMPANHIA DE ÁGUA S.A.", "DT_REG": "1970-01-31",
        "SIT": "ATIVO", "CD_CVM": "4170", "TP_MERC": "BOLSA", "LOGRADOURO": 'AVENIDA "B" S/ Nº',
        "CEP": "4711130", "AUDITOR": "AUDITORES LTDA.",
    }
    sample = tmp_path / "cad.csv"
    sample.write_bytes("\r\n".join([";".join(header), ";".join(row.values()), ""]).encode("latin-1"))
    path = _facade_sql(COMPANIES_ID)
    local = path.replace(COMPANIES_URL, sample.as_posix())
    assert local != path

    with duckdb.connect() as connection:
        cursor = connection.execute(local)
        columns = [column[0] for column in cursor.description]
        (values,) = cursor.fetchall()
    assert columns == [column.lower() for column in KEPT_COLUMNS + AUDITOR_COLUMNS]
    assert "PRIVATE" not in values
    result = dict(zip(columns, values))
    assert result["denom_social"] == "COMPANHIA DE ÁGUA S.A."
    assert result["dt_reg"] == date(1970, 1, 31)
    assert result["dt_cancel"] is None
    assert result["cd_cvm"] == 4170
    assert result["logradouro"] == 'AVENIDA "B" S/ Nº'
    assert result["cep"] == "04711130"
    assert set(_source(COMPANIES_ID)["tables"][0]["columns_hint"]) <= set(columns)


def test_cvm_companies_metadata_does_not_select_contact_columns() -> None:
    (table,) = _source(COMPANIES_ID)["tables"]
    contact = {column.lower() for column in CONTACT_COLUMNS}
    (validation,) = table["validations"]
    assert not contact & (_tokens(validation["direct_sql"]) | _tokens(validation["odd_sql"]))
    assert not contact & set(table["columns_hint"])


@pytest.mark.parametrize(
    ("release", "header", "keys", "subclass"),
    [
        ("202311", "TP_FUNDO;CNPJ_FUNDO", "FI;00.017.024/0001-53", None),
        ("202312", "TP_FUNDO_CLASSE;CNPJ_FUNDO_CLASSE;ID_SUBCLASSE", "FI;00.017.024/0001-53;ABC123", "ABC123"),
    ],
)
def test_cvm_funds_facade_gives_both_headers_one_schema(
    tmp_path: Path, release: str, header: str, keys: str, subclass: str | None
) -> None:
    sample = tmp_path / "funds.csv"
    sample.write_text(
        f"{header};DT_COMPTC;VL_TOTAL;VL_QUOTA;VL_PATRIM_LIQ;CAPTC_DIA;RESG_DIA;NR_COTST\n"
        f"{keys};2023-11-30;1131424.27;45.360755300000;1228659.83;0.00;10.50;1\n",
        encoding="utf-8",
    )
    path = _facade_sql(FUNDS_ID, release)
    member = f"zip://{FUNDS_URL}inf_diario_fi_{release}.zip/inf_diario_fi_{release}.csv"
    assert member in path

    with duckdb.connect() as connection:
        cursor = connection.execute(path.replace(member, sample.as_posix()))
        columns = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
    assert columns == FUND_COLUMNS
    assert rows == [(
        "FI", "00.017.024/0001-53", subclass, date(2023, 11, 30), Decimal("1131424.27"),
        Decimal("45.360755300000"), Decimal("1228659.83"), Decimal("0.00"), Decimal("10.50"), 1,
    )]
    assert set(_source(FUNDS_ID)["tables"][0]["columns_hint"]) == set(columns)


def test_cvm_funds_latest_is_the_newest_month_before_the_current_one() -> None:
    source = _source(FUNDS_ID)
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    page = "".join(
        f'<a href="inf_diario_fi_{month}.zip">inf_diario_fi_{month}.zip</a>' for month in ("202610", "202611", "202612")
    )
    offline = resolve_sql.replace(f"read_text('{FUNDS_URL}')", f"(SELECT '{page}' AS content)")
    assert offline != resolve_sql
    offline = offline.replace("current_date", "DATE '2026-12-25'")
    with duckdb.connect() as connection:
        assert connection.execute(offline).fetchall() == [("202611",)]
    assert source["release"]["pinned"]["duckdb_setting"] == "cvm_fi_inf_diario_month"
    assert "SET VARIABLE cvm_fi_inf_diario_month = '202611'" in source["tables"][0]["validations"][0]["odd_sql"]
