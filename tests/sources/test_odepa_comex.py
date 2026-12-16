from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "odepa.comex"
NAMESPACE = "odd.odepa_comex.x2025"
CKAN_DATASET = "https://datos.odepa.gob.cl/dataset/f9fc0580-37dd-4034-8690-1c04bfbf33af/resource/"
URLS = {
    "exports_product_region_country": (
        f"{CKAN_DATASET}f04ff60c-dc5f-4529-8d63-2611e81774ef/download/comex_exportacion_2025.csv"
    ),
    "imports_product_country": (
        f"{CKAN_DATASET}670c25a8-ff81-48ab-be4d-da0746bc15ec/download/comex_importacion_2025.csv"
    ),
}
COLUMNS = {
    "exports_product_region_country": [
        "anio", "mes", "codigo_producto", "producto", "id_region", "region_origen",
        "pais_destino", "unidad", "volumen", "usd_fob",
    ],
    "imports_product_country": [
        "anio", "mes", "codigo_producto", "producto", "pais_origen", "unidad", "volumen", "usd_cif",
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


def test_odepa_comex_is_a_cc_by_ckan_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("Oficina de Estudios y Políticas Agrarias (ODEPA)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert source["attribution"].startswith("Fuente: ODEPA")
    assert "Licencia CC BY" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == URLS["exports_product_region_country"]
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_odepa_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql tokenizes on non-alphanumeric chars;
    # comex_exportacion/importacion must never yield a bare export/import token.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"read_csv('{URLS[name]}', header = true, columns = {{" in path
        # Tariff codes stay VARCHAR (leading zeros); values are parsed from decimal commas.
        assert "'Codigo producto': 'VARCHAR'" in path
        assert "TRY_CAST(replace(Volumen, ',', '.') AS DECIMAL(18,4)) AS volumen" in path
    assert "TRY_CAST(replace(\"USD FOB\", ',', '.') AS DECIMAL(18,2)) AS usd_fob" in rows[
        "exports_product_region_country"
    ][2]
    assert "TRY_CAST(replace(\"USD CIF\", ',', '.') AS DECIMAL(18,2)) AS usd_cif" in rows[
        "imports_product_country"
    ][2]


def test_odepa_facade_parses_decimal_commas_and_keeps_leading_zeros(tmp_path: Path) -> None:
    sample = tmp_path / "comex_exportacion_2025.csv"
    sample.write_bytes(
        "\ufeff\"Anio\",\"Mes\",\"Codigo producto\",\"Producto\",\"ID region\",\"Region origen\","
        "\"Pais destino\",\"Unidad\",\"Volumen\",\"USD FOB\"\r\n"
        "\"2025\",\"1\",\"08092900\",\"Cerezas frescas\",\"6\",\"Libertador Bernardo O'Higgins\","
        "\"China\",\"Kilo neto\",\"63000,0000\",\"420000,50\"\r\n"
        "\"2025\",\"1\",\"22042100\",\"Vino\",\"20\",\"Mercadería extranjera nacionalizada\","
        "\"Perú\",\"Litro\",\"1234,5678\",\"999,99\"\r\n".encode("utf-8")
    )
    path = _discovery_rows()["exports_product_region_country"][2]
    local_sql = path.replace(URLS["exports_product_region_country"], sample.as_posix())
    result = duckdb.connect().execute(local_sql).fetchall()

    assert [tuple(str(v) for v in row) for row in result] == [
        ("2025", "1", "08092900", "Cerezas frescas", "6", "Libertador Bernardo O'Higgins",
         "China", "Kilo neto", "63000.0000", "420000.50"),
        ("2025", "1", "22042100", "Vino", "20", "Mercadería extranjera nacionalizada",
         "Perú", "Litro", "1234.5678", "999.99"),
    ]


def test_odepa_tables_have_matching_validation_pairs() -> None:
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
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;\n")
        assert f"FROM {ref}\n" in odd_sql
        # The control query wraps the exact facade SQL.
        assert f"FROM ({rows[table_id][2]})\n" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            match = re.search(r"\nWHERE ", sql)
            assert match is not None
            return select + sql[match.start() :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)


def test_odepa_warnings_cover_trade_pitfalls() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "Sector subset only" in warnings
        assert "kept as VARCHAR" in warnings
        assert "Never sum volumen across different unidad values" in warnings
        assert "Spanish country name" in warnings
        assert "HTTP 403" in warnings
        assert "cepii.baci" in warnings
        assert "1998 onward" in warnings
    exports = "\n".join(_tables()["exports_product_region_country"]["warnings"])
    assert "id_region 20" in exports
    assert "statcan.cimt" in exports
