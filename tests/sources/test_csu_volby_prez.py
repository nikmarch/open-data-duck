from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "csu.volby_prez"
NAMESPACE = "odd.csu_volby_prez.latest"
TABLE_IDS = ["precinct_results", "precinct_protocols", "candidates", "abroad_stations"]
DATA_ZIPS = {
    "prez2023": "https://www.volby.cz/opendata/prez2023/PREZ2023_data_20230128_csv_kolo2.zip",
    "prez2018": "https://www.volby.cz/opendata/prez2018/PREZ2018data20180127_csv_kolo2.zip",
    "prez2013": "https://www.volby.cz/opendata/prez2013/PREZ2013data20130126_csv.zip",
}
REG_ZIPS = {
    "prez2023": "https://www.volby.cz/opendata/prez2023/PREZ2023reg20230128_csv.zip",
    "prez2018": "https://www.volby.cz/opendata/prez2018/PREZ2018reg20180127_csv.zip",
    "prez2013": "https://www.volby.cz/opendata/prez2013/PREZ2013reg20130126_csv.zip",
}
CODELIST_ZIPS = {
    "prez2023": "https://www.volby.cz/opendata/prez2023/PREZ2023ciselniky20230109_csv.zip",
    "prez2018": "https://www.volby.cz/opendata/prez2018/PREZ2018ciselniky20171215_csv.zip",
    "prez2013": "https://www.volby.cz/opendata/prez2013/PREZ2013ciselniky20130126_csv.zip",
}
RESULT_COLUMNS = [
    "round", "okres", "obec", "okrsek", "registered_voters", "envelopes_issued", "envelopes_returned", "valid_votes",
    "candidate_number", "candidate_first_name", "candidate_last_name", "votes",
]
RESULT_TYPES = ["BIGINT"] * 9 + ["VARCHAR", "VARCHAR", "BIGINT"]
PROTOCOL_COLUMNS = [
    "TYP_FORM", "OPRAVA", "CHYBA", "OKRES", "OBEC", "OKRSEK", "KC_1", "KOLO", "VOL_SEZNAM", "VYD_OBALKY", "ODEVZ_OBAL",
    "PL_HL_CELK", "KC_2", *[f"HLASY_{n:02d}" for n in range(1, 21)], "KC_3", "KC_4", "POSL_KAND", "KC_SUM",
]
CANDIDATE_COLUMNS = [
    "CKAND", "JMENO", "PRIJMENI", "TITULPRED", "TITULZA", "VEK", "POVOLANI", "BYDLISTEN", "BYDLISTEK", "PSTRANA",
    "NSTRANA", "POHLAVI", "PLATNOST", "HLASY_K1", "ZVOLEN_K1", "HLASY_K2", "ZVOLEN_K2",
]
ABROAD_COLUMNS_2023 = [
    "OBEC", "OKRSEK", "KC1", "NAZEVOKRSK", "TYPURADU", "KODZEME", "ZKRZEME", "NAZEVZEME", "SVETADIL", "CASPOSUN",
    "NAZEVOKRSA", "NAZEVZEMEA", "SUBKONTINENT",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# A miniature pet1.csv / perk.csv pair in the prez2023 layout (comma, UTF-8): two stations,
# both rounds, nine ballot numbers of which only 1, 4 and 7 have votes (the withdrawn
# candidate 3 has 0 everywhere, as Josef Středula did), and the two run-off candidates 4 and 7.
MINI_PET1 = (
    "TYP_FORM,OPRAVA,CHYBA,OKRES,OBEC,OKRSEK,KC_1,KOLO,VOL_SEZNAM,VYD_OBALKY,ODEVZ_OBAL,PL_HL_CELK,KC_2,"
    + ",".join(f"HLASY_{n:02d}" for n in range(1, 21))
    + ",KC_3,KC_4,POSL_KAND,KC_SUM\r\n"
    "1,0,0,1100,500054,1001,6,1,762,598,595,595,0,64,0,0,336,0,0,55,0,140,0,0,0,0,0,0,0,0,0,0,0,0,0,9,0\r\n"
    "1,0,0,1100,500054,1001,0,2,794,652,649,649,0,0,0,0,568,0,0,81,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,9,0\r\n"
    "1,0,0,9999,999997,1,5,1,30,20,20,20,0,2,0,0,10,0,0,3,0,5,0,0,0,0,0,0,0,0,0,0,0,0,0,9,0\r\n"
    "1,0,0,9999,999997,1,0,2,31,22,22,22,0,0,0,0,18,0,0,4,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,9,0\r\n"
)
MINI_PERK = (
    "CKAND,JMENO,PRIJMENI,TITULPRED,TITULZA,VEK,POVOLANI,BYDLISTEN,BYDLISTEK,PSTRANA,NSTRANA,POHLAVI,PLATNOST,"
    "HLASY_K1,ZVOLEN_K1,HLASY_K2,ZVOLEN_K2\r\n"
    '1,"Pavel","Fischer","","",57,"senátor","Praha",1,99,998,0,"A",66,0,0,0\r\n'
    '3,"Josef","Středula","","",55,"předseda ČMKOS","Praha",1,99,998,0,"N",0,0,0,0\r\n'
    '4,"Petr","Pavel","Ing.","M.A.",61,"generál ve výslužbě","Černouček",542423,99,999,0,"A",346,2,586,1\r\n'
    '7,"Andrej","Babiš","Ing.","",68,"poslanec","Průhonice",539571,768,997,0,"A",58,2,85,0\r\n'
    '9,"Marek","Hilšer","MUDr. Bc.","Ph.D.",46,"senátor","Praha",1,1194,998,0,"A",145,0,0,0\r\n'
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows(release: str) -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _select_list(sql: str) -> str:
    """Return the SELECT list (the line before the FROM clause)."""
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / GROUP BY / ORDER BY / LIMIT)."""
    match = re.search(r"\n(WHERE|GROUP BY|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_volby_prez_is_a_cc_by_source_with_zipfs_and_election_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "CZ"}]
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    assert "ČSÚ" in source["attribution"] and "CC BY 4.0" in source["attribution"]
    assert "unpivots" in source["attribution"]
    assert "Act No. 275/2012" in source["authority"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}, "encodings"]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'prez2023' AS release;"
    assert release["latest"]["url"] == "https://www.volby.cz/opendata/prez2023/prez2023_opendata.htm"
    assert release["latest"]["source_release"] == "2023-01-28"
    assert release["pinned"] == {"duckdb_setting": "csu_volby_prez_election", "example": "prez2018"}


def test_volby_prez_discovery_sql_is_safe_and_maps_each_election_to_its_zips() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens;
    # the 2018 / 2013 delimiter therefore goes through chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for release in DATA_ZIPS:
        rows = _discovery_rows(release)
        assert set(rows) == set(TABLE_IDS)
        folder = "csv_od/" if release == "prez2023" else ""
        delim = "," if release == "prez2023" else ";"

        name, reader, path, layer, options = rows["precinct_results"]
        assert reader == "sql" and layer is None and options is None
        assert ";" not in path
        assert len(duckdb.extract_statements(path)) == 1
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert check_source_sql(SOURCE_ID, path) is True
        assert "UNPIVOT" in path
        assert f"read_csv('zip://{DATA_ZIPS[release]}/{folder}pet1.csv'" in path
        assert f"read_csv('zip://{REG_ZIPS[release]}/{folder}perk.csv'" in path
        assert "WHERE v.KOLO = 1 OR c.ZVOLEN_K1 IN (2, 3)" in path
        if release == "prez2023":
            assert "delim = ','" in path and "encoding" not in path
        else:
            assert "delim = chr(59)" in path and "encoding = 'windows-1250'" in path

        name, reader, path, layer, options = rows["precinct_protocols"]
        assert reader == "read_csv" and layer is None
        assert path == f"zip://{DATA_ZIPS[release]}/{folder}pet1.csv"
        protocol_options = json.loads(options)
        assert protocol_options == {"header": True, "delim": delim, "quote": '"', "escape": '"'}

        name, reader, path, layer, options = rows["candidates"]
        assert reader == "read_csv" and layer is None
        assert path == f"zip://{REG_ZIPS[release]}/{folder}perk.csv"
        candidate_options = json.loads(options)
        assert candidate_options["header"] is True and candidate_options["delim"] == delim

        name, reader, path, layer, options = rows["abroad_stations"]
        assert reader == "read_csv" and layer is None
        assert path == f"zip://{CODELIST_ZIPS[release]}/{folder}perzvo.csv"
        abroad_options = json.loads(options)
        assert abroad_options["header"] is True and abroad_options["delim"] == delim

        for text_options in (candidate_options, abroad_options):
            if release == "prez2023":
                assert "encoding" not in text_options
            else:
                assert text_options["encoding"] == "windows-1250"

    # An unknown election id yields NULL paths so the facade reports "no table" instead of a 404.
    unknown = _discovery_rows("prez2008")
    assert all(row[2] is None for row in unknown.values())


def test_volby_prez_results_reader_unpivots_candidates_and_keeps_run_off_rows(tmp_path: Path) -> None:
    pet1 = tmp_path / "pet1.csv"
    perk = tmp_path / "perk.csv"
    pet1.write_text(MINI_PET1, encoding="utf-8")
    perk.write_text(MINI_PERK, encoding="utf-8")
    path = _discovery_rows("prez2023")["precinct_results"][2]
    # Read local copies through the same reader SQL; zipfs and httpfs are not needed offline.
    sql = path.replace(f"zip://{DATA_ZIPS['prez2023']}/csv_od/pet1.csv", str(pet1))
    sql = sql.replace(f"zip://{REG_ZIPS['prez2023']}/csv_od/perk.csv", str(perk))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(RESULT_COLUMNS, RESULT_TYPES))

    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY round, obec, okrsek, candidate_number").fetchall()
    # Round 1: every registered ballot number (5 in the miniature) at both stations, incl. the
    # withdrawn candidate 3 with 0 votes; round 2: only the two run-off candidates 4 and 7.
    assert [(r[0], r[2], r[3], r[8], r[10], r[11]) for r in rows] == [
        (1, 500054, 1001, 1, "Fischer", 64),
        (1, 500054, 1001, 3, "Středula", 0),
        (1, 500054, 1001, 4, "Pavel", 336),
        (1, 500054, 1001, 7, "Babiš", 55),
        (1, 500054, 1001, 9, "Hilšer", 140),
        (1, 999997, 1, 1, "Fischer", 2),
        (1, 999997, 1, 3, "Středula", 0),
        (1, 999997, 1, 4, "Pavel", 10),
        (1, 999997, 1, 7, "Babiš", 3),
        (1, 999997, 1, 9, "Hilšer", 5),
        (2, 500054, 1001, 4, "Pavel", 568),
        (2, 500054, 1001, 7, "Babiš", 81),
        (2, 999997, 1, 4, "Pavel", 18),
        (2, 999997, 1, 7, "Babiš", 4),
    ]
    # Station turnout is repeated on every candidate row and sum(votes) equals the station's valid votes.
    assert rows[0][1:8] == (1100, 500054, 1001, 762, 598, 595, 595)
    assert rows[10][4:8] == (794, 652, 649, 649)
    assert con.execute(
        f"SELECT count(*) FROM (SELECT round, obec, okrsek, sum(votes) AS s, any_value(valid_votes) AS v FROM ({sql}) GROUP BY ALL) WHERE s <> v"
    ).fetchone() == (0,)
    # Unused ballot numbers (HLASY_02, HLASY_05, ..., HLASY_20) never produce rows.
    assert con.execute(f"SELECT count(*) FROM ({sql}) WHERE candidate_number NOT IN (1, 3, 4, 7, 9)").fetchone() == (0,)


def test_volby_prez_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.csu_volby_prez.prez2023.{table_id}"
        assert validation["release"] == "prez2023"
        assert validation["source_release"] == "2023-01-28"
        assert validation["compare"] == "exact"
        assert validation["limit"] in (2, 4, 5)
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.csu_volby_prez.prez2023.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        if table_id == "precinct_results":
            # The control query unpivots two ballot numbers itself; the facade filters candidate_number.
            assert "UNPIVOT" in direct_sql and "HLASY_04, HLASY_07" in direct_sql
            assert f"zip://{DATA_ZIPS['prez2023']}/csv_od/pet1.csv" in direct_sql
            assert f"zip://{REG_ZIPS['prez2023']}/csv_od/perk.csv" in direct_sql
            assert "WHERE candidate_number IN (4, 7)" in odd_sql
            assert "ORDER BY round, votes DESC\nLIMIT 4;" in direct_sql and "ORDER BY round, votes DESC\nLIMIT 4;" in odd_sql
            continue
        zip_url = {
            "precinct_protocols": DATA_ZIPS["prez2023"],
            "candidates": REG_ZIPS["prez2023"],
            "abroad_stations": CODELIST_ZIPS["prez2023"],
        }[table_id]
        assert f"zip://{zip_url}/csv_od/" in direct_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)


def test_volby_prez_hints_and_warnings_cover_rounds_keys_releases_and_abroad_stations() -> None:
    tables = _tables()

    results = tables["precinct_results"]
    assert list(results["columns_hint"]) == RESULT_COLUMNS
    results_warnings = "\n".join(results["warnings"])
    assert "Always filter on one round" in results_warnings
    assert "repeated on every candidate row" in results_warnings
    assert "Always key on obec + okrsek" in results_warnings
    assert "7 is Andrej Babiš in prez2023 and Miloš Zeman in prez2018" in results_warnings
    assert "999997" in results_warnings and "abroad_stations" in results_warnings
    assert "Středula" in results_warnings
    assert "zipfs" in results_warnings
    assert "SET VARIABLE csu_volby_prez_election = 'prez2018'" in results_warnings
    assert any("never add both" in item for item in results["ask_for"])
    assert any("prez2013" in item for item in results["ask_for"])

    protocols = tables["precinct_protocols"]
    assert list(protocols["columns_hint"]) == PROTOCOL_COLUMNS
    protocol_warnings = "\n".join(protocols["warnings"])
    assert "KOLO = 1 or KOLO = 2" in protocol_warnings
    assert "VYD_OBALKY / VOL_SEZNAM" in protocol_warnings
    assert "HLASY_10..HLASY_20 are always 0" in protocol_warnings
    assert "semicolon-delimited at the ZIP root" in protocol_warnings

    candidates = tables["candidates"]
    assert list(candidates["columns_hint"]) == CANDIDATE_COLUMNS
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "real people" in candidate_warnings
    assert "ZVOLEN_K1 = 2 marks the two run-off candidates" in candidate_warnings
    assert "ZVOLEN_K2 = 1 the elected president" in candidate_warnings
    assert "Windows-1250" in candidate_warnings

    abroad = tables["abroad_stations"]
    assert list(abroad["columns_hint"]) == ABROAD_COLUMNS_2023
    abroad_warnings = "\n".join(abroad["warnings"])
    assert "obec = 999997 AND okrsek = OKRSEK" in abroad_warnings
    assert "ADRESA" in abroad_warnings and "SUBKONTINENT" in abroad_warnings
    assert "102 stations in prez2013, 110 in prez2018 and prez2023" in abroad_warnings
