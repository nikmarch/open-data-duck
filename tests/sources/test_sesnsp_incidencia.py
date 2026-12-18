from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "sesnsp.incidencia"
NAMESPACE = "odd.sesnsp.latest"
SHAREPOINT = "https://sspcgob-my.sharepoint.com/personal/cni_sspc_gob_mx/_layouts/15/download.aspx?share="
SHARES = {
    "delitos_estatal": ("IQBfCWBy6I_sSbT6zeQdZvGnAcoyxjlWCljbFWtdTXk0iIY", "latin-1"),
    "delitos_estatal_2026": ("IQD-Db0pnC0iRIETf72wSrfJAQ22dOZ-Tfwpk5BpmNz3S9E", "utf-8"),
    "delitos_municipal_2026": ("IQCILXOik4fkS60ulnYa_soUAWjpPy6K_BptP7ZYmtnIOjU", "utf-8"),
}
MONTHS = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]
STATE_COLUMNS = ["anio", "clave_ent", "entidad", "bien_juridico", "tipo_delito", "subtipo_delito", "modalidad", *MONTHS]
MUNICIPAL_COLUMNS = [*STATE_COLUMNS[:3], "cve_municipio", "municipio", *STATE_COLUMNS[3:]]
HEADER = (
    "Año,Clave_Ent,Entidad,Bien jurídico afectado,Tipo de delito,Subtipo de delito,Modalidad,"
    "Enero,Febrero,Marzo,Abril,Mayo,Junio,Julio,Agosto,Septiembre,Octubre,Noviembre,Diciembre"
)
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


def _local(path: str, table_id: str, archive: Path) -> str:
    url = f"zip://{SHAREPOINT}{SHARES[table_id][0]}&file=x.zip/*.csv"
    assert url in path
    # Read a local plain CSV through the same reader options; zipfs is not needed offline.
    return path.replace(url, str(archive))


def test_sesnsp_is_a_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Secretariado Ejecutivo del Sistema Nacional de Seguridad Pública (SESNSP)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(SHARES)


def test_sesnsp_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(SHARES)
    for name, (_, reader, path) in rows.items():
        share, encoding = SHARES[name]
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        # download.aspx answers httpfs; the dummy .zip param lets zipfs see an archive;
        # the member is globbed because its name carries the monthly cut.
        assert f"read_csv('zip://{SHAREPOINT}{share}&file=x.zip/*.csv', header = true, encoding = '{encoding}'" in path
        assert len(duckdb.extract_statements(path)) == 1


def test_sesnsp_reader_renames_and_zero_pads_codes(tmp_path: Path) -> None:
    rows = _discovery_rows()

    state = tmp_path / "estatal.csv"
    state.write_bytes(
        (
            HEADER + "\r\n"
            "2025,1,Aguascalientes,La vida y la Integridad corporal,Homicidio,Homicidio doloso,"
            "Con arma de fuego,3,0,2,1,1,1,2,1,2,2,2,1\r\n"
            "2025,25,Sinaloa,La vida y la Integridad corporal,Homicidio,Homicidio doloso,"
            "Con arma de fuego,150,160,170,0,0,0,0,0,0,0,0,0\r\n"
        ).encode("latin-1")
    )
    con = duckdb.connect()
    sql = _local(rows["delitos_estatal"][2], "delitos_estatal", state)
    assert [d[0] for d in con.execute(f"DESCRIBE {sql}").fetchall()] == STATE_COLUMNS
    assert con.execute(f"SELECT anio, clave_ent, entidad, enero, diciembre FROM ({sql})").fetchall() == [
        (2025, "01", "Aguascalientes", 3, 1),
        (2025, "25", "Sinaloa", 150, 0),
    ]

    municipal = tmp_path / "municipal.csv"
    header = HEADER.replace("Entidad,", "Entidad,Cve. Municipio,Municipio,")
    municipal.write_bytes(
        (
            "\ufeff" + header + "\r\n"
            "2026,02,Baja California,2004,Tijuana,La vida y la Integridad corporal,Homicidio,"
            "Homicidio doloso,Con arma de fuego,70,60,50,0,0,0,0,0,0,0,0,0\r\n"
            "2026,25,Sinaloa,25999,No especificado,La vida y la Integridad corporal,Homicidio,"
            "Homicidio doloso,Con arma de fuego,1,0,0,0,0,0,0,0,0,0,0,0\r\n"
        ).encode("utf-8")
    )
    sql = _local(rows["delitos_municipal_2026"][2], "delitos_municipal_2026", municipal)
    assert [d[0] for d in con.execute(f"DESCRIBE {sql}").fetchall()] == MUNICIPAL_COLUMNS
    assert con.execute(f"SELECT anio, clave_ent, cve_municipio, municipio, marzo FROM ({sql})").fetchall() == [
        (2026, "02", "02004", "Tijuana", 50),
        (2026, "25", "25999", "No especificado", 0),
    ]


def test_sesnsp_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        expected = MUNICIPAL_COLUMNS if "municipal" in table_id else STATE_COLUMNS
        assert table["ref"] == ref
        assert set(table["columns_hint"]) <= set(expected)
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert f"FROM {ref}\n" in validation["odd_sql"]
        share, encoding = SHARES[table_id]
        assert f"zip://{SHAREPOINT}{share}&file=x.zip/*.csv" in validation["direct_sql"]


def test_sesnsp_warnings_cover_methodology_and_wide_months() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "revised retroactively" in warnings
        assert "share links" in warnings
    assert "methodology break" in "\n".join(tables["delitos_estatal"]["warnings"]).lower()
    assert "UNPIVOT" in "\n".join(tables["delitos_estatal"]["warnings"])
    municipal = "\n".join(tables["delitos_municipal_2026"]["warnings"])
    assert "Deflate64" in municipal
    assert "No especificado" in municipal
    assert "not NULL" in municipal
