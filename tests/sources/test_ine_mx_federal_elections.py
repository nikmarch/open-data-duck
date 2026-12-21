from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ine_mx.federal_elections"
NAMESPACE = "odd.ine_mx_federal_elections.latest"
BASE = "zip://https://www.ine.mx/wp-content/uploads/2024/09/"
PRE = "PRESIDENCIA_2024.zip/PRESIDENCIA_2024/CSV/"
DIP = "DIPUTACIONES_FED_MR_2024.zip/DIPUTACIONES_FED_MR_2024/CSV/"
MEMBERS = {
    "president_polling_station_votes": PRE + "2024_SEE_PRE_NAL_CAS.csv",
    "president_section_votes": PRE + "2024_SEE_PRE_NAL_SEC.csv",
    "president_municipality_votes": PRE + "2024_SEE_PRE_NAL_MUN.csv",
    "president_district_votes": PRE + "2024_SEE_PRE_NAL_DIS.csv",
    "president_district_candidate_votes": PRE + "2024_SEE_PRE_NAL_DISCAND.csv",
    "president_state_votes": PRE + "2024_SEE_PRE_NAL_ENT.csv",
    "deputies_mr_polling_station_votes": DIP + "2024_SEE_DIP_FED_MR_NAL_CAS.csv",
    "elected_officials": PRE + "INTEGRACION_CARGOS_PEF_2024.csv",
}
# Members with a UTF-8 BOM plus Latin-1 accented bytes: read as latin-1 with pinned columns.
LATIN1_TABLES = {"president_polling_station_votes", "president_section_votes", "deputies_mr_polling_station_votes"}
PARTY_COLUMNS = [
    "PAN", "PRI", "PRD", "PVEM", "PT", "MC", "MORENA", "PAN_PRI_PRD", "PAN_PRI", "PAN_PRD", "PRI_PRD",
    "PVEM_PT_MORENA", "PVEM_PT", "PVEM_MORENA", "PT_MORENA",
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


def test_ine_mx_is_a_libre_uso_zipfs_source_with_a_single_pef2024_release() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://sidj.ine.mx/restWSsidj-nc/app/doc/30/20/1"
    assert "Instituto Nacional Electoral (INE)" in source["attribution"]
    assert "libre uso" in source["attribution"] and "INE/CG281/2016" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(MEMBERS)

    latest = source["release"]["latest"]
    assert latest["resolve_sql"].strip() == "SELECT 'pef2024' AS release;"
    assert latest["source_release"] == "2024-09-11"
    assert "pinned" not in source["release"]


def test_ine_mx_discovery_sql_is_safe_and_maps_tables_to_zip_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # The Senate ZIPs have a non-ASCII folder name zipfs cannot address.
    assert "SENADUR" not in discover_sql

    rows = _discovery_rows("pef2024")
    assert set(rows) == set(MEMBERS)
    for table_id, member in MEMBERS.items():
        name, reader, path, layer, options = rows[table_id]
        assert reader == "read_csv" and layer is None
        assert path == BASE + member
        parsed = json.loads(options)
        assert parsed["header"] is True and parsed["delim"] == ","
        assert parsed["quote"] == '"' and parsed["escape"] == '"'
        if table_id in LATIN1_TABLES:
            assert parsed["encoding"] == "latin-1"
            columns = parsed["columns"]
            # Pinned columns replace the BOM-prefixed first header.
            assert next(iter(columns)) == "CIRCUNSCRIPCION"
            assert all(column in columns for column in PARTY_COLUMNS)
            assert columns["SECCION"] == "BIGINT" and columns["LISTA_NOMINAL"] == "BIGINT"
            assert columns["TIPO_CASILLA" if "CAS" in member else "NOMBRE_ESTADO"] == "VARCHAR"
        else:
            # ASCII/UTF-8 members fail under latin-1, so they keep the default encoding.
            assert "encoding" not in parsed

    deputies = json.loads(rows["deputies_mr_polling_station_votes"][4])["columns"]
    assert deputies["CAND_IND1"] == "BIGINT" and deputies["CAND_IND2"] == "BIGINT"
    assert deputies["TRIBUNAL"] == "VARCHAR"
    officials = json.loads(rows["elected_officials"][4])["columns"]
    assert officials["PORCENTAJE_VOTACION_GANADOR"] == "VARCHAR"
    assert officials["VOTACION_GANADOR"] == "BIGINT"

    unknown = _discovery_rows("pef2021")
    assert all(row[2] is None for row in unknown.values())


def test_ine_mx_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.ine_mx_federal_elections.pef2024.{table_id}"
        assert validation["release"] == "pef2024"
        assert validation["source_release"] == "2024-09-11"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.ine_mx_federal_elections.pef2024.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert f"read_csv('{BASE}{MEMBERS[table_id]}'" in direct_sql
        assert ("encoding = 'latin-1'" in direct_sql) == (table_id in LATIN1_TABLES)
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)


def test_ine_mx_hints_and_warnings_cover_keys_candidates_and_annulments() -> None:
    tables = _tables()

    station = tables["president_polling_station_votes"]
    for column in ["CIRCUNSCRIPCION", "SECCION", "TIPO_CASILLA", "LISTA_NOMINAL", "TRIBUNAL", *PARTY_COLUMNS]:
        assert column in station["columns_hint"]
    station_warnings = "\n".join(station["warnings"])
    assert "unique only within ID_ESTADO" in station_warnings
    assert "Sheinbaum = MORENA + PT + PVEM" in station_warnings
    assert "LISTA_NOMINAL = 0" in station_warnings
    assert "not the preliminary PREP" in station_warnings
    assert "encoding latin-1" in station_warnings

    candidates = "\n".join(tables["president_district_candidate_votes"]["warnings"])
    assert "candidate totals" in candidates

    deputies = tables["deputies_mr_polling_station_votes"]
    assert "CAND_IND1" in deputies["columns_hint"]
    deputies_warnings = "\n".join(deputies["warnings"])
    assert "TRIBUNAL = 'ANULADA'" in deputies_warnings
    assert any("ANULADA" in item for item in deputies["ask_for"])

    officials = tables["elected_officials"]
    assert "PERSONA_CANDIDATA" in officials["columns_hint"]
    assert "real public office holders" in "\n".join(officials["warnings"])
