from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql

REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kbw.european-parliament"
NAMESPACE = "odd.kbw_european_parliament.latest"
TABLE_IDS = ["candidates", "municipality_protocols", "municipality_list_votes"]
BASE = "https://danewyborcze.kbw.gov.pl/dane"
CANDIDATES_2024 = f"zip://{BASE}/2024/parlament_eu/kandydaci_csv.zip/kandydaci_utf8.csv"
CANDIDATES_2019 = f"zip://{BASE}/2019/parlament_eu/kandydaci_csv.zip/kandydaci.csv"
GMINAS_2024 = f"zip://{BASE}/2024/parlament_eu/wyniki_gl_na_listy_po_gminach_csv.zip/wyniki_gl_na_listy_po_gminach_utf8.csv"
GMINAS_2019 = f"zip://{BASE}/2019/parlament_eu/wyniki_gl_na_listy_po_gminach_csv.zip/wyniki_gl_na_listy_po_gminach.csv"
CANDIDATE_COLUMNS = [
    "election_year", "district", "list_number", "list_position", "last_name", "first_names", "committee", "committee_type",
    "sex", "occupation", "residence", "residence_teryt", "residence_gmina", "party_membership", "endorsement", "votes",
    "list_share_pct", "district_share_pct", "elected",
]  # fmt: skip
CANDIDATE_TYPES = [
    "INTEGER", "BIGINT", "BIGINT", "BIGINT", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR",
    "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT", "DOUBLE", "DOUBLE", "BOOLEAN",
]  # fmt: skip
GEO_COLUMNS = ["election_year", "teryt", "unit", "powiat", "voivodeship", "district"]
PROTOCOL_COLUMNS = GEO_COLUMNS + [
    "eligible_voters", "ballots_issued", "postal_packages_sent", "ballots_from_box", "valid_ballots", "invalid_votes", "valid_votes",
]  # fmt: skip
LIST_VOTE_COLUMNS = GEO_COLUMNS + ["committee", "votes"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

PIS = "KOMITET WYBORCZY PRAWO I SPRAWIEDLIWOŚĆ"
KO = "KOALICYJNY KOMITET WYBORCZY KOALICJA OBYWATELSKA"
KE = "KOALICYJNY KOMITET WYBORCZY KOALICJA EUROPEJSKA PO PSL SLD .N ZIELONI"
KONF = "KOMITET WYBORCZY WYBORCÓW KONFEDERACJA KORWIN BRAUN LIROY NARODOWCY"
CHRISTI = "KOMITET WYBORCZY RUCH PRAWDZIWA EUROPA - EUROPA CHRISTI"

# Miniature candidate files in the real 2024 (BOM, 'Nazwisko i imiona') and 2019 (separate
# 'Nazwisko' / 'Imiona', 'Nazwa', 'Czy przyznano mandat') layouts, decimal-comma percents.
MINI_CANDIDATES_2024 = (
    "\ufeff\"Nr okręgu\";\"Nr listy\";\"Pozycja na liście\";\"Nazwisko i imiona\";\"Nazwa komitetu\";\"Płeć\";\"Zawód\";"
    '"Miejsce zamieszkania";"TERYT m. z.";"Gmina m. z.";"Przynależność do partii";"Poparcie";"Liczba głosów";'
    '"Procent głosów oddanych na listę";"Procent głosów oddanych w okręgu";"Czy uzyskał mandat"\r\n'
    f'11;5;1;"Borys Piotr BUDKA";"{KO}";"Mężczyzna";"poseł";"Katowice";"246901";"m. Katowice";'
    '"członek partii politycznej: Platforma Obywatelska RP";;334842;58,61;25,14;"Tak"\r\n'
    f'1;7;3;"Dorota Irvina ARCISZEWSKA-MIELEWCZYK";"{PIS}";"Kobieta";"ekonomistka";"Gdynia";"226201";"m. Gdynia";'
    '"członek partii politycznej: Prawo i Sprawiedliwość";;17105;8,20;2,30;"Nie"\r\n'
    '4;3;1;"Jan Maria DE VAN";"KOMITET WYBORCZY WYBORCÓW BEZPARTYJNI SAMORZĄDOWCY-NORMALNA POLSKA W NORMALNEJ EUROPIE";'
    '"Mężczyzna";"samorządowiec";"Płock";"146201";"m. Płock";"nie należy do partii politycznej";;1200;10,00;0,09;"Nie"\r\n'
)
MINI_CANDIDATES_2019 = (
    '"Numer okręgu";"Siedziba OKW";"Numer listy";"Nazwa";"Typ";"Numer na liście";"Nazwisko";"Imiona";"Płeć";"Zawód";'
    '"Miejscowość zamieszkania";"Kod TERYT";"Gmina miejsca zamieszkania";"Przynależność do partii";"Poparcie";'
    '"Liczba głosów";"Procent głosów oddanych na listę";"Procent głosów oddanych w okręgu";"Czy przyznano mandat"\r\n'
    f'10;"Kraków";4;"{PIS}";"Komitet wyborczy partii politycznej";1;"SZYDŁO";"Beata Maria";"Kobieta";"parlamentarzysta";'
    '"Przecieszyn";"121302";"gm. Brzeszcze";"członek partii politycznej: Prawo i Sprawiedliwość";;525811;53,61;30,2;"Tak"\r\n'
    f'1;"Gdańsk";1;"{KONF}";"Komitet wyborczy wyborców";1;"MENTZEN";"Sławomir Jerzy";"Mężczyzna";"doradca podatkowy";'
    '"Toruń";"046301";"m. Toruń";"nie należy do partii politycznej";"Partia KORWiN";16718;50,37;2,02;"Nie"\r\n'
)
# Miniature gmina files: 2024 writes TERYT without the leading zero, leaves city counties
# (Kraków) without a code and lists countries abroad; 2019 keeps the zero, names cities
# 'm. X', has one 'zagranica' row and one all-empty committee column.
MINI_GMINAS_2024 = (
    '\ufeff"TERYT Gminy";"Gmina";"Powiat";"Województwo";"Nr okręgu";"Liczba komisji";"Liczba uwzględnionych komisji";'
    '"Komisja otrzymała kart do głosowania";"Liczba wyborców uprawnionych do głosowania";'
    '"Liczba wyborców, którym wydano karty do głosowania w lokalu wyborczym";"Liczba wyborców, którym wysłano pakiety wyborcze";'
    '"Liczba wyborców, którym wydano karty do głosowania w lokalu wyborczym oraz w głosowaniu korespondencyjnym (łącznie)";'
    '"Liczba kart wyjętych z urny";"Liczba kart nieważnych";"Liczba kart ważnych";"Liczba głosów nieważnych";'
    '"Liczba głosów ważnych oddanych łącznie na wszystkie listy kandydatów";'
    f'"{KO}";"{PIS}";"KOMITET WYBORCZY NORMALNY KRAJ"\r\n'
    '20101;"m. Bolesławiec";"bolesławiecki";"dolnośląskie";12;24;24;27882;28497;11352;4;11356;11356;0;11356;71;11285;4974;3434;\r\n'
    ';;"Kraków";"małopolskie";10;456;456;580000;590303;302535;206;302741;302700;55;302645;896;301749;150000;100000;34\r\n'
    ';"Niemcy";"zagranica";;4;30;30;14500;14094;12389;0;12389;12389;5;12384;36;12348;7000;3000;\r\n'
)
MINI_GMINAS_2019 = (
    '"TERYT";"Jednostka terytorialna";"Komisja otrzymała kart do głosowania";"Liczba wyborców uprawnionych do głosowania";'
    '"Liczba wyborców, którym wydano karty do głosowania";"Liczba wyborców, którym wysłano pakiety wyborcze";'
    '"Liczba kart wyjętych z urny";"Liczba kart nieważnych";"Liczba kart ważnych";"Liczba głosów nieważnych";'
    '"Liczba głosów ważnych oddanych łącznie na wszystkie listy kandydatów";'
    f'"{KE} - ZPOW-603-7/19";"{PIS} - ZPOW-603-5/19";"{CHRISTI} - ZPOW-603-9/19"\r\n'
    '"020101";"m. Bolesławiec";23581;30273;13631;7;13638;0;13638;90;13548;6408;4875;\r\n'
    '"126101";"m. Kraków";600000;586275;330811;101;330852;98;330754;1575;329179;144615;118494;\r\n'
    '"149901";"zagranica";120000;111630;98262;0;98249;15;98234;565;97669;60000;20000;\r\n'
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


def _local_sql(table_id: str, tmp_path: Path) -> str:
    """Return the table's facade SQL pointed at local copies of the four members."""
    files = {
        CANDIDATES_2024: ("kandydaci_utf8.csv", MINI_CANDIDATES_2024),
        CANDIDATES_2019: ("kandydaci.csv", MINI_CANDIDATES_2019),
        GMINAS_2024: ("gminy_2024.csv", MINI_GMINAS_2024),
        GMINAS_2019: ("gminy_2019.csv", MINI_GMINAS_2019),
    }
    sql = _discovery_rows()[table_id][2]
    for url, (name, text) in files.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        sql = sql.replace(url, str(path))
    return sql


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\n(WHERE|GROUP BY|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_european_parliament_is_a_cc0_kbw_source_with_zipfs() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "PL"}]
    assert source["license_url"] == "https://dane.gov.pl/pl/dataset/4582"
    assert "CC0 1.0" in source["attribution"] and "Krajowe Biuro Wyborcze" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "Kodeks wyborczy" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"].startswith("https://danewyborcze.kbw.gov.pl/")
    assert release["source_release"] == "2024-06-10"


def test_european_parliament_discovery_sql_is_safe_and_reads_both_elections() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert list(rows) == TABLE_IDS
    for table_id, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.extract_statements(path)) == 1
        assert check_source_sql(SOURCE_ID, path) is True
        assert "UNION ALL" in path

    candidates = rows["candidates"][2]
    assert f"read_csv('{CANDIDATES_2024}'" in candidates and f"read_csv('{CANDIDATES_2019}'" in candidates
    assert candidates.count("decimal_separator = ','") == 2
    assert "'TERYT m. z.': 'VARCHAR'" in candidates and "'Kod TERYT': 'VARCHAR'" in candidates
    for table_id in ("municipality_protocols", "municipality_list_votes"):
        path = rows[table_id][2]
        assert f"read_csv('{GMINAS_2024}'" in path and f"read_csv('{GMINAS_2019}'" in path
        assert "'TERYT Gminy': 'VARCHAR'" in path and "'TERYT': 'VARCHAR'" in path
        assert f"'{CHRISTI} - ZPOW-603-9/19': 'BIGINT'" in path
        assert "lpad(g24.\"TERYT Gminy\", 6, '0')" in path
    assert "UNPIVOT" not in rows["municipality_protocols"][2]
    assert rows["municipality_list_votes"][2].count("UNPIVOT") == 2
    assert "regexp_replace(committee, ' - ZPOW-603-[0-9]+/19$', '')" in rows["municipality_list_votes"][2]


