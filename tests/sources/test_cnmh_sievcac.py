from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cnmh.sievcac"
NAMESPACE = "odd.cnmh.latest"
BASE_URL = "https://www.datos.gov.co/resource/"
# modality stem -> (cases dataset, victims dataset) on datos.gov.co
MODALITIES = {
    "massacre": ("d78j-f66e", "cj8q-zu3u"),
    "targeted_killing": ("sysu-pezb", "djr9-7s3i"),
    "enforced_disappearance": ("9r7i-ek3s", "c59y-p4sz"),
    "kidnapping": ("cdw6-jexv", "sg55-sszm"),
    "combat_action": ("39qq-a72j", "chb6-bfmq"),
    "landmine": ("grup-7tjb", "52eu-ic7d"),
    "sexual_violence": ("k9qg-2svz", "gtg9-672t"),
    "child_recruitment": ("hzd2-7ea7", "fc55-h9nc"),
    "civilian_property_damage": ("x27p-cm5t", "a2ga-ur2i"),
    "attack_on_town": ("3xsy-8xcp", "g3r2-mc68"),
    "terrorist_attack": ("yfd7-8c9d", "4jfs-zi6u"),
}
TABLE_DATASETS = {
    f"{stem}_{kind}": dataset
    for stem, pair in MODALITIES.items()
    for kind, dataset in zip(("cases", "victims"), pair)
}
EVENT_KEY = ["id_caso", "ano", "mes", "dia", "codigo_dane_de_municipio", "municipio", "departamento"]
HARM_FLAGS = [
    "abandono_o_despojo_forzado", "amenaza_o_intimidacion", "ataque_contra_mision_medica",
    "confinamiento_o_restriccion", "desplazamiento_forzado", "extorsion", "lesionados_civiles",
    "pillaje", "tortura", "violencia_basada_en_genero", "otro_hecho_simultaneo",
]
VICTIM_CORE = ["id_persona", "sexo", "etnia", "ocupacion"]
VICTIM_STATUS = [
    "calidad_de_la_victima", "tipo_de_poblacion_vulnerable", "militante_politico",
    "fuerza_o_grupo_armado", "descripcion_fuerza_o_grupo_armado",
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


def _local_columns(path: str, upstream_columns: list[str]) -> list[str]:
    """Column names the facade SELECT produces, evaluated against an empty local relation."""
    sample = "(SELECT " + ", ".join(f"NULL::VARCHAR AS {name}" for name in upstream_columns) + " WHERE false)"
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    return [col[0] for col in duckdb.connect().execute(local_sql).description]


def _upstream_columns(path: str) -> list[str]:
    select = re.search(r"\$select=([^&]+)&", path)
    assert select is not None
    return select.group(1).split(",")


def test_cnmh_sievcac_is_a_cc_by_sa_socrata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["authority"].startswith("Centro Nacional de Memoria Histórica")
    assert "SIEVCAC" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert source["attribution"].startswith("Fuente: Centro Nacional de Memoria Histórica")
    assert "CC BY-SA 4.0" in source["attribution"]
    for dataset in TABLE_DATASETS.values():
        assert dataset in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "2026-09-30"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_DATASETS)
    assert len(_tables()) == 22


