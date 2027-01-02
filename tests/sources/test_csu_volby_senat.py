from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "csu.volby_senat"
NAMESPACE = "odd.csu_volby_senat.latest"
TABLE_IDS = ["candidates", "precinct_results"]
REG_ALL = "zip://https://www.volby.cz/opendata/senat_vse/SENATreg20250118_csv.zip/csv_od/serk.csv"
REG_2026 = "zip://https://www.volby.cz/opendata/se2026/SE2026reg20261017_csv.zip/csv_od/serk.csv"
DATA_ALL = "zip://https://www.volby.cz/opendata/senat_vse/SENATdata20250118_csv.zip/csv_od/set5.csv"
DATA_2026 = "zip://https://www.volby.cz/opendata/se2026/SE2026data20261017_csv.zip/csv_od/set5.csv"
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

# Header rows of the four CSV members as published (2027-01-02). The 2026 files
# have no DATUMVOLEB and the 2026 data file carries extra processing columns.
REG_ALL_HEADER = (
    "DATUMVOLEB,OBVOD,CKAND,VSTRANA,JMENO,PRIJMENI,TITULPRED,TITULZA,VEK,POVOLANI,BYDLISTEN,BYDLISTEK,PSTRANA,NSTRANA,"
    "PLATNOST,HLASY_K1,PROC_K1,URIZ_PR_K1,ZVOLEN_K1,LOS_K1,HLASY_K2,PROC_K2,URIZ_PR_K2,ZVOLEN_K2,LOS_K2,NAZEV_VS"
)
REG_2026_HEADER = (
    "OBVOD,CKAND,VSTRANA,JMENO,PRIJMENI,TITULPRED,TITULZA,VEK,POVOLANI,BYDLISTEN,PSTRANA,NSTRANA,PLATNOST,"
    "HLASY_K1,PROC_K1,URIZ_PR_K1,ZVOLEN_K1,HLASY_K2,PROC_K2,URIZ_PR_K2,ZVOLEN_K2,NAZEV_VS"
)
VOTES = ",".join(f"HLASY_{n:02d}" for n in range(1, 23))
DATA_ALL_HEADER = f"DATUMVOLEB,OBEC,OKRSEK,OBVOD,KOLO,VOL_SEZNAM,VYD_OBALKY,ODEVZ_OBAL,PL_HL_CELK,{VOTES}"
DATA_2026_HEADER = (
    f"TYP_FORM,OPRAVA,CHYBA,OBEC,OKRSEK,KC_1,OBVOD,KOLO,VOL_SEZNAM,VYD_OBALKY,VOL_PRUKAZ,ODEVZ_OBAL,PL_HL_CELK,KC_2,{VOTES},"
    "KC_3,KC_4,POSL_KAND,KC_SUM"
)
ZEROS_20 = ",".join(["0"] * 20)
REG_ALL_ROWS = [
    '19961116,1,1,7,"Igor","Savič","Ing.","",59,"primátor","Karlovy Vary",554961,7,7,"A",4435,17.01,17.006,2,0,9301,38.69,38.686,0,0,""',
    '20240920,26,1,768,"Miroslav","Bárta","prof. Mgr.","Dr.",55,"egyptolog","Praha",554782,99,768,"A",5255,26.91,26.91,2,0,6352,54.52,54.52,1,0,"Koalice Starostové a TOP 09"',
    '20240920,26,2,2025,"Marek","Hilšer","MUDr.","Ph.D.",48,"senátor","Praha",554782,99,2025,"A",5617,28.77,28.77,2,0,5298,45.47,45.47,0,0,"Marek Hilšer s podporou Pirátů"',
]
REG_2026_ROWS = [
    '3,1,166,"Miroslav","Plevný","prof. Dr. Ing.","",60,"senátor","Cheb",99,166,"A",13659,40.08,40.087,2,13846,71.35,71.356,1,"STAROSTOVÉ A NEZÁVISLÍ"',
]
DATA_ALL_ROWS = [f"19961116,500054,1,27,1,1266,578,578,577,14,2,{ZEROS_20}", f"19961116,500054,1,27,2,1266,488,488,480,235,245,{ZEROS_20}"]
DATA_2026_ROWS = [f"1,0,0,503916,1,1,3,1,493,206,0,206,201,1110,59,5,{ZEROS_20},634,1744,6,507413"]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _write(tmp_path: Path, name: str, header: str, rows: list[str]) -> str:
    path = tmp_path / name
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return str(path)


def _local_path(tmp_path: Path, table_id: str) -> str:
    """The facade SQL with the four ZIP members replaced by small local files of the same shape."""
    files = {
        REG_ALL: _write(tmp_path, "serk_all.csv", REG_ALL_HEADER, REG_ALL_ROWS),
        REG_2026: _write(tmp_path, "serk_2026.csv", REG_2026_HEADER, REG_2026_ROWS),
        DATA_ALL: _write(tmp_path, "set5_all.csv", DATA_ALL_HEADER, DATA_ALL_ROWS),
        DATA_2026: _write(tmp_path, "set5_2026.csv", DATA_2026_HEADER, DATA_2026_ROWS),
    }
    path = _discovery_rows()[table_id][2]
    for url, local in files.items():
        path = path.replace(f"'{url}'", f"'{local}'")
    assert "zip://" not in path
    return path


