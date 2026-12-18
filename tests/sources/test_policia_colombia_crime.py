from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "policia_colombia.crime"
NAMESPACE = "odd.policia_colombia.x2025"
BASE_URL = "https://www.datos.gov.co/resource/"
DATASETS = {
    "vehicle_thefts": "9vha-vh9n",
    "residential_commercial_thefts": "6sqw-8cg5",
    "other_thefts": "d4fr-sbn2",
    "sexual_offences": "fpe5-yrmw",
    "domestic_violence": "vuyt-mqpw",
    "threats": "meew-mguv",
    "personal_injuries": "72sg-cybi",
    "traffic_homicides": "ha6j-pa2r",
    "terrorism": "37p5-impc",
}
PLACE = ["departamento", "municipio", "codigo_dane", "armas_medios", "fecha_hecho"]
VICTIM = ["genero", "grupo_etario"]
COLUMNS = {
    "vehicle_thefts": PLACE + VICTIM + ["tipo_de_hurto", "cantidad"],
    "residential_commercial_thefts": PLACE + VICTIM + ["tipo_de_hurto", "cantidad"],
    "other_thefts": PLACE + VICTIM + ["tipo_de_hurto", "cantidad"],
    "sexual_offences": PLACE + VICTIM + ["delito", "cantidad"],
    "domestic_violence": PLACE + VICTIM + ["cantidad"],
    "threats": PLACE + VICTIM + ["cantidad"],
    "personal_injuries": PLACE + VICTIM + ["descripcion_conducta", "cantidad"],
    "traffic_homicides": PLACE + VICTIM + ["descripcion_conducta", "cantidad"],
    "terrorism": PLACE + ["cantidad"],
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


def test_policia_colombia_is_a_cc_by_sa_socrata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["authority"].startswith("Policía Nacional de Colombia")
    assert "DIJIN" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert source["attribution"].startswith("Fuente: DIJIN")
    assert "CC BY-SA 4.0" in source["attribution"]
    assert "Cifras sujetas a variación" in source["attribution"]
    for dataset in DATASETS.values():
        assert dataset in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(DATASETS)


def test_policia_colombia_discovery_is_safe_bounded_soda_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(DATASETS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"read_csv('{BASE_URL}{DATASETS[name]}.csv?$select=" in path
        # Year pinned by SoQL text match, deterministic order, explicit cap.
        assert "&$where=fecha_hecho%20like%20%27%25/2025%27&$order=:id&$limit=500000'" in path
        # Codes stay text (leading zeros); dates and counts are parsed in DuckDB.
        assert "'codigo_dane': 'VARCHAR'" in path
        assert "CAST(strptime(fecha_hecho, '%d/%m/%Y') AS DATE) AS fecha_hecho" in path
        assert "CAST(cantidad AS INTEGER) AS cantidad" in path
    assert "grupo_etar_o AS grupo_etario" in rows["traffic_homicides"][2]
    assert "descripci_n_conducta AS descripcion_conducta" in rows["personal_injuries"][2]


def test_policia_colombia_facade_parses_dates_and_keeps_dane_codes() -> None:
    path = _discovery_rows()["traffic_homicides"][2]
    sample = (
        "(VALUES ('ATLÁNTICO', 'Barranquilla (CT)', '08001000', 'MOTO', '05/03/2025', 'MASCULINO', "
        "'ADULTOS', 'ARTÍCULO 109. HOMICIDIO CULPOSO ( EN ACCIDENTE DE TRÁNSITO)', '2')) "
        "AS t(departamento, municipio, codigo_dane, armas_medios, fecha_hecho, genero, grupo_etar_o, "
        "descripci_n_conducta, cantidad)"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    result = con.execute(local_sql)

    assert [col[0] for col in result.description] == COLUMNS["traffic_homicides"]
    row = result.fetchone()
    assert row is not None
    assert row[2] == "08001000"
    assert str(row[4]) == "2025-03-05"
    assert row[-1] == 2


def test_policia_colombia_tables_have_matching_validation_pairs() -> None:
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
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert f"FROM ({rows[table_id][2]})\n" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            return select + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)


def test_policia_colombia_warnings_cover_crime_record_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "Cifras sujetas a variación" in warnings
        assert "add up cantidad" in warnings
        assert "dd/mm/yyyy" in warnings
        assert "never cast it to a number" in warnings
        assert "share-alike" in warnings
        assert "no intentional homicide" in warnings
    assert "grupo_etar_o" in "\n".join(_tables()["traffic_homicides"]["warnings"])
    assert "no genero or grupo_etario" in "\n".join(_tables()["terrorism"]["warnings"])
