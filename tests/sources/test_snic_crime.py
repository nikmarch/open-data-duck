from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "snic.crime"
NAMESPACE = "odd.snic.x2025"
BASE_URL = "https://cloud-snic.minseg.gob.ar/Bases/SNIC/"
FILES = {
    "departments_annual": f"{BASE_URL}snic-departamentos-anual.csv",
    "provinces_annual": f"{BASE_URL}snic-provincias.csv",
}
COLUMNS = {
    "departments_annual": [
        "anio", "provincia_id", "provincia_nombre", "departamento_id", "departamento_nombre",
        "codigo_delito_snic_id", "codigo_delito_snic_nombre", "cantidad_hechos", "cantidad_victimas",
        "cantidad_victimas_masc", "cantidad_victimas_fem", "cantidad_victimas_sd", "tasa_hechos",
        "tasa_victimas", "tasa_victimas_fem", "tasa_victimas_masc",
    ],
    "provinces_annual": [
        "provincia_id", "provincia_nombre", "anio", "codigo_delito_snic_id", "codigo_delito_snic_nombre",
        "cantidad_hechos", "cantidad_victimas", "cantidad_victimas_masc", "cantidad_victimas_fem",
        "cantidad_victimas_sd", "tasa_hechos", "tasa_victimas", "tasa_victimas_masc", "tasa_victimas_fem",
    ],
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


def _expected_type(column: str) -> str:
    if column == "anio":
        return "INTEGER"
    if column.startswith("cantidad_"):
        return "BIGINT"
    if column.startswith("tasa_"):
        return "DOUBLE"
    return "VARCHAR"


def test_snic_is_a_cc_by_plain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministerio de Seguridad Nacional")
    assert "SNIC" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert source["attribution"].startswith("Fuente: Ministerio de Seguridad Nacional")
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_snic_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path.startswith(f"SELECT * FROM read_csv('{FILES[name]}', delim = chr(59), header = true")
        # Decimal-comma rates; empty cells must be NULL, not a cast error.
        assert "decimal_separator = ','" in path
        assert "nullstr = ['NA', '']" in path
        spec = ", ".join(f"'{c}': '{_expected_type(c)}'" for c in COLUMNS[name])
        assert path.endswith(f"columns = {{{spec}}})")
        # The nested SQL must parse as a single SELECT without touching the network.
        assert len(duckdb.extract_statements(path)) == 1
    assert "encoding = 'latin-1'" in rows["provinces_annual"][2]
    assert "encoding" not in rows["departments_annual"][2]


def test_snic_reader_parses_decimal_commas_empty_cells_and_codes(tmp_path: Path) -> None:
    rows = _discovery_rows()
    sample = tmp_path / "snic-provincias.csv"
    sample.write_bytes(
        (
            ";".join(COLUMNS["provinces_annual"]) + "\r\n"
            "02;Ciudad Autónoma de Buenos Aires;2000;1;Homicidios dolosos;149;158;121;37;0;"
            "4,9750013;5,2755051;8,8257008;2,2783601\r\n"
            "02;Ciudad Autónoma de Buenos Aires;2000;12;Delitos contra el estado civil;1;;;;;0,03338927;;;\r\n"
            "06;Buenos Aires;2024;21_4;Estafas y defraudaciones asistidas virtualmente;10;NA;NA;NA;NA;0,5;NA;NA;NA\r\n"
        ).encode("latin-1")
    )
    local_sql = rows["provinces_annual"][2].replace(FILES["provinces_annual"], str(sample))
    result = duckdb.connect().execute(
        f"SELECT provincia_id, anio, codigo_delito_snic_id, cantidad_hechos, cantidad_victimas, "
        f"tasa_hechos, tasa_victimas_fem FROM ({local_sql})"
    ).fetchall()

    assert result == [
        ("02", 2000, "1", 149, 158, 4.9750013, 2.2783601),
        ("02", 2000, "12", 1, None, 0.03338927, None),
        ("06", 2024, "21_4", 10, None, 0.5, None),
    ]


def test_snic_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "x2025"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        # The control query reads the same file with a literal ';' delimiter.
        facade = rows[table_id][2].replace("delim = chr(59)", "delim = ';'")
        assert f"FROM ({facade})\n" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            return select + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)


def test_snic_warnings_cover_crime_code_and_id_pitfalls() -> None:
    tables = _tables()
    for table_id in COLUMNS:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "VARCHAR" in warnings
        assert "overwritten in place" in warnings
        assert "Victim counts" in warnings
    departments = "\n".join(tables["departments_annual"]["warnings"])
    assert "PP999" in departments
    assert "sub-codes" in departments
    assert "desde 2014" in departments
    provinces = "\n".join(tables["provinces_annual"]["warnings"])
    assert "double count" in provinces
