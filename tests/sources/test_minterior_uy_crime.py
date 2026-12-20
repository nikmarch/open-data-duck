from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "minterior_uy.crime"
NAMESPACE = "odd.minterior_uy.latest"
BASE_URL = "https://catalogodatos.gub.uy/dataset/999f2edc-5ef5-4d41-bed7-824a5635ea8d/resource/"
FILES = {
    "homicides": f"{BASE_URL}5ed98add-f127-4377-b529-aa8ad35b77e3/download/homicidios_dolosos_consumados.csv",
    "reported_crimes": f"{BASE_URL}4d76b716-a06a-45dd-ba1c-01fc6d88ee99/download/otros-delitos-2.csv",
}
COLUMNS = {
    "homicides": [
        "ID_VICTIMA", "FECHA", "AÑO", "MES", "TRIMESTRE", "DIA_SEMANA", "HORA", "DEPARTAMENTO",
        "JURISDICCION", "LUGAR", "MOTIVO_APARENTE", "TIPO", "ARMAREC", "PROCESADOS", "MENORESCINICIOPROC",
        "ACLARADO", "SEXO", "EDADCALC", "NACIONALIDAD", "ANTECEDENTES", "ANTECEDENTESPORESTUPEFACIENTES",
        "REL_VICT_AGRES",
    ],
    "reported_crimes": [
        "ID_EVENTO", "DELITO", "VICT_RAP", "VICT_HUR", "TENTATIVA", "FECHA", "AÑO", "MES", "SEMESTRE",
        "TRIMESTRE", "DIA_SEMANA", "HORA", "DEPTO", "JURISDICCION", "BARRIO_MONTEVIDEO",
    ],
}
TYPES = {"FECHA": "DATE", "AÑO": "INTEGER", "HORA": "INTEGER", "EDADCALC": "INTEGER"}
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


def _local_sql(table_id: str, path: Path) -> str:
    return _discovery_rows()[table_id][2].replace(FILES[table_id], str(path))


def test_minterior_uy_is_an_attribution_licensed_plain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministerio del Interior, República Oriental del Uruguay")
    assert "licencia_de_datos_abiertos" in source["license_url"]
    assert "Licencia de Datos Abiertos – Uruguay" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_minterior_uy_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"FROM read_csv('{FILES[name]}', delim = " in path
        # Everything is read as text so 'SIN DATO' never breaks the CSV sniffer.
        spec = ", ".join(f"'{c}': 'VARCHAR'" for c in COLUMNS[name])
        assert path.endswith(f"columns = {{{spec}}})")
        assert "TRY_CAST" not in path
        assert len(duckdb.extract_statements(path)) == 1
    assert "delim = ','" in rows["homicides"][2]
    assert "delim = chr(59)" in rows["reported_crimes"][2]


def test_minterior_uy_homicides_reader_casts_dates_and_sin_dato(tmp_path: Path) -> None:
    sample = tmp_path / "homicidios.csv"
    header = ",".join(f'"{c}"' if c != "AÑO" else c for c in COLUMNS["homicides"])
    rest = '"MONTEVIDEO","SECCIONAL 8","OTROS/SIN DATO","OTROS MOTIVOS","NO CORRESPONDE","ARMA DE FUEGO",' \
        '"SIN PROCESADOS","SIN MENORES C/INICIO PROC.","SIN ACLARAR","HOMBRE"'
    tail = '"URUGUAYA","SIN DATO","SIN DATO","VINCULO DESCONOCIDO"'
    sample.write_text(
        header + "\r\n"
        f'"AAA1","30.04.2021",2021,"ABRIL","SEGUNDO TRIMESTRE","VIERNES","8",{rest},"39",{tail}\r\n'
        f'"BMO1","25.09.2016",2016,"SETIEMBRE","TERCER TRIMESTRE","DOMINGO","SIN DATO",{rest},"SIN DATO",{tail}\r\n',
        encoding="utf-8",
    )
    con = duckdb.connect()
    sql = _local_sql("homicides", sample)
    types = dict(con.execute(f"SELECT column_name, column_type FROM (DESCRIBE {sql})").fetchall())
    assert list(types) == COLUMNS["homicides"]
    for column, column_type in types.items():
        assert column_type == TYPES.get(column, "VARCHAR"), column

    result = con.execute(f'SELECT ID_VICTIMA, FECHA, "AÑO", HORA, EDADCALC FROM ({sql}) ORDER BY 1').fetchall()
    assert [(r[0], r[1].isoformat(), r[2], r[3], r[4]) for r in result] == [
        ("AAA1", "2021-04-30", 2021, 8, 39),
        ("BMO1", "2016-09-25", 2016, None, None),
    ]


def test_minterior_uy_reported_crimes_reader_handles_bom_and_semicolons(tmp_path: Path) -> None:
    sample = tmp_path / "otros-delitos.csv"
    sample.write_bytes(
        (
            "\ufeff" + ";".join(COLUMNS["reported_crimes"]) + "\r\n"
            "ABI161166;VIOLENCIA DOMÉSTICA;NO CORRESPONDE;NO CORRESPONDE;NO;01.01.2013;2013;ENERO;"
            "PRIMER SEMESTRE;ENE-MAR;MARTES;0;MONTEVIDEO;SECCIONAL 10;POCITOS\r\n"
            "BBB27344;HURTO;NO CORRESPONDE;DE VEHICULO;NO;01.01.2013;2013;ENERO;"
            "PRIMER SEMESTRE;ENE-MAR;MARTES;SIN DATO;MALDONADO;SECCIONAL 1;NO CORRESPONDE\r\n"
        ).encode("utf-8")
    )
    con = duckdb.connect()
    sql = _local_sql("reported_crimes", sample)
    types = dict(con.execute(f"SELECT column_name, column_type FROM (DESCRIBE {sql})").fetchall())
    assert list(types) == COLUMNS["reported_crimes"]
    for column, column_type in types.items():
        assert column_type == TYPES.get(column, "VARCHAR"), column

    result = con.execute(f'SELECT ID_EVENTO, DELITO, FECHA, "AÑO", HORA, BARRIO_MONTEVIDEO FROM ({sql}) ORDER BY 1').fetchall()
    assert [(r[0], r[1], r[2].isoformat(), r[3], r[4], r[5]) for r in result] == [
        ("ABI161166", "VIOLENCIA DOMÉSTICA", "2013-01-01", 2013, 0, "POCITOS"),
        ("BBB27344", "HURTO", "2013-01-01", 2013, None, "NO CORRESPONDE"),
    ]


def test_minterior_uy_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert FILES[table_id] in validation["direct_sql"]


def test_minterior_uy_warnings_cover_scan_size_and_counting_pitfalls() -> None:
    tables = _tables()
    homicides = "\n".join(tables["homicides"]["warnings"])
    assert "CENTROS CARCELARIOS" in homicides
    crimes = "\n".join(tables["reported_crimes"]["warnings"])
    assert "383 MB" in crimes
    assert "TENTATIVA = 'NO'" in crimes
    assert "homicides table" in crimes
    for table in tables.values():
        assert any("overwritten in place" in w for w in table["warnings"])
