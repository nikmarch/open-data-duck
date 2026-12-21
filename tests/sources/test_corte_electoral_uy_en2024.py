from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "corte_electoral_uy.en2024"
NAMESPACE = "odd.corte_electoral_uy.en2024"
BASE_URL = "https://catalogodatos.gub.uy/dataset/7aaa1ff0-8ea5-4302-a3e6-c2d589b484a3/resource/"
RUNOFF_URL = (
    "https://catalogodatos.gub.uy/dataset/2dc312e4-f3f7-41aa-b56d-74389083e7e1/resource/"
    "ac4cbd7c-dc15-4d3f-87ba-c00fb47604b7/download/balotaje-2024.csv"
)
FILES = {
    "votes": f"{BASE_URL}f74aa981-47d3-4165-81be-5d2abcc5f6d5/download/desglose-de-votos.csv",
    "station_totals": f"{BASE_URL}0f149bb6-4fff-463b-bc3a-8ab671bcdf34/download/"
    "totales-generales-por-comision-receptora-de-votos-y-plebiscitos-constitucionales.csv",
    "polling_stations": f"{BASE_URL}cd75fe38-2668-4487-992f-e39ea25ee1b6/download/plan-circuital.csv",
    "ballot_candidates": f"{BASE_URL}7bf5feeb-3d75-41e2-b21a-0a9706174f18/download/"
    "-integracion-de-hojas-de-votacion-eleccion-nacional.csv",
    "runoff_2024": RUNOFF_URL,
}
COLUMNS = {
    "votes": ["TipoRegistro", "Departamento", "CRV", "Series", "Lema", "Descripcion1", "CantidadVotos"],
    "station_totals": [
        "Departamento", "CRV", "Serie", "TotalHabilitados", "TotalVotosEmitidos", "TotalVotosNoObservados",
        "TotalVotosObservados", "TotalAnulados", "TotalEnBlanco", "TotalSoloSi", "SiArt11", "SiArt67",
    ],
    "polling_stations": [
        "Departamento", "NroCircuito", "Serie", "Desde", "Hasta", "Localidad", "Local", "Accesibilidad",
        "TipoCircuito",
    ],
    "ballot_candidates": [
        "Numero", "Departamento", "PartidoPolitico", "Agrupacion", "Candidatura", "SistemaSuplentes", "Sublema",
        "Nombre", "Sexo", "Ordinal", "TitularSuplente",
    ],
    "runoff_2024": [
        "Departamento", "CRV", "Serie", "TotalHabilitados", "TotalVotosEmitidos", "TotalVotosNoObservados",
        "TotalVotosObservados", "TotalAnulados", "TotalEnBlanco", "TotalOrsiCosse", "TotalDelgadoRipoll",
    ],
}
VARCHAR_COLUMNS = {
    "TipoRegistro", "Departamento", "Series", "Lema", "Descripcion1", "Serie", "Localidad", "Local",
    "Accesibilidad", "TipoCircuito", "PartidoPolitico", "Agrupacion", "Candidatura", "SistemaSuplentes",
    "Sublema", "Nombre", "Sexo", "Ordinal", "TitularSuplente",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Fixtures in the upstream shape: comma-delimited, '\n' line ends, unquoted
# headers except where a value contains a comma.
FIXTURES = {
    "votes": (
        "TipoRegistro,Departamento,CRV,Series,Lema,Descripcion1,CantidadVotos\n"
        "HOJA_EN,MO,1,AAA,Partido Frente Amplio,609,120\n"
        "HOJA_EN,MO,1,AAA,Partido Nacional,71,80\n"
        "VOTO_LEMA,MO,1,AAA,Partido Frente Amplio,141;1358,3\n"
        "HOJA_EN,CA,2,ALA ALB,Partido Nacional,71,40\n"
    ),
    "station_totals": (
        "Departamento,CRV,Serie,TotalHabilitados,TotalVotosEmitidos,TotalVotosNoObservados,TotalVotosObservados,"
        "TotalAnulados,TotalEnBlanco,TotalSoloSi,SiArt11,SiArt67\n"
        "MO,1,AAA,397,311,307,4,2,0,7,149,106\n"
    ),
    "polling_stations": (
        "Departamento,NroCircuito,Serie,Desde,Hasta,Localidad,Local ,Accesibilidad,TipoCircuito\n"
        "MO,1,AAA,1,7008,MONTEVIDEO,DIRECCIÓN GENERAL FORESTAL M.G.A.P.-CERRITO 318 ESQ. COLÓN,N,U\n"
    ),
    "ballot_candidates": (
        "Numero,Departamento,PartidoPolitico,Agrupacion,Candidatura,SistemaSuplentes,Sublema,Nombre,"
        "CredencialSerie,CredencialNumero,Sexo,Ordinal,TitularSuplente\n"
        '326,AR,ASAMBLEA POPULAR,NO APLICA,PRESIDENCIAL,NO APLICA,NO APLICA,"MARTINEZ MARUCA, WALTER GONZALO",'
        "BAB,62071,M,NO APLICA,NO APLICA\n"
        '510,AR,CABILDO ABIERTO,TODOS CON MANINI,SENADOR,RESPECTIVO,CORRIENTE NACIONAL MANINISTA,'
        '"ACOSTA , MARIA AMELIA",XYZ,123,F,29.2,S\n'
    ),
    "runoff_2024": (
        "Departamento,CRV,Serie,TotalHabilitados,TotalVotosEmitidos,TotalVotosNoObservados,TotalVotosObservados,"
        "TotalAnulados,TotalEnBlanco,TotalOrsiCosse,TotalDelgadoRipoll\n"
        "MO,1,AAA,397,317,313,4,10,2,147,154\n"
    ),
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


def _local_sql(table_id: str, tmp_path: Path) -> str:
    path = tmp_path / f"{table_id}.csv"
    path.write_text(FIXTURES[table_id], encoding="utf-8")
    return _discovery_rows()[table_id][2].replace(FILES[table_id], str(path))


def test_corte_electoral_uy_is_an_attribution_licensed_plain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Corte Electoral, República Oriental del Uruguay")
    assert "licencia_de_datos_abiertos" in source["license_url"]
    assert "Licencia de Datos Abiertos – Uruguay" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_corte_electoral_uy_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"FROM read_csv('{FILES[name]}', delim = ',', header = true, columns = {{" in path
        assert len(duckdb.extract_statements(path)) == 1


def test_corte_electoral_uy_readers_pin_types_and_names(tmp_path: Path) -> None:
    con = duckdb.connect()
    for table_id, columns in COLUMNS.items():
        sql = _local_sql(table_id, tmp_path)
        types = dict(con.execute(f"SELECT column_name, column_type FROM (DESCRIBE {sql})").fetchall())
        assert list(types) == columns, table_id
        for column, column_type in types.items():
            assert column_type == ("VARCHAR" if column in VARCHAR_COLUMNS else "BIGINT"), (table_id, column)


def test_corte_electoral_uy_votes_keep_voto_lema_sheet_lists(tmp_path: Path) -> None:
    sql = _local_sql("votes", tmp_path)
    result = duckdb.connect().execute(
        f"SELECT TipoRegistro, Departamento, CRV, Lema, Descripcion1, CantidadVotos FROM ({sql}) ORDER BY ALL"
    ).fetchall()
    assert result == [
        ("HOJA_EN", "CA", 2, "Partido Nacional", "71", 40),
        ("HOJA_EN", "MO", 1, "Partido Frente Amplio", "609", 120),
        ("HOJA_EN", "MO", 1, "Partido Nacional", "71", 80),
        ("VOTO_LEMA", "MO", 1, "Partido Frente Amplio", "141;1358", 3),
    ]


def test_corte_electoral_uy_ballot_candidates_drop_voter_credentials(tmp_path: Path) -> None:
    sql = _local_sql("ballot_candidates", tmp_path)
    assert "EXCLUDE (CredencialSerie, CredencialNumero)" in sql
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY Numero").fetchall()
    assert result == [
        (326, "AR", "ASAMBLEA POPULAR", "NO APLICA", "PRESIDENCIAL", "NO APLICA", "NO APLICA",
         "MARTINEZ MARUCA, WALTER GONZALO", "M", "NO APLICA", "NO APLICA"),
        (510, "AR", "CABILDO ABIERTO", "TODOS CON MANINI", "SENADOR", "RESPECTIVO", "CORRIENTE NACIONAL MANINISTA",
         "ACOSTA , MARIA AMELIA", "F", "29.2", "S"),
    ]
    for table in _tables().values():
        for validation in table["validations"]:
            assert "Credencial" not in validation["odd_sql"]
            assert "Credencial" not in validation["direct_sql"]


def test_corte_electoral_uy_polling_stations_trim_local_header(tmp_path: Path) -> None:
    sql = _local_sql("polling_stations", tmp_path)
    result = duckdb.connect().execute(f"SELECT NroCircuito, Local, TipoCircuito FROM ({sql})").fetchall()
    assert result == [(1, "DIRECCIÓN GENERAL FORESTAL M.G.A.P.-CERRITO 318 ESQ. COLÓN", "U")]


def test_corte_electoral_uy_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "en2024"
        assert validation["source_release"] == "2025-07-21"
        assert validation["compare"] == "exact"
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert FILES[table_id] in validation["direct_sql"]


def test_corte_electoral_uy_warnings_cover_counting_pitfalls() -> None:
    tables = _tables()
    votes = "\n".join(tables["votes"]["warnings"])
    assert "both TipoRegistro values" in votes
    assert "station_totals" in votes
    totals = "\n".join(tables["station_totals"]["warnings"])
    assert "SiArt11 / TotalVotosEmitidos" in totals
    candidates = "\n".join(tables["ballot_candidates"]["warnings"])
    assert "CredencialSerie, CredencialNumero" in candidates
    runoff = "\n".join(tables["runoff_2024"]["warnings"])
    assert "2024 candidates" in runoff
