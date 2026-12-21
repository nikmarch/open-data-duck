from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "interno_it.politiche2022"
NAMESPACE = "odd.interno_it.politiche2022"
BASE_URL = "https://dait.interno.gov.it/documenti/opendata/catalogoagid/"
CAMERA_URL = BASE_URL + "camera-2022-Italia-livcomune.csv"
SENATO_URL = BASE_URL + "senato-2022-italia-livcomune.csv"
COLUMNS = [
    "DATAELEZIONE", "CODTIPOELEZIONE", "CIRC-REG", "COLLPLURI", "COLLUNINOM", "COMUNE",
    "ELETTORITOT", "ELETTORIM", "VOTANTITOT", "VOTANTIM", "SKBIANCHE", "VOTILISTA", "DESCRLISTA",
    "COGNOME", "NOME", "LUOGONASCITA", "DATANASCITA", "SESSO", "VOTICANDIDATO",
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
        f"delim = '{options['delim']}', timestampformat = '{options['timestampformat']}', "
        f"dateformat = '{options['dateformat']}', columns = {{{columns}}})"
    )


def _write_fixture(path: Path, chamber: str) -> None:
    # Same shape as the Ministry files: quoted header, CRLF, unquoted timestamp
    # and counts, quoted text and quoted numeric list/candidate votes.
    header = ";".join(f'"{name}"' for name in COLUMNS)
    rows = [
        f'25/9/2022 00:00:00;"{chamber}";"EMILIA-ROMAGNA";"EMILIA-ROMAGNA - P02";"EMILIA-ROMAGNA - U06 (BOLOGNA)";"BOLOGNA";'
        '290000;140000;200000;95000;3000;"66009";"PARTITO DEMOCRATICO";"MEROLA";"VIRGINIO ";"SANTA SOFIA";"14/02/1955";"M";"93462"',
        f'25/9/2022 00:00:00;"{chamber}";"EMILIA-ROMAGNA";"EMILIA-ROMAGNA - P02";"EMILIA-ROMAGNA - U06 (BOLOGNA)";"BOLOGNA";'
        '290000;140000;200000;95000;3000;"37647";"FRATELLI D\'ITALIA CON GIORGIA MELONI";"ANSALONE";"GIANLUCA";"BOLOGNA";"03/11/1976";"M";"54467"',
    ]
    path.write_text("\r\n".join([header, *rows]) + "\r\n", encoding="ascii")


def test_interno_it_politiche2022_is_a_cc_by_ministry_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Ministero dell'Interno - DAIT" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["camera_results", "senato_results"]
    assert source["release"]["latest"]["source_release"] == "2025-04-02"


def test_interno_it_politiche2022_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == {"camera_results", "senato_results"}
    assert rows["camera_results"][2] == CAMERA_URL
    assert rows["senato_results"][2] == SENATO_URL
    for _name, reader, _path, layer, reader_options in rows.values():
        assert reader == "read_csv"
        assert layer is None
        options = json.loads(reader_options)
        assert options["delim"] == ";"
        assert options["header"] is True
        assert list(options["columns"]) == COLUMNS


def test_interno_it_politiche2022_reader_options_on_fixture(tmp_path: Path) -> None:
    rows = _discovery_rows()
    con = duckdb.connect()
    for table_id, chamber in (("camera_results", "C"), ("senato_results", "S")):
        fixture = tmp_path / f"{table_id}.csv"
        _write_fixture(fixture, chamber)
        sql = _read_csv_sql(str(fixture), json.loads(rows[table_id][4]))

        described = con.execute(f"DESCRIBE {sql}").fetchall()
        assert [c[0] for c in described] == COLUMNS
        types = {c[0]: c[1] for c in described}
        assert types["DATAELEZIONE"] == "TIMESTAMP"
        assert types["DATANASCITA"] == "DATE"
        assert types["VOTILISTA"] == "BIGINT"
        assert types["VOTICANDIDATO"] == "BIGINT"

        assert con.execute(
            f"SELECT CODTIPOELEZIONE, DESCRLISTA, VOTILISTA, NOME, DATANASCITA, VOTICANDIDATO, "
            f"DATAELEZIONE FROM ({sql}) ORDER BY VOTILISTA DESC LIMIT 1"
        ).fetchone() == (
            chamber, "PARTITO DEMOCRATICO", 66009, "VIRGINIO ", date(1955, 2, 14), 93462, datetime(2022, 9, 25),
        )
        assert con.execute(
            f"SELECT VOTILISTA FROM ({sql}) WHERE DESCRLISTA = 'FRATELLI D''ITALIA CON GIORGIA MELONI'"
        ).fetchone() == (37647,)


def test_interno_it_politiche2022_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, url in (("camera_results", CAMERA_URL), ("senato_results", SENATO_URL)):
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"]) == COLUMNS
        warnings = "\n".join(table["warnings"])
        assert "SELECT DISTINCT" in warnings
        assert "ISTAT" in warnings
        assert "Valle d'Aosta" in warnings

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "politiche2022"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert url in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert direct_sql.splitlines()[1] == odd_sql.splitlines()[2]
        assert direct_sql.split("\nWHERE ")[-1] == odd_sql.split("\nWHERE ")[-1]
