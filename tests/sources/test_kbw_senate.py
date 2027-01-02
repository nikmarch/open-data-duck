from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kbw.senate"
NAMESPACE = "odd.kbw_senate.latest"
TABLE_IDS = ["candidates", "precinct_turnout_2023", "precinct_candidate_votes_2019"]
BASE_2019 = "zip://https://danewyborcze.kbw.gov.pl/dane/2019/sejmsenat/"
BASE_2023 = "zip://https://danewyborcze.kbw.gov.pl/dane/2023/sejmsenat/"
CANDIDATES_2023 = BASE_2023 + "kandydaci_senat_csv.zip/kandydaci_senat_utf8.csv"
CANDIDATES_2019 = BASE_2019 + "kandydaci_senat_csv.zip/kandydaci_senat.csv"
PROTOCOLS_2023 = BASE_2023 + "protokoly_po_obwodach_senat_csv.zip/protokoly_po_obwodach_senat_utf8.csv"
PRECINCT_ZIP_2019 = BASE_2019 + "wyniki_gl_na_kand_po_obwodach_senat_csv.zip"
CANDIDATE_COLUMNS = [
    "election_year", "district", "ballot_position", "candidate_name", "committee", "sex", "occupation", "residence",
    "residence_teryt", "residence_gmina", "party_membership", "endorsement", "votes", "vote_share_pct", "elected",
]
CANDIDATE_TYPES = [
    "INTEGER", "BIGINT", "BIGINT", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR",
    "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT", "DOUBLE", "BOOLEAN",
]
PRECINCT_VOTE_COLUMNS = [
    "district", "precinct_number", "teryt_gmina", "area_type", "precinct_type", "precinct_seat", "gmina", "powiat",
    "wojewodztwo", "eligible_voters", "ballots_issued", "ballots_cast", "valid_ballots", "invalid_votes", "valid_votes",
    "candidate_name", "votes",
]
PRECINCT_VOTE_TYPES = ["BIGINT", "BIGINT"] + ["VARCHAR"] * 7 + ["BIGINT"] * 6 + ["VARCHAR", "BIGINT"]
# The 32 protocol columns of the 2019 per-district files, in source order (the candidate
# columns follow them and differ per district).
PROTOCOL_HEADER_2019 = [
    "Symbol kontrolny", "Kod TERYT", "Okręg", "Numer", "Typ obszaru", "Typ obwodu", "Siedziba", "Gmina", "Powiat",
    "Województwo", "Komisja otrzymała kart do głosowania", "Liczba wyborców uprawnionych do głosowania",
    "Nie wykorzystano kart do głosowania", "Liczba wyborców, którym wydano karty do głosowania",
    "Liczba wyborców głosujących przez pełnomocnika",
    "Liczba wyborców głosujących na podstawie zaświadczenia o prawie do głosowania",
    "Liczba wyborców, którym wysłano pakiety wyborcze", "Liczba otrzymanych kopert zwrotnych",
    "Liczba kopert zwrotnych, w których nie było oświadczenia o osobistym i tajnym oddaniu głosu",
    "Liczba kopert zwrotnych, w których oświadczenie nie było podpisane",
    "Liczba kopert zwrotnych, w których nie było koperty na kartę do głosowania",
    "Liczba kopert zwrotnych, w których znajdowała się niezaklejona koperta na kartę do głosowania",
    "Liczba kopert na kartę do głosowania wrzuconych do urny", "Liczba kart wyjętych z urny",
    "W tym liczba kart wyjętych z kopert na kartę do głosowania", "Liczba kart nieważnych", "Liczba kart ważnych",
    "Liczba głosów nieważnych",
    "W tym z powodu postawienia znaku „X” obok nazwiska dwóch lub większej liczby kandydatów",
    "W tym z powodu niepostawienia znaku „X” obok nazwiska żadnego kandydata",
    "W tym z powodu postawienia znaku „X” wyłącznie obok skreślonego nazwiska kandydata",
    "Liczba głosów ważnych oddanych łącznie na wszystkich kandydatów",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Miniature candidate files in the two source layouts. 2023: "Nazwisko i imiona", decimal-comma
# percent; 2019: "Nazwisko" + "Imiona", the share as a fraction of 1 with a decimal point.
MINI_CANDIDATES_2023 = (
    "Nr okręgu;Pozycja na liście;Nazwisko i imiona;Nazwa komitetu;Płeć;Zawód;Miejsce zamieszkania;TERYT m. z.;"
    "Gmina m. z.;Przynależność do partii;Poparcie;Liczba głosów;Procent głosów oddanych w okręgu;Czy przyznano mandat\n"
    "1;1;Kamil Sebastian BARCZYK;KOMITET WYBORCZY KONFEDERACJA WOLNOŚĆ I NIEPODLEGŁOŚĆ;Mężczyzna;prawnik;Legnica;026201;m. Legnica;nie należy do partii politycznej;;14070;6,34;Nie\n"
    "1;2;Rafał Józef ŚLUSARZ;KOMITET WYBORCZY PRAWO I SPRAWIEDLIWOŚĆ;Mężczyzna;lekarz;Gryfów Śląski;021201;gm. Gryfów Śląski;członek partii politycznej: Prawo i Sprawiedliwość;;110939;50,01;Tak\n"
    "1;3;Waldemar Włodzimierz WITKOWSKI;KOALICYJNY KOMITET WYBORCZY KOALICJA OBYWATELSKA PO .N IPL ZIELONI;Mężczyzna;lekarz;Bolesławiec;020101;m. Bolesławiec;nie należy do partii politycznej;;96817;43,65;Nie\n"
)
MINI_CANDIDATES_2019 = (
    "Nr okręgu;Siedziba OKW;Nazwa komitetu;Sygnatura;Typ;Pozycja na liście;Nazwisko;Imiona;Płeć;Zawód;"
    "Miejsce zamieszkania;TERYT m. z.;Gmina m.z.;Przynależność do partii;Poparcie;Liczba głosów;"
    "Procent głosów oddanych w okręgu;Czy przyznano mandat\n"
    "1;Legnica;KOALICYJNY KOMITET WYBORCZY KOALICJA OBYWATELSKA PO .N IPL ZIELONI;ZPOW-601-6/19;Koalicyjny komitet wyborczy;1;KOZAKIEWICZ;Władysław;Mężczyzna;nauczyciel;Leszno;306301;m. Leszno;nie należy do partii politycznej;;43529;0.3692434280285358;Nie\n"
    "1;Legnica;KOMITET WYBORCZY WYBORCÓW KOALICJA BEZPARTYJNI I SAMORZĄDOWCY;ZPOW-601-10/19;Komitet wyborczy wyborców;2;ROMAN;Piotr;Mężczyzna;wyższy urzędnik samorządowy - prezydent miasta;Bolesławiec;020101;m. Bolesławiec;nie należy do partii politycznej;;28938;0.2454723591235675;Nie\n"
    "1;Legnica;KOMITET WYBORCZY PRAWO I SPRAWIEDLIWOŚĆ;ZPOW-601-9/19;Komitet wyborczy partii politycznej;3;ŚLUSARZ;Rafał Józef;Mężczyzna;lekarz;Gryfów Śląski;021201;gm. Gryfów Śląski;członek partii politycznej: Prawo i Sprawiedliwość;;45420;0.3852842128478967;Tak\n"
)


def _protocol_row(values: list[str], candidate_votes: list[str]) -> str:
    return ";".join(values + candidate_votes) + "\n"


def _mini_precinct_file(
    district: int, candidates: list[str], precincts: list[tuple[list[str], list[str]]]
) -> str:
    header = ";".join(PROTOCOL_HEADER_2019 + candidates) + "\n"
    return header + "".join(_protocol_row(values, votes) for values, votes in precincts)


def _precinct(teryt: str | None, district: int, number: int, seat: str, gmina: str | None, counts: list[str]) -> list[str]:
    # Symbol kontrolny, Kod TERYT, Okręg, Numer, Typ obszaru, Typ obwodu, Siedziba, Gmina, Powiat, Województwo,
    # then the 22 numeric protocol columns. Precincts abroad (the '149901' pseudo-gmina and the
    # NULL-TERYT military bases) are typed 'zagranica' like in the source.
    abroad = teryt is None or teryt == "149901"
    area = "zagranica" if abroad else "miasto"
    return [
        f"sym-{district}-{number}", "" if teryt is None else teryt, str(district), str(number), area, area if abroad else "stały",
        seat, "" if gmina is None else gmina, "" if gmina is None else "powiat", "" if gmina is None else "woj.",
        *counts,
    ]


def _counts(eligible: int, issued: int, cast: int, valid_ballots: int, invalid: int, valid_votes: int) -> list[str]:
    # 22 numeric protocol columns: received, eligible, unused, issued, proxy, certificate, postal sent, returned,
    # 4 defective-return columns, envelopes in box, cast, of which postal, invalid ballots, valid ballots,
    # invalid votes, 3 reasons, valid votes.
    return [
        str(eligible), str(eligible), str(eligible - issued), str(issued), "0", "0", "0", "0",
        "0", "0", "0", "0", "0", str(cast), "0", "0", str(valid_ballots),
        str(invalid), str(invalid), "0", "0", str(valid_votes),
    ]


DASHES = ["-"] * 22
ABROAD = _precinct(None, 44, 89, "Al Asad Air Base (AAAB), Al Asad, Republika Iraku", None, DASHES)
# District 1 file: two Bolesławiec precincts plus the repeated district-44 base precinct with '-' counts.
MINI_DISTRICT_1 = _mini_precinct_file(
    1,
    ["Władysław KOZAKIEWICZ", "Piotr ROMAN", "Rafał Józef ŚLUSARZ"],
    [
        (_precinct("020101", 1, 1, "Szkoła Podstawowa Nr 3, Bolesławiec", "m. Bolesławiec", _counts(1522, 888, 888, 888, 12, 876)), ["225", "375", "276"]),
        (_precinct("020101", 1, 2, "Szkoła Podstawowa Nr 3, Bolesławiec", "m. Bolesławiec", _counts(1338, 877, 877, 877, 11, 866)), ["280", "374", "212"]),
        (ABROAD, ["-", "-", "-"]),
    ],
)
# District 44 file: one Warsaw precinct, one embassy precinct and the same base precinct, now at home.
MINI_DISTRICT_44 = _mini_precinct_file(
    44,
    ["Cezary Paweł KASPRZAK", "Marek RUDNICKI", "Kazimierz Michał UJAZDOWSKI"],
    [
        (_precinct("146501", 44, 1, "Warszawa, Mokotów", "Mokotów", _counts(1000, 800, 800, 800, 10, 790)), ["100", "300", "390"]),
        (_precinct("149901", 44, 133, "Londyn, Ambasada RP", "zagranica", _counts(5000, 4000, 4000, 4000, 20, 3980)), ["500", "758", "2722"]),
        (ABROAD, ["-", "-", "-"]),
    ],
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
    """Return the SELECT list (the text between the first SELECT and its FROM)."""
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / GROUP BY / ORDER BY / LIMIT)."""
    match = re.search(r"\n(WHERE|GROUP BY|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_senate_is_a_cc0_zipfs_source_with_three_tables() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "PL"}]
    assert source["license_url"] == "https://dane.gov.pl/pl/dataset/4582"
    assert "CC0 1.0" in source["attribution"] and "Krajowe Biuro Wyborcze" in source["attribution"]
    assert "unions" in source["attribution"] and "unpivots" in source["attribution"]
    assert "Kodeks wyborczy" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"] == "https://danewyborcze.kbw.gov.pl/indexc6e4.html?title=Parlament_2023"
    assert release["source_release"] == "2023-10-17"


def test_senate_discovery_sql_is_safe_and_names_the_kbw_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens; the
    # semicolon delimiter therefore goes through chr(59) in both the nested SQL and the JSON.
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert list(rows) == TABLE_IDS

    name, reader, path, layer, options = rows["candidates"]
    assert reader == "sql" and layer is None and options is None
    assert ";" not in path
    assert len(duckdb.extract_statements(path)) == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, path) is True
    assert f"read_csv('{CANDIDATES_2023}', delim = chr(59), header = true, decimal_separator = ','" in path
    assert f"read_csv('{CANDIDATES_2019}', delim = chr(59), header = true, types" in path
    assert "'TERYT m. z.': 'VARCHAR'" in path
    assert '"Imiona" || \' \' || "Nazwisko"' in path
    assert 'round("Procent głosów oddanych w okręgu" * 100, 2)' in path
    assert path.count("\"Czy przyznano mandat\" = 'Tak'") == 2

    name, reader, path, layer, options = rows["precinct_turnout_2023"]
    assert reader == "read_csv" and layer is None
    assert path == PROTOCOLS_2023
    assert json.loads(options) == {"header": True, "delim": ";"}

    name, reader, path, layer, options = rows["precinct_candidate_votes_2019"]
    assert reader == "sql" and layer is None and options is None
    assert ";" not in path
    assert len(duckdb.extract_statements(path)) == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, path) is True
    # The 100 district members are listed explicitly (globbing the ZIP directory takes 40 s).
    assert (
        f"read_csv(list_transform(range(1, 101), lambda i: '{PRECINCT_ZIP_2019}/wyniki_gl_na_kand_po_obwodach_senat_okr_' || i || '.csv')"
        in path
    )
    assert "union_by_name = true, all_varchar = true, filename = true" in path
    assert "WHERE CAST(\"Okręg\" AS BIGINT) = CAST(regexp_extract(filename, 'okr_([0-9]+)[.]csv$', 1) AS BIGINT)" in path
    assert "UNPIVOT" in path and "INTO NAME candidate_name VALUE votes_raw" in path
    excluded = re.search(r"COLUMNS\(\* EXCLUDE \((.*?)\)\) INTO NAME", path)
    assert excluded is not None
    assert re.findall(r'"([^"]+)"', excluded.group(1)) == PROTOCOL_HEADER_2019 + ["filename"]


def test_senate_candidates_reader_unions_both_layouts_under_one_schema(tmp_path: Path) -> None:
    file_2023 = tmp_path / "kandydaci_senat_utf8.csv"
    file_2019 = tmp_path / "kandydaci_senat.csv"
    file_2023.write_text(MINI_CANDIDATES_2023, encoding="utf-8")
    file_2019.write_text(MINI_CANDIDATES_2019, encoding="utf-8")
    sql = _discovery_rows()["candidates"][2]
    sql = sql.replace(CANDIDATES_2023, str(file_2023)).replace(CANDIDATES_2019, str(file_2019))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(CANDIDATE_COLUMNS, CANDIDATE_TYPES))

    rows = con.execute(
        f"SELECT election_year, district, ballot_position, candidate_name, committee, residence_teryt, residence_gmina, "
        f"votes, vote_share_pct, elected FROM ({sql}) ORDER BY election_year, ballot_position"
    ).fetchall()
    assert rows == [
        (2019, 1, 1, "Władysław KOZAKIEWICZ", "KOALICYJNY KOMITET WYBORCZY KOALICJA OBYWATELSKA PO .N IPL ZIELONI", "306301", "m. Leszno", 43529, 36.92, False),
        (2019, 1, 2, "Piotr ROMAN", "KOMITET WYBORCZY WYBORCÓW KOALICJA BEZPARTYJNI I SAMORZĄDOWCY", "020101", "m. Bolesławiec", 28938, 24.55, False),
        (2019, 1, 3, "Rafał Józef ŚLUSARZ", "KOMITET WYBORCZY PRAWO I SPRAWIEDLIWOŚĆ", "021201", "gm. Gryfów Śląski", 45420, 38.53, True),
        (2023, 1, 1, "Kamil Sebastian BARCZYK", "KOMITET WYBORCZY KONFEDERACJA WOLNOŚĆ I NIEPODLEGŁOŚĆ", "026201", "m. Legnica", 14070, 6.34, False),
        (2023, 1, 2, "Rafał Józef ŚLUSARZ", "KOMITET WYBORCZY PRAWO I SPRAWIEDLIWOŚĆ", "021201", "gm. Gryfów Śląski", 110939, 50.01, True),
        (2023, 1, 3, "Waldemar Włodzimierz WITKOWSKI", "KOALICYJNY KOMITET WYBORCZY KOALICJA OBYWATELSKA PO .N IPL ZIELONI", "020101", "m. Bolesławiec", 96817, 43.65, False),
    ]
    # The empty "Poparcie" column stays NULL, and one seat per district and year.
    assert con.execute(f"SELECT count(*) FILTER (endorsement IS NOT NULL), count(*) FILTER (elected) FROM ({sql})").fetchone() == (0, 2)


def test_senate_precinct_reader_unpivots_candidates_and_drops_repeated_abroad_rows(tmp_path: Path) -> None:
    (tmp_path / "wyniki_gl_na_kand_po_obwodach_senat_okr_1.csv").write_text(MINI_DISTRICT_1, encoding="utf-8")
    (tmp_path / "wyniki_gl_na_kand_po_obwodach_senat_okr_44.csv").write_text(MINI_DISTRICT_44, encoding="utf-8")
    sql = _discovery_rows()["precinct_candidate_votes_2019"][2]
    # Read the two local members through the same reader SQL; zipfs and httpfs are not needed offline.
    sql = sql.replace(
        f"list_transform(range(1, 101), lambda i: '{PRECINCT_ZIP_2019}/wyniki_gl_na_kand_po_obwodach_senat_okr_' || i || '.csv')",
        f"list_transform([1, 44], lambda i: '{tmp_path}/wyniki_gl_na_kand_po_obwodach_senat_okr_' || i || '.csv')",
    )
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(PRECINCT_VOTE_COLUMNS, PRECINCT_VOTE_TYPES))

    rows = con.execute(
        f"SELECT district, precinct_number, teryt_gmina, precinct_type, candidate_name, votes, eligible_voters, valid_votes "
        f"FROM ({sql}) ORDER BY district, precinct_number, candidate_name"
    ).fetchall()
    # District 1 contributes only its own two precincts (the repeated district-44 base row is
    # dropped there); district 44 keeps the base precinct once, with NULL counts from the '-'.
    assert rows == [
        (1, 1, "020101", "stały", "Piotr ROMAN", 375, 1522, 876),
        (1, 1, "020101", "stały", "Rafał Józef ŚLUSARZ", 276, 1522, 876),
        (1, 1, "020101", "stały", "Władysław KOZAKIEWICZ", 225, 1522, 876),
        (1, 2, "020101", "stały", "Piotr ROMAN", 374, 1338, 866),
        (1, 2, "020101", "stały", "Rafał Józef ŚLUSARZ", 212, 1338, 866),
        (1, 2, "020101", "stały", "Władysław KOZAKIEWICZ", 280, 1338, 866),
        (44, 1, "146501", "stały", "Cezary Paweł KASPRZAK", 100, 1000, 790),
        (44, 1, "146501", "stały", "Kazimierz Michał UJAZDOWSKI", 390, 1000, 790),
        (44, 1, "146501", "stały", "Marek RUDNICKI", 300, 1000, 790),
        (44, 89, None, "zagranica", "Cezary Paweł KASPRZAK", None, None, None),
        (44, 89, None, "zagranica", "Kazimierz Michał UJAZDOWSKI", None, None, None),
        (44, 89, None, "zagranica", "Marek RUDNICKI", None, None, None),
        (44, 133, "149901", "zagranica", "Cezary Paweł KASPRZAK", 500, 5000, 3980),
        (44, 133, "149901", "zagranica", "Kazimierz Michał UJAZDOWSKI", 2722, 5000, 3980),
        (44, 133, "149901", "zagranica", "Marek RUDNICKI", 758, 5000, 3980),
    ]
    # Candidate columns of the other district never leak across files (union_by_name NULLs are dropped by UNPIVOT).
    assert con.execute(f"SELECT count(*) FROM ({sql}) WHERE district = 1 AND candidate_name LIKE '%UJAZDOWSKI'").fetchone() == (0,)
    # sum(votes) per precinct equals the precinct's valid votes wherever counts were published.
    assert con.execute(
        f"SELECT count(*) FROM (SELECT district, precinct_number, sum(votes) AS s, any_value(valid_votes) AS v FROM ({sql}) GROUP BY ALL) WHERE s IS DISTINCT FROM v"
    ).fetchone() == (0,)


def test_senate_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2023-10-17"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        if table_id == "precinct_turnout_2023":
            assert PROTOCOLS_2023 in direct_sql
            assert _select_list(direct_sql) == _select_list(odd_sql)
            assert _after_from(direct_sql) == _after_from(odd_sql)
            assert validation["limit"] == 5
        elif table_id == "candidates":
            # The control reads the 2023 file only; the facade filters the unioned table on election_year.
            assert CANDIDATES_2023 in direct_sql and CANDIDATES_2019 not in direct_sql
            assert "WHERE election_year = 2023" in odd_sql
            assert "ORDER BY votes DESC, committee\nLIMIT 5;" in direct_sql
            assert "ORDER BY votes DESC, committee\nLIMIT 5;" in odd_sql
            assert validation["limit"] == 5
        else:
            # The control unpivots the three district-1 candidate columns of the district-1 member itself.
            assert f"{PRECINCT_ZIP_2019}/wyniki_gl_na_kand_po_obwodach_senat_okr_1.csv" in direct_sql
            assert "UNPIVOT" in direct_sql and '"Władysław KOZAKIEWICZ", "Piotr ROMAN", "Rafał Józef ŚLUSARZ"' in direct_sql
            assert "WHERE district = 1" in odd_sql
            assert "ORDER BY votes DESC, candidate_name\nLIMIT 3;" in direct_sql
            assert "ORDER BY votes DESC, candidate_name\nLIMIT 3;" in odd_sql
            assert validation["limit"] == 3


def test_senate_hints_and_warnings_cover_years_keys_and_the_empty_2023_files() -> None:
    tables = _tables()

    candidates = tables["candidates"]
    assert list(candidates["columns_hint"]) == CANDIDATE_COLUMNS
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "Always filter on election_year" in candidate_warnings
    assert "first-past-the-post" in candidate_warnings
    assert "do not divide by 100 again" in candidate_warnings
    assert "real people" in candidate_warnings
    assert "zipfs" in candidate_warnings
    assert any("2019 or 2023" in item for item in candidates["ask_for"])

    turnout = tables["precinct_turnout_2023"]
    assert set(turnout["columns_hint"]) <= {
        "Nr komisji", "Siedziba", "TERYT Gminy", "Gmina", "Powiat", "Województwo", "Nr okręgu", "Liczba komisji",
        "Liczba uwzględnionych komisji", "Komisja otrzymała kart do głosowania",
        "Liczba wyborców uprawnionych do głosowania", "Nie wykorzystano kart do głosowania",
        "Liczba wyborców, którym wydano karty do głosowania", "Liczba wyborców, którym wysłano pakiety wyborcze",
        "Liczba wyborców, którym wydano karty do głosowania w lokalu wyborczym oraz w głosowaniu korespondencyjnym (łącznie)",
        "Liczba wyborców głosujących przez pełnomocnika",
        "Liczba wyborców głosujących na podstawie zaświadczenia o prawie do głosowania",
        "Liczba otrzymanych kopert zwrotnych", "Liczba kopert na kartę do głosowania wrzuconych do urny",
        "Liczba kart wyjętych z urny", "W tym liczba kart wyjętych z kopert na kartę do głosowania",
        "Liczba kart nieważnych", "Liczba kart ważnych", "Liczba głosów nieważnych",
        "Liczba głosów ważnych oddanych łącznie na wszystkich kandydatów",
    }
    turnout_warnings = "\n".join(turnout["warnings"])
    assert "no votes per candidate" in turnout_warnings
    assert "wyniki_gl_na_kandydatow_po_obwodach_senat_csv.zip" in turnout_warnings
    assert '"TERYT Gminy" + "Nr komisji"' in turnout_warnings
    assert "district 44" in turnout_warnings
    assert "21,402,715" in turnout_warnings and "21,402,998" in turnout_warnings

    votes = tables["precinct_candidate_votes_2019"]
    assert list(votes["columns_hint"]) == PRECINCT_VOTE_COLUMNS
    votes_warnings = "\n".join(votes["warnings"])
    assert "repeated on every candidate row" in votes_warnings
    assert "teryt_gmina + precinct_number" in votes_warnings
    assert "military bases abroad" in votes_warnings and "NULL votes" in votes_warnings
    assert "18,200,552" in votes_warnings and "18,201,348" in votes_warnings
    assert "Only 2019 has per-candidate precinct votes" in votes_warnings
    assert "union_by_name" in votes_warnings
