from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bmi_at.nrw2024"
NAMESPACE = "odd.bmi_at.nrw2024"
BASE_URL = "https://www.data.gv.at/katalog/dataset/e40e3b00-1a98-4338-acb7-42547e6fee55/resource/"
WAHL_URL = BASE_URL + "ce85ad5c-e471-42c0-83e5-580dbb627717/download/wahl_20241003_214746.csv"
PARTEIEN_URL = BASE_URL + "75e5129f-1fe6-4020-8454-22370c279a6a/download/parteien_reihung_nrw2024.csv"
PARTIES = ["ÖVP", "SPÖ", "FPÖ", "GRÜNE", "NEOS", "BIER", "MFG", "BGE", "LMP", "GAZA", "KPÖ", "KEINE"]
RESULTS_COLUMNS = ["gkz", "gebietsname", "ebene", "wahlberechtigte", "abgegebene", "ungueltige", "gueltige", *PARTIES]
PARTY_RESULTS_COLUMNS = ["gkz", "gebietsname", "ebene", "gueltige", "partei", "stimmen", "anteil_prozent"]
PARTIES_COLUMNS = [
    "partei", "partei_name", "listenplatz_bund", "listenplatz_burgenland", "listenplatz_kaernten",
    "listenplatz_niederoesterreich", "listenplatz_oberoesterreich", "listenplatz_salzburg",
    "listenplatz_steiermark", "listenplatz_tirol", "listenplatz_vorarlberg", "listenplatz_wien",
]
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


def _local(sql: str, tmp_path: Path) -> str:
    return sql.replace(WAHL_URL, str(tmp_path / "wahl.csv")).replace(PARTEIEN_URL, str(tmp_path / "parteien.csv"))


def _write_fixtures(tmp_path: Path) -> None:
    # Same shape as the BMI files: latin-1, ';', empty first header, trailing ';'.
    header = ";Gebietsname;Wahlberechtigte;Abgegebene;Ungültige;Gültige;" + ";".join(PARTIES) + ";\n"
    rows = [
        "G00000;Österreich;100;90;2;88;" + ";".join(["8"] * 11) + ";0;\n",
        "G10000;Burgenland;50;45;1;44;" + ";".join(["4"] * 11) + ";0;\n",
        "G10099;Wahlkarten - Burgenland;0;5;1;4;" + "0;0;0;0;0;0;;4;0;0;0;0;\n",
        "G1A000;Burgenland Nord;50;45;1;44;" + ";".join(["4"] * 11) + ";0;\n",
        "G1A099;Wahlkarten - Burgenland Nord;0;5;1;4;" + "0;0;0;0;0;0;;4;0;0;0;0;\n",
        "G10100;Eisenstadt Stadt;10;9;0;9;" + "1;1;1;1;1;1;;1;1;1;0;0;\n",
        "G10101;Eisenstadt;10;9;0;9;" + "1;1;1;1;1;1;;1;1;1;0;0;\n",
        "G90000;Wien;0;0;0;0;" + ";".join(["0"] * 12) + ";\n",
    ]
    (tmp_path / "wahl.csv").write_bytes((header + "".join(rows)).encode("latin-1"))
    parteien = "XREF;P-Kurz;0-Österreich;1-Burgenland;2-Kärnten;3-Niederösterreich;4-Oberösterreich;5-Salzburg;6-Steiermark;7-Tirol;8-Vorarlberg;9-Wien;P-Lang\r\n"
    parteien += "X0;BGE;8;10;0;0;0;0;0;0;0;0;Die Gelben\r\nX0;KEINE;12;11;9;11;11;10;11;11;11;11;Keine von denen \r\n"
    (tmp_path / "parteien.csv").write_bytes(parteien.encode("latin-1"))


def test_bmi_at_nrw2024_is_a_cc_by_source_on_data_gv_at() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Bundesministerium für Inneres (BMI)" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["results", "party_results", "parties"]
    assert source["release"]["latest"]["source_release"] == "2024-10-03"


