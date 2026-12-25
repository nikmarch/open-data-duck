from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bcb.focus.expectations"
NAMESPACE = "odd.bcb.latest"
API = "https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/"
ENTITIES = {
    "focus_annual": "ExpectativasMercadoAnuais",
    "focus_monthly": "ExpectativaMercadoMensais",
    "focus_selic": "ExpectativasMercadoSelic",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
SAMPLES = {
    "focus_annual": (
        "Indicador,IndicadorDetalhe,Data,DataReferencia,Media,Mediana,DesvioPadrao,Minimo,Maximo,numeroRespondentes,baseCalculo\r\n"
        'Balança comercial,Saldo,2000-01-03,2000,"4,34","4,05","2,03",null,null,null,0\r\n'
        'IPCA,null,2024-12-13,2025,"4,7138","4,6006","0,4",4,"6,1",148,1\r\n',
        [
            ("Balança comercial", "Saldo", date(2000, 1, 3), 2000, 4.34, 4.05, 2.03, None, None, None, 0),
            ("IPCA", None, date(2024, 12, 13), 2025, 4.7138, 4.6006, 0.4, 4.0, 6.1, 148, 1),
        ],
    ),
    "focus_monthly": (
        "Indicador,Data,DataReferencia,Media,Mediana,DesvioPadrao,Minimo,Maximo,numeroRespondentes,baseCalculo\r\n"
        'IPCA,2024-12-13,01/2025,"0,124","0,02","0,2","-0,5272",1,145,0\r\n',
        [("IPCA", date(2024, 12, 13), "01/2025", 0.124, 0.02, 0.2, -0.5272, 1.0, 145, 0)],
    ),
    "focus_selic": (
        "Indicador,Data,Reuniao,Media,Mediana,DesvioPadrao,Minimo,Maximo,numeroRespondentes,baseCalculo\r\n"
        'Selic,2004-11-18,R1/2006,"15,1",15,"0,908","9,5","18,75",null,0\r\n',
        [("Selic", date(2004, 11, 18), "R1/2006", 15.1, 15.0, 0.908, 9.5, 18.75, None, 0)],
    ),
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _url(sql: str) -> str:
    (url,) = re.findall(r"'(https://[^']+)'", sql)
    return url


def test_bcb_focus_declares_source_and_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert "ODbL" in source["attribution"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(ENTITIES)
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == (
        "finance-fiscal",
        "emerging-national",
    )


@pytest.mark.parametrize("table_id", ENTITIES)
def test_bcb_focus_every_table_states_licence_and_calculation_base(table_id: str) -> None:
    warnings = _tables()[table_id]["warnings"]
    assert all(isinstance(item, str) for item in warnings)
    licence = next(item for item in warnings if item.startswith("Licence:"))
    assert "Open Database License (ODbL) 1.0" in licence
    assert "Fonte: Banco Central do Brasil - Focus, Sistema Expectativas de Mercado" in licence
    assert "derived database that you publish must stay under ODbL" in licence
    assert any(item.startswith("Always filter baseCalculo") for item in warnings)


def test_bcb_focus_discovery_is_safe_and_bounded() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # The native validator rejects any semicolon, even inside a string literal.
    assert ";" not in discover_sql.strip().removesuffix(";")
    facades = _facades()
    assert list(facades) == list(ENTITIES)
    window = "$filter=Data%20ge%20%272024-01-01%27&"
    for table_id, sql in facades.items():
        # Only the small Selic entity is read whole; the others are 85 to 103 MB unfiltered.
        expected = "" if table_id == "focus_selic" else window
        assert _url(sql) == f"{API}{ENTITIES[table_id]}?{expected}$format=text/csv"


@pytest.mark.parametrize("table_id", ENTITIES)
def test_bcb_focus_facade_parses_decimal_commas_and_null_text(table_id: str, tmp_path: Path) -> None:
    text, expected = SAMPLES[table_id]
    sample = tmp_path / "sample.csv"
    sample.write_bytes(text.encode("utf-8"))
    facade = _facades()[table_id]
    sql = facade.replace(_url(facade), str(sample))
    con = duckdb.connect()
    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE {sql}").fetchall()}
    assert list(described) == list(_tables()[table_id]["columns_hint"])
    assert described["Data"] == "DATE"
    assert described["Mediana"] == "DOUBLE"
    assert con.execute(f"SELECT * FROM ({sql}) ORDER BY Data").fetchall() == expected


@pytest.mark.parametrize("table_id", ENTITIES)
def test_bcb_focus_validation_pair_compares_the_same_window(table_id: str) -> None:
    table = _tables()[table_id]
    ref = f"{NAMESPACE}.{table_id}"
    assert table["ref"] == ref
    assert table["rows_estimate"] > 0
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["compare"] == "exact"
    assert f"FROM {ref}\n" in validation["odd_sql"]
    url = _url(validation["direct_sql"])
    assert url.startswith(f"{API}{ENTITIES[table_id]}?")
    assert re.findall(r"DATE '([\d-]+)'", validation["odd_sql"]) == re.findall(r"%27([\d-]+)%27", url)
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "AND baseCalculo = 0" in sql
        assert f"ORDER BY Data\nLIMIT {validation['limit']};" in sql
