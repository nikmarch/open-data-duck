from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bundeswahlleiterin.ew24"
NAMESPACE = "odd.bundeswahlleiterin.ew24"
KERG2_URL = "https://www.bundeswahlleiterin.de/europawahlen/2024/ergebnisse/opendata/ew24/csv/kerg2.csv"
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


def _select_list(sql: str) -> str:
    """Return the SELECT list (the line before the FROM clause)."""
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / ORDER BY / LIMIT)."""
    match = re.search(r"\n(WHERE|GROUP BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_ew24_is_a_dl_de_by_source_over_httpfs() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "DE"}]
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "© Die Bundeswahlleiterin, Wiesbaden 2024" in source["attribution"]
    assert "Europawahl 2024" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["source_release"] == "2024-07-03"
    assert _table()["id"] == "results_by_area"


def test_ew24_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert len(rows) == 1
    name, reader, path = rows[0]
    assert name == "results_by_area"
    assert reader == "sql"
    assert ";" not in path
    assert "delim = chr(59)" in path
    assert len(duckdb.connect().extract_statements(path)) == 1

    assert f"read_csv('{KERG2_URL}'" in path
    assert "skip = 9" in path
    assert "decimal_separator = ','" in path
    assert "dateformat = '%d.%m.%Y'" in path
    for column, column_type in (
        ("Wahltag", "DATE"),
        ("Gebietsnummer", "VARCHAR"),
        ("UegGebietsnummer", "VARCHAR"),
        ("Anzahl", "BIGINT"),
        ("Prozent", "DOUBLE"),
        ("DiffProzentPkt", "DOUBLE"),
    ):
        assert f"'{column}': '{column_type}'" in path
    # kerg2.csv for the European election has no Gewählt (constituency winner) column.
    assert "Gewählt" not in path


def test_ew24_table_has_matching_validation_pair() -> None:
    table = _table()
    ref = f"{NAMESPACE}.results_by_area"
    assert table["ref"] == ref
    assert table["rows_basis"] == "full"
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "ew24"
    assert validation["source_release"] == "2024-07-03"
    assert validation["compare"] == "exact"
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert KERG2_URL in direct_sql
    assert "skip = 9" in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_" not in odd_sql
    assert _select_list(direct_sql) == _select_list(odd_sql)
    assert _after_from(direct_sql) == _after_from(odd_sql)
    assert "Gebietsart = 'Bund'" in odd_sql


def test_ew24_hints_and_warnings_cover_area_levels() -> None:
    table = _table()
    for column in (
        "Wahlart", "Wahltag", "Gebietsart", "Gebietsnummer", "UegGebietsnummer", "Gruppenart",
        "Gruppenname", "Stimme", "Anzahl", "Prozent", "VorpAnzahl", "DiffProzentPkt", "Bemerkung",
    ):
        assert column in table["columns_hint"]
    assert "Gewählt" not in table["columns_hint"]
    warnings = "\n".join(table["warnings"])
    assert "Gebietsart" in warnings
    assert "System-Gruppe" in warnings
    assert "AGS" in warnings
    assert "europarl.elections" in warnings
    assert "bundeswahlleiterin.btw25" in warnings
