from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "defensa_consumidor_uy.sipc"
NAMESPACE = "odd.defensa_consumidor_uy.latest"
BASE_URL = "https://catalogodatos.gub.uy/dataset/c2edcd30-8a99-45da-b208-b76056de430e/resource/"
FILES = {
    "prices": f"{BASE_URL}8226cb72-6ff0-4ed5-84a4-6eb7ee3be208/download/precios_2026.csv",
    "products": f"{BASE_URL}03e4e104-5a4a-4597-988f-7ba6df749ff8/download/productos.csv",
    "stores": f"{BASE_URL}26a1743a-2a63-4712-a220-a5a19879e748/download/establecimiento.csv",
}
FACADE_COLUMNS = {
    "prices": {
        "ID_PrecioDiario": "BIGINT", "Declaracion": "TIMESTAMP", "Fecha": "DATE", "Fecha_anterior": "DATE",
        "Oferta": "INTEGER", "Precio": "DOUBLE", "PrecioAnterior": "DOUBLE", "Publico": "VARCHAR",
        "Establecimiento": "INTEGER", "Feria_id": "INTEGER", "Presentacion_Producto": "INTEGER",
    },
    "products": {
        "id_producto": "INTEGER", "producto": "VARCHAR", "marca": "VARCHAR", "especificacion": "VARCHAR",
        "nombre": "VARCHAR",
    },
    "stores": {
        "id_establecimiento": "INTEGER", "razon_social": "VARCHAR", "nombre_sucursal": "VARCHAR",
        "direccion": "VARCHAR", "ccz": "INTEGER", "barrio": "VARCHAR", "cajas": "INTEGER", "cadena": "VARCHAR",
        "latitude": "DOUBLE", "longitude": "DOUBLE", "ciudad": "VARCHAR", "depto": "VARCHAR",
        "id_depto": "INTEGER", "localidad": "INTEGER", "superficie_m2": "INTEGER",
    },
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


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _local_sql(table_id: str, path: Path) -> str:
    return _discovery_rows()[table_id][2].replace(FILES[table_id], str(path))


def _described(con: duckdb.DuckDBPyConnection, sql: str) -> dict[str, str]:
    return {row[0]: row[1] for row in con.execute(f"DESCRIBE SELECT * FROM ({sql})").fetchall()}


def test_sipc_is_an_attribution_licensed_ckan_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("Área de Defensa del Consumidor, Ministerio de Economía y Finanzas (MEF)")
    assert "catalogodatos.gub.uy" in source["authority"]
    assert "licencia_de_datos_abiertos" in source["license_url"]
    assert "Licencia de Datos Abiertos – Uruguay" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert "auth" not in source
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["release"]["latest"]["url"].endswith("sistema-de-informacion-de-precios-al-consumidor-2026")
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(FACADE_COLUMNS)


def test_sipc_is_classified_as_emerging_national_economy() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("economy-labor", "emerging-national")


def test_sipc_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(FACADE_COLUMNS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert f"FROM read_csv('{FILES[name]}', delim = " in path
        assert len(duckdb.extract_statements(path)) == 1

    prices = rows["prices"][2]
    assert "delim = ','" in prices
    assert "nullstr = ['\\N', 'NA']" in prices
    spec = ", ".join(f"'{column}': '{column_type}'" for column, column_type in FACADE_COLUMNS["prices"].items())
    assert prices.endswith(f"columns = {{{spec}}})")

    for name in ("products", "stores"):
        assert "delim = chr(59), header = true, encoding = 'windows-1252', all_varchar = true" in rows[name][2]
    assert rows["stores"][2].endswith("nullstr = 'NULL')")


def test_sipc_prices_reader_types_columns_and_reads_backslash_n_as_null(tmp_path: Path) -> None:
    sample = tmp_path / "precios.csv"
    sample.write_text(
        '"ID_PrecioDiario","Declaracion","Fecha","Fecha_anterior","Oferta","Precio","PrecioAnterior","Publico",'
        '"Establecimiento","Feria_id","Presentacion_Producto"\r\n'
        '200607334,2026-01-01 04:01:25,2026-01-01,"\\N",0,201,"\\N","\\N",699,"\\N",42\r\n'
        '200607335,2026-01-02 04:01:25,2026-01-02,2025-12-31,1,189.5,201,"Mayorista",700,7,42\r\n'
        '200607336,2026-01-03 04:01:25,2026-01-03,NA,0,99,NA,NA,2,NA,1\r\n',
        encoding="ascii",
    )
    con = duckdb.connect()
    sql = _local_sql("prices", sample)
    assert _described(con, sql) == FACADE_COLUMNS["prices"]

    rows = con.execute(
        "SELECT ID_PrecioDiario, Fecha, Fecha_anterior, Oferta, Precio, PrecioAnterior, Publico, Establecimiento, "
        f"Feria_id, Presentacion_Producto FROM ({sql}) ORDER BY 1"
    ).fetchall()
    assert [(r[0], r[1].isoformat(), r[2] and r[2].isoformat(), *r[3:]) for r in rows] == [
        (200607334, "2026-01-01", None, 0, 201.0, None, None, 699, None, 42),
        (200607335, "2026-01-02", "2025-12-31", 1, 189.5, 201.0, "Mayorista", 700, 7, 42),
        (200607336, "2026-01-03", None, 0, 99.0, None, None, 2, None, 1),
    ]


def test_sipc_products_reader_decodes_windows_1252_and_casts_the_id(tmp_path: Path) -> None:
    sample = tmp_path / "productos.csv"
    sample.write_bytes(
        (
            "id.producto;producto;marca;especificacion;nombre\r\n"
            "1;Aceite de girasol;Óptimo;Envase 900 cc;Aceite de girasol Óptimo Envase 900 cc\r\n"
            "4;Aceite de maíz;Delicia;Envase 900 cc;Aceite de maíz Delicia Envase 900 cc\r\n"
            "379;Bolígrafo;Bic;1 unidad;Bolígrafo 1 mm (azul) Bic - unidad\r\n"
        ).encode("windows-1252")
    )
    con = duckdb.connect()
    sql = _local_sql("products", sample)
    assert _described(con, sql) == FACADE_COLUMNS["products"]
    rows = con.execute(f"SELECT id_producto, producto, marca FROM ({sql}) ORDER BY 1").fetchall()
    assert rows == [(1, "Aceite de girasol", "Óptimo"), (4, "Aceite de maíz", "Delicia"), (379, "Bolígrafo", "Bic")]


def test_sipc_stores_reader_swaps_coordinates_trims_depto_and_nulls_junk(tmp_path: Path) -> None:
    sample = tmp_path / "establecimiento.csv"
    header = (
        "id.establecimientos;razon.social;nombre.sucursal;direccion;ccz;barrio;cajas;cadena;long;lat;ciudad;"
        "depto;id.depto;localidad;superficie (m2)"
    )
    sample.write_bytes(
        (
            header + "\r\n"
            # Upstream 'long' is the latitude and 'lat' the longitude, both comma-decimal.
            "2;Distren S.A.;Super Expres 6;Conciliación 3910;14;La Teja;3;Red Expres;-34,86483197;-56,22046689;"
            "Montevideo;Montevideo;1;1020;340\r\n"
            # Trailing space in depto, NULL area and ccz, dotted locality code, corrupt coordinates.
            "1029;Clon S.A.;El Clon - Plaza Italia;Av. Italia 2000;NULL;Buceo;6;El Clon;-5,61E+16;-3,49E+16;"
            "Montevideo;Montevideo ;1;1.020;NULL\r\n"
            # Positive longitude typo upstream is outside Uruguay and becomes NULL.
            "419;Ta-Ta S.A.;Ta - Ta Mercado Agrícola;José L. Terra 2220;3;Goes;10;Ta - Ta;34,8867458;-56,1850919;"
            "Montevideo;Montevideo;1;1020;1200\r\n"
        ).encode("windows-1252")
    )
    con = duckdb.connect()
    sql = _local_sql("stores", sample)
    assert _described(con, sql) == FACADE_COLUMNS["stores"]

    rows = con.execute(
        "SELECT id_establecimiento, nombre_sucursal, ccz, cadena, latitude, longitude, depto, id_depto, localidad, "
        f"superficie_m2 FROM ({sql}) ORDER BY 1"
    ).fetchall()
    assert rows == [
        (2, "Super Expres 6", 14, "Red Expres", -34.86483197, -56.22046689, "Montevideo", 1, 1020, 340),
        (419, "Ta - Ta Mercado Agrícola", 3, "Ta - Ta", None, -56.1850919, "Montevideo", 1, 1020, 1200),
        (1029, "El Clon - Plaza Italia", None, "El Clon", None, None, "Montevideo", 1, 1020, None),
    ]


def test_sipc_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == list(FACADE_COLUMNS[table_id])
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert FILES[table_id] in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_csv" not in odd_sql
        assert "encodings" not in odd_sql
        tail = lambda sql: sql[sql.index("WHERE") :]
        assert tail(direct_sql).count("\n") == tail(odd_sql).count("\n")
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]
    assert "INSTALL encodings; LOAD encodings;" not in _tables()["prices"]["validations"][0]["direct_sql"]
    for table_id in ("products", "stores"):
        assert "INSTALL encodings; LOAD encodings;" in _tables()[table_id]["validations"][0]["direct_sql"]


def test_sipc_warnings_cover_scan_size_coordinates_and_year_files() -> None:
    tables = _tables()
    prices = "\n".join(tables["prices"]["warnings"])
    assert "1.53 GB" in prices
    assert "Oferta = 0" in prices
    assert "replaces in place" in prices
    assert "2007-2022" in prices
    stores = "\n".join(tables["stores"]["warnings"])
    assert "swaps the coordinate headers" in stores
    assert "14 stores without a full coordinate pair" in stores
    assert "id_depto" in stores
    products = "\n".join(tables["products"]["warnings"])
    assert "windows-1252" in products
    assert any("Fecha" in item for item in tables["prices"]["ask_for"])
