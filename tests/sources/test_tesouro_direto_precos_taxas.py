from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "tesouro.tesouro-direto.precos-taxas"
TABLE_REF = "odd.tesouro.latest.bond_prices_daily"
CSV_URL = (
    "https://www.tesourotransparente.gov.br/ckan/dataset/df56aa42-484a-4a59-8184-7676580c81e3"
    "/resource/796d2059-14e9-44e3-80c9-2d9e30b405c1/download/precotaxatesourodireto.csv"
)
COLUMNS = {
    "Tipo Titulo": "VARCHAR",
    "Data Vencimento": "DATE",
    "Data Base": "DATE",
    "Taxa Compra Manha": "DOUBLE",
    "Taxa Venda Manha": "DOUBLE",
    "PU Compra Manha": "DOUBLE",
    "PU Venda Manha": "DOUBLE",
    "PU Base Manha": "DOUBLE",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _facade_sql() -> str:
    ((name, reader, path),) = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("bond_prices_daily", "sql")
    return path


def test_tesouro_direto_declares_source_and_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert "auth" not in source
    assert source["geography"] == [{"level": "country", "code": "BR"}]
    assert _table()["ref"] == TABLE_REF
    assert _table()["rows_estimate"] > 0
    assert set(_table()["columns_hint"]) == set(COLUMNS)
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == (
        "finance-fiscal",
        "emerging-national",
    )


def test_tesouro_direto_states_the_licence_conditions() -> None:
    assert "ODbL" in _source()["attribution"]
    licence = next(item for item in _table()["warnings"] if item.startswith("Licence:"))
    assert "Open Database License (ODbL) 1.0" in licence
    assert "Fonte: Tesouro Nacional - Tesouro Transparente, Taxas dos Títulos Ofertados pelo Tesouro Direto" in licence
    assert "derived database that you publish must stay under ODbL" in licence


def test_tesouro_direto_discovery_passes_the_native_sql_rules() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # The native validator rejects any semicolon, even inside a string literal.
    assert ";" not in discover_sql.strip().removesuffix(";")
    assert "delim = chr(59)" in _facade_sql()
    assert _facade_sql().count(CSV_URL) == 1


def test_tesouro_direto_facade_parses_the_csv_dialect(tmp_path: Path) -> None:
    sample = tmp_path / "sample.csv"
    sample.write_text(
        ";".join(COLUMNS) + "\n"
        "Tesouro Selic;01/03/2029;23/12/2026;0,06;0,07;20569,72;20544,17;20544,17\n"
        "Tesouro IPCA+ com Juros Semestrais;15/08/2020;14/08/2020;-1,78;-1,66;0,00;0,00;3407,83\n"
    )
    sql = _facade_sql().replace(CSV_URL, str(sample))
    con = duckdb.connect()
    assert dict(row[:2] for row in con.execute(f"DESCRIBE {sql}").fetchall()) == COLUMNS
    assert con.execute(f'SELECT * FROM ({sql}) ORDER BY "Data Base"').fetchall() == [
        ("Tesouro IPCA+ com Juros Semestrais", date(2020, 8, 15), date(2020, 8, 14), -1.78, -1.66, 0.0, 0.0, 3407.83),
        ("Tesouro Selic", date(2029, 3, 1), date(2026, 12, 23), 0.06, 0.07, 20569.72, 20544.17, 20544.17),
    ]


def test_tesouro_direto_validation_pair_runs_the_same_query_and_downloads_whole() -> None:
    (validation,) = _table()["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert CSV_URL in direct_sql
    assert f"FROM {TABLE_REF}\n" in odd_sql
    assert direct_sql[direct_sql.index("WHERE"):] == odd_sql[odd_sql.index("WHERE"):]
    assert direct_sql.index("SET force_download = true;") < direct_sql.index("SELECT")
    assert "force_download" not in odd_sql
    assert not any("force_download" in item for item in _table()["warnings"])