def test_european_parliament_candidates_reader_maps_both_layouts(tmp_path: Path) -> None:
    con = duckdb.connect()
    sql = _local_sql("candidates", tmp_path)

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(CANDIDATE_COLUMNS, CANDIDATE_TYPES))

    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY election_year, votes DESC").fetchall()
    assert [(r[0], r[1], r[2], r[3], r[4], r[5], r[7], r[8], r[11], r[14], r[15], r[16], r[17], r[18]) for r in rows] == [
        (2019, 10, 4, 1, "SZYDŁO", "Beata Maria", "party", "female", "121302", None, 525811, 53.61, 30.2, True),
        (2019, 1, 1, 1, "MENTZEN", "Sławomir Jerzy", "voters", "male", "046301", "Partia KORWiN", 16718, 50.37, 2.02, False),
        (2024, 11, 5, 1, "BUDKA", "Borys Piotr", "coalition", "male", "246901", None, 334842, 58.61, 25.14, True),
        (2024, 1, 7, 3, "ARCISZEWSKA-MIELEWCZYK", "Dorota Irvina", "party", "female", "226201", None, 17105, 8.2, 2.3, False),
        (2024, 4, 3, 1, "DE VAN", "Jan Maria", "voters", "male", "146201", None, 1200, 10.0, 0.09, False),
    ]
    # Committee, residence and party columns come through under the same names for both years.
    assert [(r[6], r[10], r[12]) for r in rows[:1]] == [(PIS, "Przecieszyn", "gm. Brzeszcze")]
    assert rows[2][13] == "członek partii politycznej: Platforma Obywatelska RP"
    assert con.execute(
        f"SELECT committee, count(*) FILTER (elected) FROM ({sql}) WHERE election_year = 2024 GROUP BY 1 ORDER BY 2 DESC LIMIT 1"
    ).fetchone() == (KO, 1)


