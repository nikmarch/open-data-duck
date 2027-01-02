from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kbw.local2024"
NAMESPACE = "odd.kbw.local2024"
BASE = "zip://https://danewyborcze.kbw.gov.pl/dane/2024/samorzad/"
MEMBERS = {
    "mayor_candidates": (
        BASE + "kandydaci_wbp_csv.zip/kandydaci_wbp_utf8.csv",
        BASE + "kandydaci_wbp2_csv.zip/kandydaci_wbp2_utf8.csv",
    ),
    "municipalities": (BASE + "wybrani_wojt_burmistrz_prezydent_csv.zip/wybrani_wojt_burmistrz_prezydent_utf8.csv",),
    "regional_assembly_candidates": (BASE + "kandydaci_sejmiki_wojewodztw_csv.zip/kandydaci_sejmiki_wojewodztw_utf8.csv",),
    "county_council_candidates": (BASE + "kandydaci_rady_powiatow_csv.zip/kandydaci_rady_powiatow_utf8.csv",),
    "town_council_candidates": (BASE + "kandydaci_rady_gmin_powyzej_20k_csv.zip/kandydaci_rady_gmin_powyzej_20k_utf8.csv",),
}
TERYT_COLUMNS = {
    "mayor_candidates": ("TERYT", "TERYT m. z."),
    "municipalities": ("TERYT Gminy",),
    "regional_assembly_candidates": ("TERYT Województwa", "TERYT m. z."),
    "county_council_candidates": ("TERYT Powiatu", "TERYT m. z."),
    "town_council_candidates": ("TERYT Gminy", "TERYT m. z."),
}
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
    match = re.search(r"\n(WHERE|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_local2024_is_a_cc0_zipfs_source() -> None:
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
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["release"]["latest"]["source_release"] == "2024-04-21"
    assert list(_tables()) == list(MEMBERS)


def test_local2024_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == set(MEMBERS)
    for name, (_name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert "delim = chr(59)" in path
        assert len(duckdb.connect().extract_statements(path)) == 1
        for member in MEMBERS[name]:
            assert f"read_csv('{member}'" in path
        # TERYT codes stay text so the leading zero survives.
        for column in TERYT_COLUMNS[name]:
            assert f"'{column}': 'VARCHAR'" in path

    mayors = rows["mayor_candidates"][2]
    assert mayors.startswith("SELECT 1 AS Tura, *")
    assert " UNION ALL BY NAME SELECT 2 AS Tura, *" in mayors
    assert mayors.count("decimal_separator = ','") == 2
    assert mayors.count("'Procent głosów': 'DOUBLE'") == 2

    assert "decimal_separator" not in rows["municipalities"][2]
    for name in ("regional_assembly_candidates", "county_council_candidates", "town_council_candidates"):
        path = rows[name][2]
        assert "decimal_separator = ','" in path
        assert "'Procent głosów oddanych na listę': 'DOUBLE'" in path
        assert "'Procent głosów oddanych w okręgu': 'DOUBLE'" in path


def test_local2024_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "local2024"
        assert validation["source_release"] == "2024-04-21"
        assert validation["compare"] == "exact"
        assert validation["limit"] in (4, 5)
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "odd." not in direct_sql
        assert "LOAD zipfs" in direct_sql
        for member in MEMBERS[table_id]:
            assert member in direct_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)

    mayors = _tables()["mayor_candidates"]["validations"][0]
    assert "UNION ALL BY NAME" in mayors["direct_sql"]
    assert "WHERE TERYT = '126101'" in mayors["odd_sql"]
    assert mayors["order_by"] == ["Tura", '"Numer na karcie do głosowania"']


def test_local2024_hints_and_warnings() -> None:
    tables = _tables()

    mayors = tables["mayor_candidates"]
    for column in (
        "Tura", "Urząd", "TERYT", "Liczba głosów", "Procent głosów", "Czy uzyskał mandat", "Płeć",
        "Liczba głosów ważnych na wszystkich kandydatów", "Czy uzyskał prawo kandydowania w drugiej turze",
    ):
        assert column in mayors["columns_hint"]
    mayor_warnings = "\n".join(mayors["warnings"])
    assert "one round" in mayor_warnings
    assert "Wilkowice" in mayor_warnings
    assert "2,476" in mayor_warnings
    assert "decimal-comma" in mayor_warnings
    assert "zipfs" in mayor_warnings
    assert any(item.startswith("round (Tura 1 or 2)") for item in mayors["ask_for"])

    municipalities = tables["municipalities"]
    for column in ("Wybrany kandydat", "Mieszkańcy", "Wyborcy", "TERYT Gminy", "Liczba kandydatów"):
        assert column in municipalities["columns_hint"]
    assert "NULL for 749" in "\n".join(municipalities["warnings"])

    for table_id, area_column in (
        ("regional_assembly_candidates", "TERYT Województwa"),
        ("county_council_candidates", "TERYT Powiatu"),
        ("town_council_candidates", "TERYT Gminy"),
    ):
        table = tables[table_id]
        for column in (
            area_column, "Nr okręgu", "Nr listy", "Liczba głosów", "Czy uzyskał mandat",
            "Procent głosów oddanych na listę", "Liczba głosów ważnych oddanych w okręgu",
        ):
            assert column in table["columns_hint"]
        warnings = "\n".join(table["warnings"])
        assert "repeated on every candidate row" in warnings
        assert "d'Hondt" in warnings
        assert "decimal-comma" in warnings

    assert "20,000" in "\n".join(tables["town_council_candidates"]["warnings"])
    assert "city counties" in "\n".join(tables["county_council_candidates"]["warnings"])