def test_volby_senat_is_a_cc_by_zipfs_source_with_two_tables() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert [area["code"] for area in source["geography"]] == ["CZ"]
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    for part in ("ČSÚ", "CC BY 4.0", "Changes:"):
        assert part in source["attribution"]
    assert "Act No. 247/1995" in source["authority"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS
    assert source["release"]["latest"]["url"] == "https://www.volby.cz/opendata/senat_vse/senat_vse_opendata.htm"


def test_volby_senat_discovery_sql_is_safe_and_unions_both_zip_families() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert [row[:2] for row in rows.values()] == [("candidates", "sql"), ("precinct_results", "sql")]
    for table_id, urls in (("candidates", (REG_ALL, REG_2026)), ("precinct_results", (DATA_ALL, DATA_2026))):
        path = rows[table_id][2]
        assert ";" not in path
        assert not set(re.findall(r"[a-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path.count(" UNION ALL ") == 1
        for url in urls:
            assert path.count(f"read_csv('{url}', header = true)") == 1
        # The 1996-2025 file carries the election date; the 2026 file gets it from ODD.
        assert "strptime(CAST(DATUMVOLEB AS VARCHAR), '%Y%m%d')" in path
        assert "DATE '2026-10-09' AS election_date" in path
    assert "HLASY_01 AS votes_01" in rows["precinct_results"][2]
    assert "HLASY_22 AS votes_22" in rows["precinct_results"][2]
    assert "HLASY_23" not in rows["precinct_results"][2]


def test_volby_senat_candidates_facade_renames_dates_and_flags_winners(tmp_path: Path) -> None:
    result = duckdb.connect().execute(_local_path(tmp_path, "candidates"))
    assert [column[0] for column in result.description] == list(_tables()["candidates"]["columns_hint"])
    rows = sorted(result.fetchall())
    assert [(row[0].isoformat(), row[1], row[2], row[4], row[15], row[18], row[21]) for row in rows] == [
        ("1996-11-16", 1, 1, "Savič", 4435, 9301, False),
        ("2024-09-20", 26, 1, "Bárta", 5255, 6352, True),
        ("2024-09-20", 26, 2, "Hilšer", 5617, 5298, False),
        ("2026-10-09", 3, 1, "Plevný", 13659, 13846, True),
    ]
    by_name = {row[4]: row for row in rows}
    # Empty strings become NULL for titles and the 1996 party name.
    assert by_name["Savič"][6] is None and by_name["Savič"][11] is None and by_name["Savič"][10] == 7
    assert by_name["Bárta"][5] == "prof. Mgr." and by_name["Bárta"][6] == "Dr."
    assert by_name["Plevný"][11] == "STAROSTOVÉ A NEZÁVISLÍ" and by_name["Plevný"][14] == "A"
    # result_round_1 = 2 is "went to the second round", not a win.
    assert by_name["Hilšer"][17] == 2 and by_name["Hilšer"][20] == 0 and by_name["Hilšer"][21] is False


def test_volby_senat_precinct_facade_keeps_one_row_per_station_and_round(tmp_path: Path) -> None:
    result = duckdb.connect().execute(_local_path(tmp_path, "precinct_results"))
    assert [column[0] for column in result.description] == list(_tables()["precinct_results"]["columns_hint"])
    rows = sorted(result.fetchall())
    assert [(row[0].isoformat(), *row[1:9], row[9], row[10]) for row in rows] == [
        ("1996-11-16", 27, 1, 500054, 1, 1266, 578, 578, 577, 14, 2),
        ("1996-11-16", 27, 2, 500054, 1, 1266, 488, 488, 480, 235, 245),
        ("2026-10-09", 3, 1, 503916, 1, 493, 206, 206, 201, 59, 5),
    ]
    # The 2026 processing columns are dropped and the wide votes stay votes_01..votes_22.
    names = [column[0] for column in result.description]
    assert not {"TYP_FORM", "OPRAVA", "CHYBA", "KC_1", "KC_SUM", "POSL_KAND", "VOL_PRUKAZ"} & set(names)
    assert [name for name in names if name.startswith("votes_")] == [f"votes_{n:02d}" for n in range(1, 23)]


def test_volby_senat_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2026-10-17"
        assert validation["compare"] == "exact"
        assert validation["limit"] in (4, 6)
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "read_csv" not in odd_sql and "zip://" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert "LOAD open_data_duck" not in direct_sql
    assert REG_ALL in _tables()["candidates"]["validations"][0]["direct_sql"]
    assert DATA_2026 in _tables()["precinct_results"]["validations"][0]["direct_sql"]


def test_volby_senat_hints_and_warnings_cover_rounds_seats_and_the_2026_join() -> None:
    tables = _tables()

    candidates = tables["candidates"]
    for column in ("election_date", "seat", "candidate_number", "party", "status", "result_round_1", "elected"):
        assert column in candidates["columns_hint"]
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "result_round_1 = 2 means the candidate went to the second round" in candidate_warnings
    assert "exactly one winner" in candidate_warnings
    assert "27 of 81" in candidate_warnings
    assert "counts most voters twice" in candidate_warnings
    assert "party is NULL for all 1996 and 1998 candidates" in candidate_warnings
    assert "real people" in candidate_warnings
    assert "ODD adds 2026-10-09" in candidate_warnings
    assert "zipfs" in candidate_warnings

    precincts = tables["precinct_results"]
    for column in ("election_date", "seat", "round", "municipality_code", "precinct", "registered_voters", "valid_votes"):
        assert column in precincts["columns_hint"]
    precinct_warnings = "\n".join(precincts["warnings"])
    assert "Always filter round" in precinct_warnings
    assert "sum(envelopes_issued) / sum(registered_voters)" in precinct_warnings
    assert "Always key on municipality_code + precinct" in precinct_warnings
    assert "UNPIVOT" in precinct_warnings
    assert "ODD adds 2026-10-09" in precinct_warnings
    assert "csu.volby_ps" in precinct_warnings