def test_cnmh_sievcac_discovery_is_safe_bounded_soda_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(TABLE_DATASETS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"read_csv('{BASE_URL}{TABLE_DATASETS[name]}.csv?$select=" in path
        # Deterministic order, explicit cap above every row count (max 184,942).
        assert "&$order=:id&$limit=500000'" in path
        # Upstream free text contains doubled quotes inside quoted fields; the
        # sniffer picks escape='' and fails, so the escape is pinned.
        assert "quote = '\"', escape = '\"'" in path
        # Every upstream column is read as VARCHAR and typed in SQL.
        upstream = _upstream_columns(path)
        for column in upstream:
            assert f"'{column}': 'VARCHAR'" in path
        assert "CAST(id_caso AS BIGINT) AS id_caso" in path
        assert "AS DOUBLE) AS longitud" in path and "AS DOUBLE) AS latitud" in path


def test_cnmh_sievcac_facade_columns_match_hints() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        path = rows[table_id][2]
        columns = _local_columns(path, _upstream_columns(path))
        assert columns == list(table["columns_hint"]), table_id
        assert columns[: len(EVENT_KEY)] == EVENT_KEY or set(EVENT_KEY) <= set(columns), table_id
        assert columns[-2:] == ["longitud", "latitud"], table_id
        # DANE codes stay text so leading zeros and EXVEN-style border codes survive.
        assert "codigo_dane_de_municipio" in columns
        assert re.search(r"CAST\([a-z_]+ AS INTEGER\) AS codigo_dane_de_municipio", path) is None
        if table_id.endswith("_cases"):
            assert "total_de_victimas_del_caso" in columns, table_id
            if table_id not in ("combat_action_cases", "attack_on_town_cases"):
                assert "presunto_responsable" in columns and "descripcion_presunto_responsable" in columns, table_id
            if table_id != "combat_action_cases":
                assert set(HARM_FLAGS) <= set(columns), table_id
        else:
            assert set(VICTIM_CORE) <= set(columns), table_id
            assert "edad" in columns
            if table_id != "child_recruitment_victims":
                assert set(VICTIM_STATUS[:1]) <= set(columns), table_id


def test_cnmh_sievcac_facade_parses_point_and_keeps_dane_codes() -> None:
    path = _discovery_rows()["massacre_cases"][2]
    upstream = _upstream_columns(path)
    values = {name: "NULL" for name in upstream}
    values.update({
        "id_caso": "'100649'", "a_o": "'1997'", "mes": "'7'", "d_a": "'15'",
        "c_digo_dane_de_municipio": "'05837'", "municipio": "'TURBO'", "departamento": "'ANTIOQUIA'",
        "presunto_responsable": "'GRUPO PARAMILITAR'", "desplazamiento_forzado": "'1.0'",
        "total_de_v_ctimas_del_caso": "'5'", "latitud_longitud": "'POINT (-76.71644711 7.934321468)'",
    })
    sample = "(SELECT " + ", ".join(f"{values[name]}::VARCHAR AS {name}" for name in upstream) + ")"
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    result = duckdb.connect().execute(local_sql)
    fetched = result.fetchone()
    assert fetched is not None
    row: dict[str, Any] = dict(zip([col[0] for col in result.description], fetched))

    assert row["id_caso"] == 100649
    assert row["ano"] == 1997 and row["mes"] == 7 and row["dia"] == 15
    assert row["codigo_dane_de_municipio"] == "05837"
    assert row["desplazamiento_forzado"] == 1
    assert row["total_de_victimas_del_caso"] == 5
    assert abs(row["longitud"] - -76.71644711) < 1e-9
    assert abs(row["latitud"] - 7.934321468) < 1e-9


def test_cnmh_sievcac_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2026-09-30"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert f"FROM ({rows[table_id][2]})\n" in direct_sql
        # Historic window that semestral revisions rarely move.
        assert re.search(r"WHERE ano BETWEEN (19|20)\d\d AND 2009\n", odd_sql)

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            return select + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)


def test_cnmh_sievcac_warnings_cover_conflict_record_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "Publish aggregates" in warnings
        assert "ano = 0" in warnings
        assert "source_release_floats" in warnings
        assert "Never cast it to a number" in warnings
        assert "ASCII-mangled" in warnings
        assert "not NULL" in warnings
        assert "ucdp.ged" in warnings
        assert "share-alike" in warnings
        assert "$limit=500000" in warnings
        assert "503" in warnings
    tables = _tables()
    assert "three or more" in "\n".join(tables["massacre_cases"]["warnings"])
    assert "misnamed latitud" in "\n".join(tables["targeted_killing_cases"]["warnings"])
    assert "latritud_longitud" in "\n".join(tables["civilian_property_damage_cases"]["warnings"])
    assert "grupo_armado_1..3" in "\n".join(tables["combat_action_cases"]["warnings"])
    assert "COMBATIENTE" in "\n".join(tables["combat_action_victims"]["warnings"])
    assert "role flags" in "\n".join(tables["child_recruitment_victims"]["warnings"])
    assert "64% of cases have ano = 0" in "\n".join(tables["child_recruitment_cases"]["warnings"])
    assert "empty on every row" in "\n".join(tables["kidnapping_victims"]["warnings"])
    assert "empty on every row" in "\n".join(tables["landmine_victims"]["warnings"])
