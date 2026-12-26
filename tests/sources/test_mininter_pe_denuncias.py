from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mininter_pe.denuncias"
NAMESPACE = "odd.mininter_pe.latest"
TABLE_ID = "police_complaints_district_monthly"
REF = f"{NAMESPACE}.{TABLE_ID}"
FILE_BASE = "https://www.datosabiertos.gob.pe/sites/default/files/DATASET_Denuncias%20Policiales_"
YEAR_FILES = [f"{FILE_BASE}{year}.csv" for year in range(2018, 2026)] + [f"{FILE_BASE}2026_0.csv"]
# Upstream Spanish header -> (facade column, upstream type declared in the explicit columns schema)
SOURCE_COLUMNS = {
    "ANIO_REGISTRO": ("year", "INTEGER"),
    "MES_REGISTRO": ("month", "INTEGER"),
    "DPTO_HECHO_NEW": ("department", "VARCHAR"),
    "PROV_HECHO": ("province", "VARCHAR"),
    "DIST_HECHO": ("district", "VARCHAR"),
    "UBIGEO_HECHO": ("ubigeo", "VARCHAR"),
    "P_MODALIDADES": ("modality", "VARCHAR"),
    "cantidad": ("complaints", "BIGINT"),
}
COLUMNS = [facade for facade, _ in SOURCE_COLUMNS.values()]
FACADE_TYPES = {
    "year": "INTEGER", "month": "INTEGER", "department": "VARCHAR", "province": "VARCHAR",
    "district": "VARCHAR", "ubigeo": "VARCHAR", "modality": "VARCHAR", "complaints": "BIGINT",
}
MODALITIES = [
    "Hurto", "Robo", "Estafa", "Extorsión", "Secuestro", "Violencia contra la mujer e integrantes", "Otros",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

HEADER = ",".join(SOURCE_COLUMNS) + "\n"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _local_facade_sql(paths: list[Path]) -> str:
    """Rewrite the discovery path so the yearly read_csv list reads local files instead."""
    path = _discovery_row()[2]
    remote_list = "[" + ", ".join(f"'{url}'" for url in YEAR_FILES) + "]"
    assert remote_list in path
    local_list = "[" + ", ".join(f"'{p}'" for p in paths) + "]"
    path = path.replace(remote_list, local_list)
    assert FILE_BASE not in path
    return path


def test_mininter_pe_is_a_keyless_odc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "PE"}]
    assert source["authority"].startswith("Ministerio del Interior del Perú (MININTER)")
    assert "datosabiertos.gob.pe" in source["authority"]
    # Same ODC-By terms already accepted for onpe.general_elections on the same portal.
    assert source["license_url"] == "https://opendatacommons.org/licenses/by/1-0/"
    assert source["attribution"].startswith("Source: Ministerio del Interior del Perú (MININTER)")
    assert "ODC-By 1.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == (
        "https://www.datosabiertos.gob.pe/dataset/denuncias-policiales-registradas-nivel-nacional-mininter"
    )
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_mininter_pe_does_not_collide_with_other_peru_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    peru = {
        source["id"]: source
        for source in registry["sources"]
        if any(g.get("code") == "PE" for g in source.get("geography", [])) and source["id"] != SOURCE_ID
    }

    assert {"onpe.general_elections", "mincetur.goods_trade"} <= set(peru)
    for sibling in peru.values():
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert REF not in {table["ref"] for table in sibling["tables"]}


def test_mininter_pe_table_is_table_first() -> None:
    table = _table()

    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_basis"] == "full"
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_estimate"] > 0
    assert table["ask_for"]
    assert "One row is the number of complaints" in table["description"]
    for modality in MODALITIES:
        assert modality in table["columns_hint"]["modality"]
    warnings = "\n".join(table["warnings"])
    assert "Smoke sample on 2026-12-26" in warnings
    assert "Reader:" in warnings
    assert "Overlap:" in warnings
    assert "denuncias" in warnings
    assert "_2026_0.csv" in warnings
    assert "LIMA METROPOLITANA" in warnings


