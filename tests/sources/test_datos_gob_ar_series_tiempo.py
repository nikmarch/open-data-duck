from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "datos_gob_ar.series-tiempo"
NAMESPACE = "odd.datos_gob_ar.latest"
CATALOG_URL = "https://apis.datos.gob.ar/series/api/dump/series-tiempo-metadatos.csv/"
CPI_SERIE_ID = "148.3_INIVELNAL_DICI_M_26"
CPI_URL = f"https://apis.datos.gob.ar/series/api/series/?ids={CPI_SERIE_ID}&format=csv&limit=5000"
CATALOG_COLUMNS = {
    "catalogo_id": "VARCHAR",
    "dataset_id": "VARCHAR",
    "distribucion_id": "VARCHAR",
    "serie_id": "VARCHAR",
    "indice_tiempo_frecuencia": "VARCHAR",
    "serie_titulo": "VARCHAR",
    "serie_unidades": "VARCHAR",
    "serie_descripcion": "VARCHAR",
    "distribucion_titulo": "VARCHAR",
    "distribucion_descripcion": "VARCHAR",
    "distribucion_url_descarga": "VARCHAR",
    "dataset_responsable": "VARCHAR",
    "dataset_fuente": "VARCHAR",
    "dataset_titulo": "VARCHAR",
    "dataset_descripcion": "VARCHAR",
    "dataset_tema": "VARCHAR",
    "serie_indice_inicio": "DATE",
    "serie_indice_final": "DATE",
    "serie_valores_cant": "BIGINT",
    "serie_dias_no_cubiertos": "BIGINT",
    "serie_actualizada": "BOOLEAN",
    "serie_valor_ultimo": "DOUBLE",
    "serie_valor_anterior": "DOUBLE",
    "serie_var_pct_anterior": "DOUBLE",
    "serie_discontinuada": "BOOLEAN",
    "consultas_total": "BIGINT",
    "consultas_30_dias": "BIGINT",
    "consultas_90_dias": "BIGINT",
    "consultas_180_dias": "BIGINT",
}
CPI_COLUMNS = {"indice_tiempo": "DATE", "ipc_nivel_general_nacional": "DOUBLE"}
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


def _discover_options() -> dict[str, tuple[str, dict]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    parts = discover_sql.split("UNION ALL")
    result = {}
    for part in parts:
        name = re.search(r"'([a-z_]+)' AS name", part).group(1)
        path = re.search(r"'([^']+)' AS path", part).group(1)
        start = part.index("'{") + 1
        end = part.index("}'", start) + 1
        result[name] = (path, json.loads(part[start:end]))
    return result


def test_datos_gob_ar_declares_source_and_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert "datos.gob.ar" in source["authority"]
    assert "INDEC" in source["authority"]
    assert "Creative Commons Attribution 4.0" in source["attribution"]
    assert "dataset_fuente" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "live-api-csv", "url": CPI_URL}
    assert source["discovery"]["namespace"] == NAMESPACE

    tables = _tables()
    assert list(tables) == ["series_catalog", "ipc_nacional_monthly"]
    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        validation = table["validations"][0]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert "INSTALL httpfs;" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "LOAD httpfs" not in validation["odd_sql"]


def test_datos_gob_ar_validations_compare_same_rows() -> None:
    tables = _tables()

    catalog = tables["series_catalog"]["validations"][0]
    assert f"read_csv('{CATALOG_URL}')" in catalog["direct_sql"]
    assert catalog["order_by"] == ["serie_id"]
    assert catalog["limit"] == 1
    for sql in (catalog["direct_sql"], catalog["odd_sql"]):
        assert f"WHERE serie_id = '{CPI_SERIE_ID}'" in sql
        assert "LIMIT 1" in sql

    cpi = tables["ipc_nacional_monthly"]["validations"][0]
    assert f"ids={CPI_SERIE_ID}&format=csv&start_date=2024-01-01&end_date=2024-12-01" in cpi["direct_sql"]
    assert "BETWEEN DATE '2024-01-01' AND DATE '2024-12-01'" in cpi["odd_sql"]
    assert cpi["order_by"] == ["indice_tiempo"]
    assert cpi["limit"] == 6
    for sql in (cpi["direct_sql"], cpi["odd_sql"]):
        assert "SELECT indice_tiempo, ipc_nivel_general_nacional" in sql
        assert "ORDER BY indice_tiempo" in sql
        assert "LIMIT 6" in sql


def test_datos_gob_ar_discovery_pins_paths_and_column_types() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql.strip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count("'read_csv' AS reader") == 2

    options = _discover_options()
    assert options["series_catalog"] == (
        CATALOG_URL,
        {"header": True, "delim": ",", "quote": '"', "escape": '"', "columns": CATALOG_COLUMNS},
    )
    assert options["ipc_nacional_monthly"] == (CPI_URL, {"header": True, "columns": CPI_COLUMNS})

    tables = _tables()
    assert set(tables["series_catalog"]["columns_hint"]) == set(CATALOG_COLUMNS)
    assert set(tables["ipc_nacional_monthly"]["columns_hint"]) == set(CPI_COLUMNS)


def test_datos_gob_ar_warnings_cover_redirect_license_and_fixed_series() -> None:
    tables = _tables()
    catalog_warnings = "\n".join(tables["series_catalog"]["warnings"])
    assert "trailing slash" in catalog_warnings
    assert "presigned S3" in catalog_warnings
    assert "NULL dataset_fuente" in catalog_warnings
    assert "serie_discontinuada" in catalog_warnings
    assert "ODbL" in catalog_warnings
    assert "metadata=full" in catalog_warnings

    cpi_warnings = "\n".join(tables["ipc_nacional_monthly"]["warnings"])
    assert "one fixed series" in cpi_warnings
    assert "up to 40 ids" in cpi_warnings
    assert "serie_titulo" in cpi_warnings
    assert "Creative Commons Attribution 4.0" in cpi_warnings

    for table in tables.values():
        assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
