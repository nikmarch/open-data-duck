from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bundeswahlleiterin.btw25"
NAMESPACE = "odd.bundeswahlleiterin.btw25"
KERG2_URL = "https://www.bundeswahlleiterin.de/bundestagswahlen/2025/ergebnisse/opendata/btw25/csv/kerg2.csv"
WBZ_MEMBER = (
    "zip://https://www.bundeswahlleiterin.de/dam/jcr/e79a7bd3-0607-4e87-9752-8e601e299e00/"
    "btw25_wbz.zip/btw25_wbz_ergebnisse.csv"
)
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


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _select_list(sql: str) -> str:
    """Return the SELECT list (the line before the FROM clause)."""
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / GROUP BY / ORDER BY / LIMIT)."""
    match = re.search(r"\n(WHERE|GROUP BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_btw25_is_a_dl_de_by_source_with_zipfs() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "© Die Bundeswahlleiterin, Wiesbaden 2025" in source["attribution"]
    assert "im Auftrag der Herausgebergemeinschaft" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["constituency_results", "polling_district_results"]


def test_btw25_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == {"constituency_results", "polling_district_results"}
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert "delim = chr(59)" in path
        assert len(duckdb.connect().extract_statements(path)) == 1

    kerg2 = rows["constituency_results"][2]
    assert f"read_csv('{KERG2_URL}'" in kerg2
    assert "skip = 9" in kerg2
    assert "decimal_separator = ','" in kerg2
    assert "'Gebietsnummer': 'VARCHAR'" in kerg2
    assert "'Prozent': 'DOUBLE'" in kerg2

    wbz = rows["polling_district_results"][2]
    assert f"read_csv('{WBZ_MEMBER}'" in wbz
    assert "skip = 4" in wbz
    for code in ("Wahlkreis", "Land", "Kreis", "Gemeinde", "Wahlbezirk"):
        assert f"'{code}': 'VARCHAR'" in wbz


def test_btw25_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "btw25"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)

    tables = _tables()
    assert KERG2_URL in tables["constituency_results"]["validations"][0]["direct_sql"]
    assert WBZ_MEMBER in tables["polling_district_results"]["validations"][0]["direct_sql"]


def test_btw25_hints_and_warnings_cover_double_counting() -> None:
    tables = _tables()
    kerg2 = tables["constituency_results"]
    for column in ("Gebietsart", "Gebietsnummer", "Gruppenart", "Stimme", "Anzahl", "Prozent", "Gewählt"):
        assert column in kerg2["columns_hint"]
    kerg2_warnings = "\n".join(kerg2["warnings"])
    assert "Stimme" in kerg2_warnings and "double-count" in kerg2_warnings
    assert "System-Gruppe" in kerg2_warnings

    wbz = tables["polling_district_results"]
    for column in ("Wahlkreis", "Land", "Gemeinde", "Wahlbezirk", "Bezirksart", "CDU - Zweitstimmen"):
        assert column in wbz["columns_hint"]
    wbz_warnings = "\n".join(wbz["warnings"])
    assert "Postal-vote districts" in wbz_warnings
    assert "zipfs" in wbz_warnings