def test_mininter_pe_validation_pair_matches() -> None:
    table = _table()
    [validation] = table["validations"]

    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["month", "modality"]
    assert validation["limit"] == 10

    direct_sql = validation["direct_sql"]
    assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;")
    assert f"read_csv('{FILE_BASE}2025.csv', delim = ',', header = true, columns = {{" in direct_sql
    for header, (_, duck_type) in SOURCE_COLUMNS.items():
        assert f"'{header}': '{duck_type}'" in direct_sql, header
    assert "WHERE ANIO_REGISTRO = 2025 AND DPTO_HECHO_NEW = 'AREQUIPA' AND MES_REGISTRO IN (1, 2)" in direct_sql
    assert "SELECT MES_REGISTRO AS month, P_MODALIDADES AS modality, sum(cantidad) AS complaints" in direct_sql

    odd_sql = validation["odd_sql"]
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    assert "httpfs" not in odd_sql
    assert "WHERE year = 2025 AND department = 'AREQUIPA' AND month IN (1, 2)" in odd_sql
    assert "SELECT month, modality, sum(complaints) AS complaints" in odd_sql
    for sql in (direct_sql, odd_sql):
        assert "ORDER BY month, modality" in sql
        assert "LIMIT 10" in sql


def test_mininter_pe_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == TABLE_ID
    assert reader == "sql"
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert len(duckdb.extract_statements(path)) == 1
    # One file per year, 2018 through the current-year snapshot, all on the portal's own host.
    urls = re.findall(r"'(https://[^']+)'", path)
    assert urls == YEAR_FILES
    assert all(url.startswith(FILE_BASE) for url in urls)
    assert "delim = ',', header = true, columns = {" in path
    spec = ", ".join(f"'{header}': '{duck_type}'" for header, (_, duck_type) in SOURCE_COLUMNS.items())
    assert path.endswith(f"columns = {{{spec}}})")
    for header, (facade, _) in SOURCE_COLUMNS.items():
        if header == "UBIGEO_HECHO":
            assert "lpad(UBIGEO_HECHO, 6, '0') AS ubigeo" in path
        else:
            assert f"{header} AS {facade}" in path, header


def test_mininter_pe_facade_unions_years_renames_and_zero_pads_ubigeo(tmp_path: Path) -> None:
    first = tmp_path / "DATASET_Denuncias Policiales_2018.csv"
    first.write_text(
        HEADER
        + "2018,1,AMAZONAS,BAGUA,ARAMANGO,10202,Otros,6\n"
        + "2018,12,LIMA METROPOLITANA,LIMA,MIRAFLORES,150122,Hurto,311\n",
        encoding="utf-8",
    )
    second = tmp_path / "DATASET_Denuncias Policiales_2026_0.csv"
    second.write_text(
        HEADER
        + "2026,11,AREQUIPA,AREQUIPA,MIRAFLORES,40110,Extorsión,41\n"
        + "2026,11,UCAYALI,PURUS,PURUS,250401,Violencia contra la mujer e integrantes,2\n",
        encoding="utf-8",
    )
    # Pad the list to the same length as the remote one with the two fixtures.
    paths = [first] * 8 + [second]

    con = duckdb.connect()
    sql = _local_facade_sql(paths)
    types = dict(con.execute(f"SELECT column_name, column_type FROM (DESCRIBE {sql})").fetchall())
    assert list(types) == COLUMNS
    assert types == FACADE_TYPES

    rows = con.execute(
        f"SELECT year, month, department, district, ubigeo, modality, complaints FROM ({sql}) "
        "WHERE year = 2026 OR district = 'ARAMANGO' GROUP BY ALL ORDER BY year, ubigeo"
    ).fetchall()
    assert rows == [
        (2018, 1, "AMAZONAS", "ARAMANGO", "010202", "Otros", 6),
        (2026, 11, "AREQUIPA", "MIRAFLORES", "040110", "Extorsión", 41),
        (2026, 11, "UCAYALI", "PURUS", "250401", "Violencia contra la mujer e integrantes", 2),
    ]
    # Every file in the list is read (the 2018 fixture appears 8 times).
    assert con.execute(f"SELECT count(*) FROM ({sql}) WHERE year = 2018").fetchone() == (16,)
    assert con.execute(f"SELECT count(*) FROM ({sql}) WHERE length(ubigeo) <> 6").fetchone() == (0,)
