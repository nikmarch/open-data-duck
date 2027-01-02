from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kbw.sejm2019"
NAMESPACE = "odd.kbw_sejm2019.latest"
BASE = "zip://https://danewyborcze.kbw.gov.pl/dane/2019/sejmsenat/"
PRECINCT_MEMBER = BASE + "wyniki_gl_na_listy_po_obwodach_sejm_csv.zip/wyniki_gl_na_listy_po_obwodach_sejm.csv"
CANDIDATES_MEMBER = BASE + "kandydaci_sejm_csv.zip/kandydaci_sejm.csv"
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
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\n(WHERE|GROUP BY|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_sejm2019_is_a_cc0_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "PL"}]
    assert source["license_url"] == "https://dane.gov.pl/pl/dataset/4582"
    assert "CC0 1.0" in source["attribution"]
    assert "Krajowe Biuro Wyborcze" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["source_release"] == "2019-10-14"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["precinct_list_votes", "candidates"]


def test_sejm2019_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == {"precinct_list_votes", "candidates"}
    for _name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert "delim = chr(59)" in path
        assert len(duckdb.connect().extract_statements(path)) == 1

    precinct = rows["precinct_list_votes"][2]
    assert f"read_csv('{PRECINCT_MEMBER}'" in precinct
    # Six abroad precincts write '-' in every numeric column.
    assert "nullstr = ['-', '']" in precinct
    assert "'Kod TERYT': 'VARCHAR'" in precinct

    candidates = rows["candidates"][2]
    assert f"read_csv('{CANDIDATES_MEMBER}'" in candidates
    # Unlike the 2023 file, the 2019 percent columns use a decimal point.
    assert "decimal_separator" not in candidates
    assert "'TERYT m. z.': 'VARCHAR'" in candidates
    assert "'Procent głosów oddanych na listę': 'DOUBLE'" in candidates


def test_sejm2019_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2019-10-14"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)

    tables = _tables()
    precinct_direct = tables["precinct_list_votes"]["validations"][0]["direct_sql"]
    assert PRECINCT_MEMBER in precinct_direct
    assert "nullstr = ['-', '']" in precinct_direct
    assert "'Kod TERYT': 'VARCHAR'" in precinct_direct
    assert CANDIDATES_MEMBER in tables["candidates"]["validations"][0]["direct_sql"]


def test_sejm2019_hints_and_warnings() -> None:
    tables = _tables()
    precinct = tables["precinct_list_votes"]
    for column in (
        "Kod TERYT",
        "Numer",
        "Okręg",
        "Typ obwodu",
        "KOMITET WYBORCZY PRAWO I SPRAWIEDLIWOŚĆ - ZPOW-601-9/19",
    ):
        assert column in precinct["columns_hint"]
    assert "leading zero" in precinct["columns_hint"]["Kod TERYT"]
    precinct_warnings = "\n".join(precinct["warnings"])
    assert "UNPIVOT" in precinct_warnings
    assert "ZPOW-601" in precinct_warnings
    assert "kbw.sejm2023" in precinct_warnings
    assert "NULL Kod TERYT" in precinct_warnings
    assert "zipfs" in precinct_warnings

    candidates = tables["candidates"]
    for column in (
        "Nazwisko",
        "Imiona",
        "Sygnatura",
        "Liczba głosów",
        "Czy przyznano mandat",
        "TERYT m. z.",
        "Procent głosów oddanych na listę",
    ):
        assert column in candidates["columns_hint"]
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "fractions" in candidate_warnings
    assert "18,467,359" in candidate_warnings
