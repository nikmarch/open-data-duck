from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "inegi.denue"
TABLE_REF = "odd.inegi.latest.denue_establishments_utilities"
ZIP_URL = "https://www.inegi.org.mx/contenidos/masiva/denue/denue_00_22_csv.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/conjunto_de_datos/denue_inegi_22_.csv"
NON_TEXT_COLUMNS = {"ID": "BIGINT", "CODIGO_ACT": "BIGINT", "LATITUD": "DOUBLE", "LONGITUD": "DOUBLE"}
TEXT_CODE_COLUMNS = ["CVE_ENT", "CVE_MUN", "CVE_LOC", "CVE_AGEB", "CVE_MZA", "COD_POSTAL", "CVEGEO", "TELEFONO", "NUMERO_EXT", "NUMERO_INT"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_row() -> tuple:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert len(rows) == 1
    return rows[0]


def test_inegi_denue_is_an_inegi_free_use_rolling_zipfs_source() -> None:
    source = _source()
    table = source["tables"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://www.inegi.org.mx/inegi/terminos.html"
    assert "Fuente: INEGI" in source["attribution"]
    assert "DENUE" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-rolling-zip", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == "odd.inegi.latest"

    assert len(source["tables"]) == 1
    assert table["id"] == "denue_establishments_utilities"
    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] == 11202
    warnings = "\n".join(table["warnings"])
    for fragment in ["sector 22", "zero-padded text", "not a head count", "Latin-1", "11_2026", "zipfs"]:
        assert fragment in warnings


def test_inegi_denue_discover_sql_is_sandbox_safe_and_pins_latin1_text_codes(tmp_path: Path) -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.casefold()))
    assert not tokens & BLOCKED_TOKENS

    name, reader, path, layer, reader_options = _discovered_row()
    assert (name, reader, path, layer) == ("denue_establishments_utilities", "read_csv", MEMBER_PATH, None)
    options = json.loads(reader_options)
    assert set(options) == {"header", "encoding", "columns"}
    assert options["header"] is True
    assert options["encoding"] == "latin-1"
    columns = options["columns"]
    assert len(columns) == 43
    assert list(columns)[:2] == ["ID", "CLEE"]
    assert list(columns)[-1] == "FECHA_ALTA"
    assert {k: v for k, v in columns.items() if v != "VARCHAR"} == NON_TEXT_COLUMNS
    for column in TEXT_CODE_COLUMNS:
        assert columns[column] == "VARCHAR"

    # Offline parse proof: a Latin-1 CSV with the real DENUE header reads back with the pinned
    # types, keeps zero-padded geo codes as text and decodes accented names.
    row = {column: "" for column in columns}
    row.update({
        "ID": "27312", "CLEE": "01006221111000011000000000U0", "NOM_ESTAB": "CAC PABELLON",
        "CODIGO_ACT": "221111", "PER_OCU": "0 a 5 personas", "COD_POSTAL": "02000",
        "CVE_ENT": "01", "ENTIDAD": "Aguascalientes", "CVE_MUN": "006", "MUNICIPIO": "Pabellón de Arteaga",
        "TELEFONO": "4659580000", "LATITUD": "22.14776653", "LONGITUD": "-102.27907227", "FECHA_ALTA": "2010-07",
    })
    sample = tmp_path / "denue_inegi_22_.csv"
    sample.write_bytes((",".join(columns) + "\n" + ",".join(row.values()) + "\n").encode("latin-1"))
    column_sql = ", ".join(f"'{k}': '{v}'" for k, v in columns.items())
    query = (
        f"SELECT ID, CODIGO_ACT, CVE_ENT, CVE_MUN, COD_POSTAL, MUNICIPIO, TELEFONO, LATITUD, LONGITUD "
        f"FROM read_csv('{sample.as_posix()}', header = true, encoding = 'latin-1', columns = {{{column_sql}}})"
    )
    rows = duckdb.connect().execute(query).fetchall()
    assert rows == [
        (27312, 221111, "01", "006", "02000", "Pabellón de Arteaga", "4659580000", 22.14776653, -102.27907227)
    ]


def test_inegi_denue_validation_compares_aguascalientes_by_id() -> None:
    validation = _source()["tables"][0]["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["ID"]
    assert validation["limit"] == 5
    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert f"read_csv('{MEMBER_PATH}', encoding = 'latin-1')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE CVE_ENT = '01'" in sql
        assert "ORDER BY ID" in sql
