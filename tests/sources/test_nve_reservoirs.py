from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "nve.reservoirs"
NAMESPACE = "odd.nve.latest"
BASE_URL = "https://biapi.nve.no/magasinstatistikk/api/Magasinstatistikk"
ENDPOINTS = {
    "reservoir_filling": "HentOffentligData",
    "reservoir_filling_ranges": "HentOffentligDataMinMaxMedian",
}
SAMPLES = {
    "reservoir_filling": (
        '[{"dato_Id":"2011-08-28","omrType":"EL","omrnr":4,"iso_aar":2011,"iso_uke":34,"fyllingsgrad":0.7864988,'
        '"kapasitet_TWh":21.079208,"fylling_TWh":16.578772,"neste_Publiseringsdato":"0001-01-01T00:00:00",'
        '"fyllingsgrad_forrige_uke":0.7871927,"endring_fyllingsgrad":-0.0006939173}]'
    ),
    "reservoir_filling_ranges": (
        '[{"omrType":"EL","omrnr":1,"iso_uke":1,"minFyllingsgrad":0.4569424,"minFyllingTWH":2.7431457,'
        '"medianFyllingsGrad":0.6194726,"medianFylling_TWH":3.7188573,"maxFyllingsgrad":0.7595958,"maxFyllingTWH":4.560054}]'
    ),
}
EXPECTED = {
    "reservoir_filling": (
        date(2011, 8, 28), "EL", 4, 2011, 34, 0.7864988, 21.079208, 16.578772, datetime(1, 1, 1), 0.7871927, -0.0006939173,
    ),
    "reservoir_filling_ranges": ("EL", 1, 1, 0.4569424, 2.7431457, 0.6194726, 3.7188573, 0.7595958, 4.560054),
}
# Same list as ValidateSourceControlledSql in src/open_data_duck_extension.cpp.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {row[1] for row in rows} == {"sql"}
    return {row[0]: row[2] for row in rows}


def test_nve_declares_two_tables_for_norway() -> None:
    source = _source()
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in ENDPOINTS}
    assert set(_paths()) == set(ENDPOINTS)


def test_nve_discovery_sql_passes_the_native_sandbox() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].strip().removesuffix(";")
    for sql in (discover_sql, *_paths().values()):
        assert ";" not in sql
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table_id", ENDPOINTS)
def test_nve_facade_reads_the_published_layout(tmp_path: Path, table_id: str) -> None:
    sample = tmp_path / "sample.json"
    sample.write_text(SAMPLES[table_id], encoding="utf-8")
    url = f"'{BASE_URL}/{ENDPOINTS[table_id]}'"
    sql = _paths()[table_id]
    assert sql.count(url) == 1
    cursor = duckdb.connect().execute(sql.replace(url, f"'{sample}'"))
    assert [column[0] for column in cursor.description] == list(_tables()[table_id]["columns_hint"])
    assert cursor.fetchall() == [EXPECTED[table_id]]


@pytest.mark.parametrize("table_id", ENDPOINTS)
def test_nve_validation_pairs_compare_the_same_rows(table_id: str) -> None:
    table = _tables()[table_id]
    (validation,) = table["validations"]
    assert validation["id"] == table["ref"]
    assert f"'{BASE_URL}/{ENDPOINTS[table_id]}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_nve_warns_about_misleading_reads() -> None:
    warnings = {name: "\n".join(table["warnings"]) for name, table in _tables().items()}
    for text in warnings.values():
        assert "Always filter on one omrType" in text
    assert "fractions, not percent" in warnings["reservoir_filling"]
    assert "0001-01-01" in warnings["reservoir_filling"]
    assert "last 20 full years only" in warnings["reservoir_filling_ranges"]
