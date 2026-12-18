from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "japan_customs.trade"
NAMESPACE = "odd.japan_customs.x2025"
REF = f"{NAMESPACE}.commodity_by_country"
URL = "https://www.e-stat.go.jp/en/stat-search/file-download?statInfId={}&fileKind=1"
EXPORT_IDS = [f"0000{i}" for i in range(40524618, 40524640)]
IMPORT_IDS = [f"0000{i}" for i in range(40524640, 40524662)]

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


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_japan_customs_trade_is_an_open_e_stat_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministry of Finance Japan")
    assert source["license_url"] == "https://www.e-stat.go.jp/en/terms-of-use"
    assert "Trade Statistics of Japan, Ministry of Finance" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_japan_customs_trade_discovery_unions_the_44_pinned_2025_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    ((name, reader, path),) = _discovery_rows()
    assert (name, reader) == ("commodity_by_country", "sql")
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert ";" not in path

    urls = re.findall(r"'(https://[^']+)'", path)
    assert urls == [URL.format(i) for i in EXPORT_IDS + IMPORT_IDS]
    assert len(urls) == 44
    assert path.endswith("], header = true, quote = '''', all_varchar = true)")

    # The nested facade SQL must parse as one statement (no network: parse only).
    assert len(duckdb.connect().extract_statements(path)) == 1


def test_japan_customs_trade_table_has_a_matching_validation_pair() -> None:
    table = _table()
    assert table["id"] == "commodity_by_country"
    assert table["ref"] == REF
    for column in ("Exp or Imp", "Year", "HS", "Country", "Value-Year", "Value-Jan"):
        assert column in table["columns_hint"]
    assert "VARCHAR" in table["columns_hint"]["HS"]

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{URL.format(EXPORT_IDS[0])}', header = true, quote = '''', all_varchar = true)" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql

    def tail(sql: str) -> str:
        select = sql[sql.index("SELECT") : sql.index("\n", sql.index("SELECT"))]
        return select + "\n" + sql[sql.index("WHERE") :]

    assert tail(direct_sql) == tail(odd_sql)


def test_japan_customs_trade_warnings_cover_trade_pitfalls() -> None:
    warnings = "\n".join(_table()["warnings"])
    assert "thousand yen" in warnings
    assert "not ISO" in warnings
    assert "Value-Year" in warnings
    assert "VARCHAR" in warnings
    assert "cepii.baci" in warnings
    assert "provisional" in warnings