def test_bmi_at_nrw2024_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == {"results", "party_results", "parties"}
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert "delim = chr(59)" in path
        assert "encoding = 'latin-1'" in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert len(duckdb.connect().extract_statements(path)) == 1

    assert re.findall(r"read_csv\('([^']+)'", rows["results"][2]) == [WAHL_URL]
    assert re.findall(r"read_csv\('([^']+)'", rows["party_results"][2]) == [WAHL_URL]
    assert re.findall(r"read_csv\('([^']+)'", rows["parties"][2]) == [PARTEIEN_URL]


def test_bmi_at_nrw2024_facades_on_fixtures(tmp_path: Path) -> None:
    _write_fixtures(tmp_path)
    rows = _discovery_rows()
    con = duckdb.connect()

    results = _local(rows["results"][2], tmp_path)
    assert [c[0] for c in con.execute(f"DESCRIBE {results}").fetchall()] == RESULTS_COLUMNS
    levels = dict(con.execute(f"SELECT gkz, ebene FROM ({results})").fetchall())
    assert levels == {
        "G00000": "bund",
        "G10000": "land",
        "G10099": "wahlkarten",
        "G1A000": "regionalwahlkreis",
        "G1A099": "wahlkarten",
        "G10100": "bezirk",
        "G10101": "gemeinde",
        "G90000": "land",
    }
    assert con.execute(f"SELECT \"BGE\", \"MFG\" FROM ({results}) WHERE gkz = 'G10099'").fetchone() == (4, None)

    party_results = _local(rows["party_results"][2], tmp_path)
    assert [c[0] for c in con.execute(f"DESCRIBE {party_results}").fetchall()] == PARTY_RESULTS_COLUMNS
    # NULL cells (party not on the ballot) are dropped; gueltige = 0 gives a NULL share.
    assert con.execute(f"SELECT count(*) FROM ({party_results}) WHERE gkz = 'G10099'").fetchone() == (11,)
    assert con.execute(
        f"SELECT stimmen, anteil_prozent FROM ({party_results}) WHERE gkz = 'G10099' AND partei = 'BGE'"
    ).fetchone() == (4, 100.0)
    assert con.execute(f"SELECT count(*), max(anteil_prozent) FROM ({party_results}) WHERE gkz = 'G90000'").fetchone() == (12, None)

    parties = _local(rows["parties"][2], tmp_path)
    assert [c[0] for c in con.execute(f"DESCRIBE {parties}").fetchall()] == PARTIES_COLUMNS
    assert con.execute(f"SELECT partei, partei_name, listenplatz_burgenland FROM ({parties}) ORDER BY 1").fetchall() == [
        ("BGE", "Die Gelben", 10),
        ("KEINE", "Keine von denen", 11),
    ]


def test_bmi_at_nrw2024_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    assert list(tables["results"]["columns_hint"]) == RESULTS_COLUMNS
    assert list(tables["party_results"]["columns_hint"]) == PARTY_RESULTS_COLUMNS
    assert list(tables["parties"]["columns_hint"]) == PARTIES_COLUMNS
    results_warnings = "\n".join(tables["results"]["warnings"])
    assert "up to five times" in results_warnings
    assert "postal votes" in results_warnings
    assert "not zero votes" in results_warnings

    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "nrw2024"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "encoding = 'latin-1'" in direct_sql
        assert direct_sql.split("\nWHERE ")[-1].split("\nORDER BY ")[-1] == odd_sql.split("\nORDER BY ")[-1]
        assert direct_sql.splitlines()[1] == odd_sql.splitlines()[2] or table_id == "party_results"

    assert WAHL_URL in tables["results"]["validations"][0]["direct_sql"]
    assert WAHL_URL in tables["party_results"]["validations"][0]["direct_sql"]
    assert PARTEIEN_URL in tables["parties"]["validations"][0]["direct_sql"]
