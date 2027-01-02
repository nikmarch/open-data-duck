from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kbw.referendum2023"
NAMESPACE = "odd.kbw.referendum2023"
TABLE_IDS = ["precinct_results", "municipality_results", "county_results"]
BASE = "zip://https://danewyborcze.kbw.gov.pl/dane/2023/referendum/"
MEMBERS = {
    "precinct_results": BASE + "wyniki_referendum_po_obwodach_csv.zip/wyniki_referendum_po_obwodach_utf8.csv",
    "municipality_results": BASE + "wyniki_referendum_po_gminach_csv.zip/wyniki_referendum_po_gminach_utf8.csv",
    "county_results": BASE + "wyniki_referendum_po_powiatach_csv.zip/wyniki_referendum_po_powiatach_utf8.csv",
}
QUESTION_COLUMNS = [
    f"Sprawa {n} - Liczba głosów {kind}" for n in range(1, 5) for kind in ("ważnych", "nieważnych", "tak", "nie")
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Two precinct rows in the exact 42-column layout of wyniki_referendum_po_obwodach_utf8.csv:
# a Bolesławiec precinct (TERYT 20101, no leading zero) and a ship precinct with empty
# TERYT, Gmina and Województwo.
MINI_PRECINCTS = (
    '"Nr komisji";"Siedziba";"TERYT Gminy";"Gmina";"Powiat";"Województwo";"Liczba komisji";'
    '"Liczba uwzględnionych komisji";"Komisja otrzymała kart do głosowania";'
    '"Liczba osób uprawnionych do głosowania";"Nie wykorzystano kart do głosowania";'
    '"Liczba osób, którym wydano karty do głosowania";"Liczba osób, którym wysłano pakiety referendalne";'
    '"Liczba wyborców, którym wydano karty do głosowania w lokalu wyborczym oraz w głosowaniu korespondencyjnym (łącznie)";'
    '"Liczba osób głosujących przez pełnomocnika";'
    '"Liczba osób głosujących na podstawie zaświadczenia o prawie do głosowania";'
    '"Liczba otrzymanych kopert zwrotnych";'
    '"Liczba kopert zwrotnych, w których nie było oświadczenia o osobistym i tajnym oddaniu głosu";'
    '"Liczba kopert zwrotnych, w których oświadczenie nie było podpisane";'
    '"Liczba kopert zwrotnych, w których nie było koperty na kartę do głosowania";'
    '"Liczba kopert zwrotnych, w których znajdowała się niezaklejona koperta na kartę do głosowania";'
    '"Liczba kopert na kartę do głosowania wrzuconych do urny";"Liczba kart wyjętych z urny";'
    '"W tym liczba kart wyjętych z kopert na kartę do głosowania";"Liczba kart nieważnych";"Liczba kart ważnych";'
    + ";".join(f'"{column}"' for column in QUESTION_COLUMNS)
    + "\n"
    '1;"Szkoła Podstawowa Nr 3, ul. Ceramiczna 5, 59-700 Bolesławiec";20101;"m. Bolesławiec";"bolesławiecki";"dolnośląskie";'
    "1;1;1496;1605;870;626;0;626;0;0;0;0;0;0;0;0;619;0;0;619;557;62;27;530;561;58;36;525;561;58;30;531;561;58;30;531\n"
    '1000;"Dar Młodzieży";;"";"statki";;1;1;122;120;92;30;0;30;0;19;0;0;0;0;0;0;30;0;0;30;26;4;7;19;26;4;7;19;26;4;2;24;25;5;4;21\n'
)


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
    """Return the clauses after the FROM target (WHERE / ORDER BY / LIMIT)."""
    match = re.search(r"\n(WHERE|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_referendum2023_is_a_cc0_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "PL"}]
    assert source["license_url"] == "https://dane.gov.pl/pl/dataset/4582"
    assert "CC0 1.0" in source["attribution"]
    assert "Krajowe Biuro Wyborcze" in source["attribution"]
    assert "Referendum" in source["attribution"]
    assert "17 October 2023" in source["authority"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"] == "https://danewyborcze.kbw.gov.pl/indexec7b.html?title=Referendum_2023"
    assert release["source_release"] == "2023-10-17"


def test_referendum2023_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert list(rows) == TABLE_IDS
    for table_id, (_name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert "delim = chr(59)" in path
        assert "header = true" in path
        assert f"read_csv('{MEMBERS[table_id]}'" in path
        assert len(duckdb.extract_statements(path)) == 1
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert check_source_sql(SOURCE_ID, path) is True

    assert "'Nr komisji': 'BIGINT'" in rows["precinct_results"][2]
    assert "'TERYT Gminy': 'BIGINT'" in rows["precinct_results"][2]
    assert "'TERYT Gminy': 'BIGINT'" in rows["municipality_results"][2]
    assert "types" not in rows["county_results"][2]


def test_referendum2023_precinct_reader_keeps_the_layout_of_the_kbw_member(tmp_path: Path) -> None:
    """Run the precinct facade SQL against a two-row fixture in the exact KBW layout."""
    fixture = tmp_path / "wyniki_referendum_po_obwodach_utf8.csv"
    fixture.write_text(MINI_PRECINCTS, encoding="utf-8")
    path = _discovery_rows()["precinct_results"][2].replace(MEMBERS["precinct_results"], fixture.as_posix())

    relation = duckdb.connect().sql(path)
    assert len(relation.columns) == 42
    assert relation.columns[:6] == ["Nr komisji", "Siedziba", "TERYT Gminy", "Gmina", "Powiat", "Województwo"]
    assert relation.columns[-16:] == QUESTION_COLUMNS
    types = dict(zip(relation.columns, (str(t) for t in relation.types)))
    assert types["Nr komisji"] == "BIGINT"
    assert types["TERYT Gminy"] == "BIGINT"
    assert types["Liczba kart ważnych"] == "BIGINT"
    assert types["Sprawa 4 - Liczba głosów nie"] == "BIGINT"
    assert {types[c] for c in ("Siedziba", "Gmina", "Powiat", "Województwo")} == {"VARCHAR"}

    rows = relation.order('"Nr komisji"').fetchall()
    assert [(row[0], row[2], row[4], row[5]) for row in rows] == [
        (1, 20101, "bolesławiecki", "dolnośląskie"),
        (1000, None, "statki", None),
    ]
    # Bolesławiec precinct 1: valid ballots 619 = question 1 valid 557 + invalid 62; yes 27, no 530.
    by_name = dict(zip(relation.columns, rows[0]))
    assert by_name["Liczba kart ważnych"] == 619
    assert by_name["Sprawa 1 - Liczba głosów ważnych"] + by_name["Sprawa 1 - Liczba głosów nieważnych"] == 619
    assert (by_name["Sprawa 1 - Liczba głosów tak"], by_name["Sprawa 1 - Liczba głosów nie"]) == (27, 530)


def test_referendum2023_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "referendum2023"
        assert validation["source_release"] == "2023-10-17"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert MEMBERS[table_id] in direct_sql
        assert "delim = ';'" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "zipfs" not in odd_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)
        for clause in validation["order_by"]:
            assert clause in _after_from(odd_sql)
        assert '"Liczba kart ważnych"' in _select_list(odd_sql)


def test_referendum2023_hints_and_warnings() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        hints = table["columns_hint"]
        for n in range(1, 5):
            assert f"Sprawa {n} - Liczba głosów tak" in hints
        assert "Liczba osób uprawnionych do głosowania" in hints
        assert "Liczba kart ważnych" in hints
        warnings = "\n".join(table["warnings"])
        assert "double-quote" in warnings
        assert "Smoke sample" in warnings
        assert any("question number 1 to 4" in item for item in table["ask_for"])

    precinct_warnings = "\n".join(tables["precinct_results"]["warnings"])
    for fragment in (
        "Czy popierasz wyprzedaż majątku państwowego",
        "Czy popierasz podniesienie wieku emerytalnego",
        "Czy popierasz likwidację bariery",
        "Czy popierasz przyjęcie tysięcy nielegalnych imigrantów",
        "NULL TERYT Gminy",
        "zipfs",
        "odd.kbw.sejm2023",
    ):
        assert fragment in precinct_warnings
    assert "TERYT Gminy" in tables["precinct_results"]["columns_hint"]
    assert "Siedziba" in tables["precinct_results"]["columns_hint"]

    municipality_warnings = "\n".join(tables["municipality_results"]["warnings"])
    assert "ship precincts" in municipality_warnings
    assert "lpad" in municipality_warnings
    assert "Liczba komisji" in tables["municipality_results"]["columns_hint"]

    county_hints = tables["county_results"]["columns_hint"]
    assert "Powiat" in county_hints and "Województwo" in county_hints
    assert "TERYT" not in county_hints
    county_warnings = "\n".join(tables["county_results"]["warnings"])
    assert "no TERYT code" in county_warnings
    assert "29,532,595" in county_warnings