def test_european_parliament_gmina_readers_pad_teryt_fill_cities_and_unpivot(tmp_path: Path) -> None:
    con = duckdb.connect()
    protocols = _local_sql("municipality_protocols", tmp_path)
    list_votes = _local_sql("municipality_list_votes", tmp_path)

    assert [d[0] for d in con.execute(f"DESCRIBE {protocols}").fetchall()] == PROTOCOL_COLUMNS
    assert [d[1] for d in con.execute(f"DESCRIBE {protocols}").fetchall()] == ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR"] + ["BIGINT"] * 8
    assert [d[0] for d in con.execute(f"DESCRIBE {list_votes}").fetchall()] == LIST_VOTE_COLUMNS

    rows = con.execute(f"SELECT * FROM ({protocols}) ORDER BY election_year, teryt NULLS LAST").fetchall()
    assert [r[:6] for r in rows] == [
        (2019, "020101", "m. Bolesławiec", "bolesławiecki", "dolnośląskie", 12),
        (2019, "126101", "m. Kraków", "Kraków", "małopolskie", 10),
        (2019, "149901", "zagranica", None, None, None),
        # 2024: '20101' padded, Kraków's code taken from the 2019 city row, a country abroad without a code.
        (2024, "020101", "m. Bolesławiec", "bolesławiecki", "dolnośląskie", 12),
        (2024, "126101", "m. Kraków", "Kraków", "małopolskie", 10),
        (2024, None, "Niemcy", "zagranica", None, 4),
    ]
    # Protocol counts: 2019 ballots_issued is the in-person column, 2024 the (łącznie) total.
    assert rows[1][6:] == (586275, 330811, 101, 330852, 330754, 1575, 329179)
    assert rows[4][6:] == (590303, 302741, 206, 302700, 302645, 896, 301749)

    votes = con.execute(f"SELECT election_year, teryt, unit, committee, votes FROM ({list_votes}) ORDER BY election_year, teryt NULLS LAST, votes DESC").fetchall()
    assert votes == [
        (2019, "020101", "m. Bolesławiec", KE, 6408),
        (2019, "020101", "m. Bolesławiec", PIS, 4875),
        (2019, "126101", "m. Kraków", KE, 144615),
        (2019, "126101", "m. Kraków", PIS, 118494),
        (2019, "149901", "zagranica", KE, 60000),
        (2019, "149901", "zagranica", PIS, 20000),
        (2024, "020101", "m. Bolesławiec", KO, 4974),
        (2024, "020101", "m. Bolesławiec", PIS, 3434),
        (2024, "126101", "m. Kraków", KO, 150000),
        (2024, "126101", "m. Kraków", PIS, 100000),
        (2024, "126101", "m. Kraków", "KOMITET WYBORCZY NORMALNY KRAJ", 34),
        (2024, None, "Niemcy", KO, 7000),
        (2024, None, "Niemcy", PIS, 3000),
    ]
    # The empty 2019 committee column yields no rows, and the suffix is gone from every 2019 name.
    assert con.execute(f"SELECT count(*) FROM ({list_votes}) WHERE committee LIKE '%ZPOW%' OR committee LIKE '%CHRISTI%'").fetchone() == (0,)
    # Cross-year join on teryt, and list votes per unit add up to the protocol's valid votes where lists are complete.
    assert con.execute(
        f"SELECT count(*) FROM ({protocols}) a JOIN ({protocols}) b ON a.teryt = b.teryt AND a.election_year = 2019 AND b.election_year = 2024"
    ).fetchone() == (2,)
    assert con.execute(
        f"SELECT sum(votes) FROM ({list_votes}) WHERE election_year = 2019 AND teryt = '126101'"
    ).fetchone() == (144615 + 118494,)


