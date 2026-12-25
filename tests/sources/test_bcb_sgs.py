from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bcb.sgs"
NAMESPACE = "odd.bcb.latest"
API = "https://api.bcb.gov.br/dados/serie/bcdata.sgs."
SERIES = {"sgs_ipca_monthly": 433, "sgs_ptax_usd_daily": 1, "sgs_selic_target_daily": 432}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_bcb_sgs_declares_source_and_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert "ODbL" in source["attribution"]
    assert "IBGE" in source["attribution"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(SERIES)
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == (
        "finance-fiscal",
        "emerging-national",
    )


@pytest.mark.parametrize("table_id", SERIES)
def test_bcb_sgs_every_table_states_the_licence_conditions(table_id: str) -> None:
    warnings = _tables()[table_id]["warnings"]
    assert all(isinstance(item, str) for item in warnings)
    licence = next(item for item in warnings if item.startswith("Licence:"))
    assert "Open Database License (ODbL) 1.0" in licence
    assert f"Fonte: Banco Central do Brasil - Sistema Gerenciador de Séries Temporais (SGS), série {SERIES[table_id]}\"" in licence
    assert "derived database that you publish must stay under ODbL" in licence
    assert any(item.startswith("Producer") for item in warnings)


def test_bcb_sgs_ipca_names_the_ibge_producer_terms() -> None:
    warnings = " ".join(_tables()["sgs_ipca_monthly"]["warnings"])
    assert "Producer terms: IPCA is produced by IBGE" in warnings
    assert "Decree 8.777/2016" in warnings


def test_bcb_sgs_discovery_is_safe_and_reads_only_the_declared_series() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    # The native validator rejects any semicolon, even inside a string literal.
    assert ";" not in discover_sql.strip().removesuffix(";")
    facades = _facades()
    assert list(facades) == list(SERIES)
    for table_id, sql in facades.items():
        assert "delim = chr(59)" in sql
        assert ";" not in sql
        urls = _urls(sql)
        assert urls
        assert all(url.startswith(f"{API}{SERIES[table_id]}/dados?formato=csv") for url in urls)


@pytest.mark.parametrize("table_id", ["sgs_ptax_usd_daily", "sgs_selic_target_daily"])
def test_bcb_sgs_daily_windows_are_contiguous_and_within_the_ten_year_cap(table_id: str) -> None:
    windows = []
    for url in _urls(_facades()[table_id]):
        match = re.search(r"dataInicial=01%2F01%2F(\d{4})&dataFinal=31%2F12%2F(\d{4})$", url)
        assert match, url
        windows.append((int(match[1]), int(match[2])))
    assert all(end - start == 9 for start, end in windows)
    assert all(left[1] + 1 == right[0] for left, right in zip(windows, windows[1:]))
    assert windows[-1][1] == 2029


@pytest.mark.parametrize("table_id", SERIES)
def test_bcb_sgs_facade_parses_the_csv_dialect(table_id: str, tmp_path: Path) -> None:
    sample = tmp_path / "sample.csv"
    sample.write_bytes(b'"data";"valor"\r\n"02/01/2024";"4,8916"\r\n"01/08/2024";"-0,02"\r\n')
    sql = re.sub(r"\[[^\]]*\]", f"['{sample}']", _facades()[table_id])
    con = duckdb.connect()
    described = [row[:2] for row in con.execute(f"DESCRIBE {sql}").fetchall()]
    assert described == [("data", "DATE"), ("valor", "DOUBLE")]
    assert con.execute(f"SELECT * FROM ({sql}) ORDER BY data").fetchall() == [
        (date(2024, 1, 2), 4.8916),
        (date(2024, 8, 1), -0.02),
    ]
    assert set(_tables()[table_id]["columns_hint"]) == {"data", "valor"}


@pytest.mark.parametrize("table_id", SERIES)
def test_bcb_sgs_validation_pair_compares_the_same_window(table_id: str) -> None:
    table = _tables()[table_id]
    ref = f"{NAMESPACE}.{table_id}"
    assert table["ref"] == ref
    assert table["rows_estimate"] > 0
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["compare"] == "exact"
    assert f"FROM {ref}\n" in validation["odd_sql"]
    (url,) = _urls(validation["direct_sql"])
    assert url.startswith(f"{API}{SERIES[table_id]}/dados?")
    direct = ["-".join(reversed(day.split("%2F"))) for day in re.findall(r"data(?:Inicial|Final)=([\d%F]+)", url)]
    assert re.findall(r"DATE '([\d-]+)'", validation["odd_sql"]) == direct
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert f"ORDER BY data\nLIMIT {validation['limit']};" in sql


def test_bcb_sgs_warns_about_currency_changes_and_future_dates() -> None:
    tables = _tables()
    assert "1994-07-01" in " ".join(tables["sgs_ptax_usd_daily"]["warnings"])
    assert "data <= current_date" in " ".join(tables["sgs_selic_target_daily"]["warnings"])
