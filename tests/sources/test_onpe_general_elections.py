from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "onpe.general_elections"
NAMESPACE = "odd.onpe.latest"
CKAN = "zip://https://catalogo.datosabiertos.gob.pe/dataset/"
MEMBERS = {
    "president_2021_r1_mesa_votes": CKAN
    + "765504e0-ca8a-49de-9ad3-25d11622b42d/resource/160e7388-f75d-4157-83db-fbc20ac3d7f4/download/"
    + "resultados_1ra_vuelta_version_onpe.zip/Resultados_1ra_vuelta_Version_PCM.csv",
    # The runoff ZIP only exists on the portal's Azure blob; the member has a space before .csv.
    "president_2021_r2_mesa_votes": "zip://https://cuentadatosabiertos.blob.core.windows.net/dataset/"
    + "Resultados_2da_vuelta_Version_ONPE.zip/Resultados_2da_vuelta_Version_PCM .csv",
    "congress_2021_mesa_list_votes": CKAN
    + "da5eeb6b-8553-4a68-9ed4-1900be6a4938/resource/1ed5e52b-13c6-4b6d-af37-ebfdcffc11d5/download/"
    + "eg2021_congresal.zip/EG2021_Congresal.csv",
}
PRESIDENTIAL = {"president_2021_r1_mesa_votes", "president_2021_r2_mesa_votes"}
GEO_COLUMNS = [
    "UBIGEO", "DEPARTAMENTO", "PROVINCIA", "DISTRITO", "TIPO_ELECCION", "MESA_DE_VOTACION",
    "DESCRIP_ESTADO_ACTA", "TIPO_OBSERVACION",
]
# Ballot order of ONPE's 2021 first-round dictionary (VOTOS_P1..VOTOS_P18).
R1_PARTIES = [
    "PARTIDO_NACIONALISTA_PERUANO", "FRENTE_AMPLIO", "PARTIDO_MORADO", "PERU_PATRIA_SEGURA", "VICTORIA_NACIONAL",
    "ACCION_POPULAR", "AVANZA_PAIS", "PODEMOS_PERU", "JUNTOS_POR_EL_PERU", "PARTIDO_POPULAR_CRISTIANO",
    "FUERZA_POPULAR", "UNION_POR_EL_PERU", "RENOVACION_POPULAR", "RENACIMIENTO_UNIDO_NACIONAL", "SOMOS_PERU",
    "PERU_LIBRE", "DEMOCRACIA_DIRECTA", "ALIANZA_PARA_EL_PROGRESO",
]
R2_PARTIES = ["PERU_LIBRE", "FUERZA_POPULAR"]
PRES_TAIL = ["BLANCOS", "NULOS", "IMPUGNADOS", "TRAILING_EMPTY"]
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


def _discovery_rows(release: str) -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_onpe_is_an_odc_by_zipfs_source_with_a_single_eg2021_release() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://opendatacommons.org/licenses/by/1-0/"
    assert "Oficina Nacional de Procesos Electorales (ONPE)" in source["attribution"]
    assert "ODC-BY" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(MEMBERS)

    latest = source["release"]["latest"]
    assert latest["resolve_sql"].strip() == "SELECT 'eg2021' AS release;"
    assert latest["source_release"] == "2021-06-30"


def test_onpe_discovery_sql_is_safe_and_maps_tables_to_zip_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # CKAN resource url fields point at a raw IP; the facade must not use it.
    assert "176.52.136.247" not in discover_sql
    assert discover_sql.count("chr(59)") == len(MEMBERS)

    rows = _discovery_rows("eg2021")
    assert set(rows) == set(MEMBERS)
    for table_id, member in MEMBERS.items():
        name, reader, path, layer, options = rows[table_id]
        assert reader == "read_csv" and layer is None
        assert path == member
        parsed = json.loads(options)
        assert parsed["delim"] == ";" and parsed["quote"] == '"' and parsed["escape"] == '"'
        columns = parsed["columns"]
        assert list(columns)[: len(GEO_COLUMNS)] == GEO_COLUMNS
        assert all(columns[column] == "VARCHAR" for column in GEO_COLUMNS)
        assert columns["N_CVAS"] == "BIGINT" and columns["N_ELEC_HABIL"] == "BIGINT"
        if table_id in PRESIDENTIAL:
            # Latin-1 rows end with an extra ';' the header lacks: skip the header, pin columns.
            assert parsed["header"] is False and parsed["skip"] == 1
            assert parsed["encoding"] == "latin-1"
            parties = R1_PARTIES if table_id.endswith("r1_mesa_votes") else R2_PARTIES
            assert list(columns) == [*GEO_COLUMNS, "N_CVAS", "N_ELEC_HABIL", *parties, *PRES_TAIL]
        else:
            assert parsed["header"] is True and "skip" not in parsed
            assert "encoding" not in parsed  # UTF-8 member
            assert columns["CODIGO_OP"] == "VARCHAR" and columns["UBICACION_EN_CEDULA"] == "BIGINT"
            assert [c for c in columns if c.startswith("N_VOTOS_")] == [f"N_VOTOS_{i}" for i in range(1, 35)]
            assert len(columns) == 48

    unknown = _discovery_rows("eg2016")
    assert all(row[2] is None for row in unknown.values())


def test_onpe_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.onpe.eg2021.{table_id}"
        assert validation["release"] == "eg2021"
        assert validation["source_release"] == "2021-06-30"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.onpe.eg2021.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert f"read_csv('{MEMBERS[table_id]}'" in direct_sql
        assert ("encoding = 'latin-1'" in direct_sql) == (table_id in PRESIDENTIAL)
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)
        # Only the 277 MB congressional member needs the GET-only fast path; the direct control
        # sets it, the facade gets it from discovery.force_download (#1434).
        assert ("SET force_download = true;" in direct_sql) == (table_id not in PRESIDENTIAL)
        assert "force_download" not in odd_sql


def test_onpe_hints_and_warnings_cover_ubigeo_snapshot_and_repeated_turnout() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "not the INEI code" in warnings
        assert "COALESCE" in warnings
        assert "UBIGEO" in table["columns_hint"] and "MESA_DE_VOTACION" in table["columns_hint"]

    r1 = tables["president_2021_r1_mesa_votes"]
    for column in [*R1_PARTIES, *PRES_TAIL]:
        assert column in r1["columns_hint"]
    assert "VOTOS_P16" in r1["columns_hint"]["PERU_LIBRE"]

    r2 = tables["president_2021_r2_mesa_votes"]
    r2_warnings = "\n".join(r2["warnings"])
    assert "not the final JNE proclamation" in r2_warnings
    assert "8,836,380" in r2_warnings
    assert "Pedro Castillo" in r2["columns_hint"]["PERU_LIBRE"]

    congress = tables["congress_2021_mesa_list_votes"]
    congress_warnings = "\n".join(congress["warnings"])
    assert "repeat on all 23 rows" in congress_warnings
    assert "force_download" not in congress_warnings
    assert "downloads the ZIP" in congress_warnings
    assert "N_VOTOS_1" in congress["columns_hint"] and "CODIGO_OP" in congress["columns_hint"]