def test_european_parliament_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        (validation,) = table["validations"]
        assert validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2024-06-10"
        assert validation["compare"] == "exact"
        assert validation["limit"] in (2, 3, 5)
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {NAMESPACE}.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        if table_id == "candidates":
            assert CANDIDATES_2024 in direct_sql and "WHERE election_year = 2024" in odd_sql
            assert "ORDER BY votes DESC, committee\nLIMIT 5;" in direct_sql and "ORDER BY votes DESC, committee\nLIMIT 5;" in odd_sql
        elif table_id == "municipality_protocols":
            assert GMINAS_2019 in direct_sql and GMINAS_2024 in direct_sql
            assert "WHERE TERYT = '126101'" in direct_sql and "WHERE Powiat = 'Kraków' AND \"TERYT Gminy\" IS NULL" in direct_sql
            assert "WHERE teryt = '126101'" in odd_sql
            assert "ORDER BY election_year\nLIMIT 2;" in direct_sql and "ORDER BY election_year\nLIMIT 2;" in odd_sql
        else:
            assert GMINAS_2019 in direct_sql and "UNPIVOT" in direct_sql
            assert "WHERE election_year = 2019" in odd_sql
            assert "ORDER BY votes DESC\nLIMIT 3;" in direct_sql and "ORDER BY votes DESC\nLIMIT 3;" in odd_sql


