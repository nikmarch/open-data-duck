from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "interno_it.europee2024"
NAMESPACE = "odd.interno_it.europee2024"
BASE_URL = "https://dait.interno.gov.it/documenti/opendata/catalogoagid/"
TABLE_URLS = {
    "municipality_list_votes": BASE_URL + "europee-2024-italia-livcomune.csv",
    "away_from_home_votes": BASE_URL + "europee-2024-fuorisede.csv",
}
COLUMNS = [
    "DATA_ELEZIONE", "DESCCIRCEUROPEA", "DESCREGIONE", "DESCPROVINCIA", "DESCCOMUNE",
    "ELETTORI", "ELETTORI_M", "ELETTORI_F", "VOTANTI", "VOTANTI_M", "VOTANTI_F",
    "NUMSCHEDEBIANCHE", "NUMSCHEDECONTESTAT", "DESCLISTA", "NUMVOTI",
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


def _read_csv_sql(path: str, options: dict) -> str:
    columns = ", ".join(f"'{name}': '{kind}'" for name, kind in options["columns"].items())
    return (
        f"SELECT * FROM read_csv('{path}', header = {str(options['header']).lower()}, "
        f"delim = '{options['delim']}', encoding = '{options['encoding']}', "
        f"timestampformat = '{options['timestampformat']}', columns = {{{columns}}})"
    )


def _write_fixture(path: Path, region: str, province: str) -> None:
    # Same shape as the Ministry files: quoted header, CRLF, unquoted d/m/Y
    # timestamp and counts, quoted text, Latin-1 bytes for Ü and Ô.
    header = ";".join(f'"{name}"' for name in COLUMNS)
    rows = [
        f'9/6/2024 00:00:00;"II : ITALIA NORD-ORIENTALE";"{region}";"{province}";"BOLZANO/BOZEN";'
        '85000;41000;44000;47000;22000;25000;700;5;"SÜDTIROLER VOLKSPARTEI (SVP)";19000',
        f'9/6/2024 00:00:00;"II : ITALIA NORD-ORIENTALE";"{region}";"{province}";"BOLZANO/BOZEN";'
        '85000;41000;44000;47000;22000;25000;700;5;"FRATELLI D\'ITALIA";8000',
        f'9/6/2024 00:00:00;"II : ITALIA NORD-ORIENTALE";"{region}";"{province}";"BOLZANO/BOZEN";'
        '85000;41000;44000;47000;22000;25000;700;5;"RASSEMBLEMENT VALDÔTAIN";0',
    ]
    path.write_bytes(("\r\n".join([header, *rows]) + "\r\n").encode("latin-1"))


def test_interno_it_europee2024_is_a_cc_by_ministry_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "IT"}]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Ministero dell'Interno - DAIT" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_URLS)

    release = source["release"]["latest"]
    assert release["method"] == "static-url"
    assert release["url"] == "https://www.dati.gov.it/view-dataset/dataset?id=elezioni-europee-20242"
    assert release["source_release"] == "2025-04-02"


def test_interno_it_europee2024_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # The discovery query builds URLs from literals and reads no file itself, so the
    # source SQL policy accepts it (no raise) and reports that it needs no network.
    assert check_source_sql(SOURCE_ID, discover_sql.rstrip().rstrip(";")) is False

    rows = _discovery_rows()
    assert list(rows) == list(TABLE_URLS)
    for table_id, url in TABLE_URLS.items():
        assert rows[table_id][2] == url
    for _name, reader, _path, layer, reader_options in rows.values():
        assert reader == "read_csv"
        assert layer is None
        options = json.loads(reader_options)
        assert options["delim"] == ";"
        assert options["header"] is True
        assert options["encoding"] == "latin-1"
        assert options["timestampformat"] == "%d/%m/%Y %H:%M:%S"
        assert list(options["columns"]) == COLUMNS


def test_interno_it_europee2024_reader_options_decode_latin1_fixture(tmp_path: Path) -> None:
    rows = _discovery_rows()
    con = duckdb.connect()
    for table_id, (region, province) in (
        ("municipality_list_votes", ("TRENTINO-ALTO ADIGE", "BOLZANO")),
        ("away_from_home_votes", ("FUORI SEDE", "BOLZANO (TRENTINO-ALTO ADIGE)")),
    ):
        fixture = tmp_path / f"{table_id}.csv"
        _write_fixture(fixture, region, province)
        sql = _read_csv_sql(str(fixture), json.loads(rows[table_id][4]))

        described = con.execute(f"DESCRIBE {sql}").fetchall()
        assert [c[0] for c in described] == COLUMNS
        types = {c[0]: c[1] for c in described}
        assert types["DATA_ELEZIONE"] == "TIMESTAMP"
        assert types["ELETTORI"] == "BIGINT"
        assert types["NUMVOTI"] == "BIGINT"

        assert con.execute(
            f"SELECT DATA_ELEZIONE, DESCREGIONE, DESCPROVINCIA, DESCCOMUNE, DESCLISTA, NUMVOTI, ELETTORI "
            f"FROM ({sql}) ORDER BY NUMVOTI DESC LIMIT 1"
        ).fetchone() == (
            datetime(2024, 6, 9), region, province, "BOLZANO/BOZEN", "SÜDTIROLER VOLKSPARTEI (SVP)", 19000, 85000,
        )
        assert con.execute(
            f"SELECT DESCLISTA, NUMVOTI FROM ({sql}) WHERE NUMVOTI = 0"
        ).fetchall() == [("RASSEMBLEMENT VALDÔTAIN", 0)]
        assert con.execute(
            f"SELECT sum(NUMVOTI) FROM ({sql}) WHERE DESCLISTA = 'FRATELLI D''ITALIA'"
        ).fetchone() == (8000,)


def test_interno_it_europee2024_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, url in TABLE_URLS.items():
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"]) == COLUMNS
        warnings = "\n".join(table["warnings"])
        assert "SELECT DISTINCT" in warnings
        assert "do not add the two tables together" in warnings
        assert "encoding = 'latin-1'" in warnings

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "europee2024"
        assert validation["source_release"] == "2025-04-02"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert url in direct_sql
        assert "encoding = 'latin-1'" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "encoding" not in odd_sql
        assert direct_sql.splitlines()[1] == odd_sql.splitlines()[2]
        assert direct_sql.split("\nORDER BY ")[-1] == odd_sql.split("\nORDER BY ")[-1]

    municipality = tables["municipality_list_votes"]
    assert "ISTAT" in "\n".join(municipality["warnings"])
    assert "consulates" in "\n".join(municipality["warnings"])
    assert "GROUP BY DESCLISTA" in municipality["validations"][0]["odd_sql"]

    away = tables["away_from_home_votes"]
    assert "WHERE DESCCOMUNE = 'BOLOGNA'" in away["validations"][0]["odd_sql"]
    assert "home constituency" in "\n".join(away["warnings"])