def test_european_parliament_hints_and_warnings_cover_years_teryt_and_names() -> None:
    tables = _tables()

    candidates = tables["candidates"]
    assert list(candidates["columns_hint"]) == CANDIDATE_COLUMNS
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "Always filter election_year" in candidate_warnings
    assert "never by list_number across years" in candidate_warnings
    assert "11,761,825" in candidate_warnings and "13,647,311" in candidate_warnings
    assert "SZYNKOWSKI VEL SĘK" in candidate_warnings
    assert "real people" in candidate_warnings
    assert "zipfs" in candidate_warnings
    assert any("2019 or 2024" in item for item in candidates["ask_for"])

    protocols = tables["municipality_protocols"]
    assert list(protocols["columns_hint"]) == PROTOCOL_COLUMNS
    protocol_warnings = "\n".join(protocols["warnings"])
    assert "Join the two years on teryt" in protocol_warnings
    assert "18 districts" in protocol_warnings
    assert "'149901'" in protocol_warnings and "90 countries" in protocol_warnings
    assert "ballots_issued / eligible_voters" in protocol_warnings
    assert "29,098,155" in protocol_warnings

    list_votes = tables["municipality_list_votes"]
    assert list(list_votes["columns_hint"]) == LIST_VOTE_COLUMNS
    list_warnings = "\n".join(list_votes["warnings"])
    assert "A missing row means no list, not zero votes" in list_warnings
    assert "EUROPA CHRISTI" in list_warnings
    assert "PARTITION BY election_year, teryt" in list_warnings
    assert "%PRAWO I SPRAWIEDLIWOŚĆ%" in list_warnings
