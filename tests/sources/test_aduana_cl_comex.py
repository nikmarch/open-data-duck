from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "aduana_cl.comex"
NAMESPACE = "odd.aduana_cl.latest"
IMPORTS_BASE = "https://www.aduana.cl/aduana/site/docs/20181228/20181228102736/"
EXPORTS_BASE = "https://www.aduana.cl/aduana/site/docs/20241112/20241112153724/"
IMPORT_YEARS = ["x2002", "x2003", "x2004", "x2005", "x2006", "x2007", "x2008", "x2009", "x2020", "x2022", "x2023", "x2026"]
EXPORT_YEARS = IMPORT_YEARS[:-1] + ["x2024", "x2026"]
IMPORTS_COLUMNS = [
    "periodo", "mes", "cod_aduana_tramitacion", "cod_tipo_operacion", "cod_pais_origen",
    "cod_pais_adquisicion", "cod_regimen_importacion", "cod_puerto_embarque", "cod_puerto_desembarque",
    "cod_via_transporte", "cl_compra", "item_sa", "cif_us", "ad_valorem_us", "moneda",
    "cantidad_mercancia", "cod_unidad_medida", "tpo_carga",
]
EXPORTS_COLUMNS = [
    "periodo", "mes", "cod_aduana_tramitacion", "cod_tipo_operacion", "cod_region_origen",
    "cod_via_transporte", "cod_puerto_embarque", "cod_puerto_desembarque", "cod_pais_destino",
    "cod_modalidad_venta", "moneda", "clausula_venta", "cod_tipo_carga", "item_sa", "fob_us_dusleg",
    "fobus_ajustado_ivv", "peso_bruto_kg", "cantidad_mercancia", "cod_unidad_medida",
]
COLUMNS = {"imports": IMPORTS_COLUMNS, "exports": EXPORTS_COLUMNS}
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


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_aduana_cl_is_a_cc_by_zipfs_source_defaulting_to_2023() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Servicio Nacional de Aduanas de Chile")
    assert source["license_url"] == "http://www.opendefinition.org/licenses/cc-by"
    assert source["attribution"].startswith("Fuente: Servicio Nacional de Aduanas de Chile")
    assert "CC BY" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'x2023' AS release;"
    assert source["release"]["latest"]["source_release"] == "2023"
    assert source["release"]["pinned"] == {"duckdb_setting": "aduana_cl_year", "example": "x2026"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["imports", "exports"]


def test_aduana_cl_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql tokenizes on non-alphanumeric characters:
    # no blocked token may appear anywhere, URLs and aliases included.
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    assert "{release}" in discover_sql

    rows = _discovery_rows("x2023")
    assert list(rows) == ["imports", "exports"]
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert path.startswith("SELECT " + ", ".join(COLUMNS[name]) + " FROM read_csv('zip://")
        assert "delim = chr(59), header = true, encoding = 'latin-1', decimal_separator = ','" in path
        assert "'item_sa': 'VARCHAR'" in path
    assert f"zip://{IMPORTS_BASE}ingresos_dic_2023.zip/Ingresos_DIC_2023.csv" in rows["imports"][2]
    assert f"zip://{EXPORTS_BASE}salidas_dic_2023.zip/Salidas_dic_2023.csv" in rows["exports"][2]


def test_aduana_cl_releases_map_to_readable_years_only() -> None:
    for release in sorted(set(IMPORT_YEARS) | set(EXPORT_YEARS)):
        rows = _discovery_rows(release)
        expected = [name for name, years in (("imports", IMPORT_YEARS), ("exports", EXPORT_YEARS)) if release in years]
        assert list(rows) == expected, release
        for name, (_, _, path) in rows.items():
            base = IMPORTS_BASE if name == "imports" else EXPORTS_BASE
            assert base in path
            assert ".rar" not in path
            file_part = path.split(base, 1)[1].split("'", 1)[0]
            if ".zip/" in file_part:
                assert f"read_csv('zip://{base}" in path
            else:
                assert file_part.endswith(".csv") and f"read_csv('{base}{file_part}'" in path

    # Plain CSV years (no zipfs prefix) and the exports-only 2024.
    assert f"read_csv('{IMPORTS_BASE}ingresos_julio2026.csv'" in _discovery_rows("x2026")["imports"][2]
    assert f"read_csv('{EXPORTS_BASE}salidas_2024.csv'" in _discovery_rows("x2024")["exports"][2]
    assert "imports" not in _discovery_rows("x2024")
    # RAR-only and unknown years yield no tables instead of a 404.
    for release in ("x2010", "x2019", "x2021", "x2025", "x1999", "2023"):
        assert _discovery_rows(release) == {}


def test_aduana_cl_2020_exports_restore_the_common_column_order() -> None:
    path_2020 = _discovery_rows("x2020")["exports"][2]
    path_2023 = _discovery_rows("x2023")["exports"][2]
    select_2020 = path_2020.split(" FROM read_csv(", 1)[0]
    assert select_2020 == path_2023.split(" FROM read_csv(", 1)[0]
    # Positional `columns` follow the 2020 header: cargo type before the code,
    # currency and clause last, adjusted FOB (FOB_US_IVV) renamed.
    assert path_2020.endswith(
        "'cod_unidad_medida': 'INTEGER', 'moneda': 'INTEGER', 'clausula_venta': 'INTEGER'})"
    )
    assert "'cod_modalidad_venta': 'INTEGER', 'cod_tipo_carga': 'VARCHAR', 'item_sa': 'VARCHAR'" in path_2020
    assert path_2023.endswith("'cantidad_mercancia': 'DECIMAL(18,4)', 'cod_unidad_medida': 'INTEGER'})")


def _write_latin1(path: Path, header: str, rows: list[str]) -> None:
    path.write_bytes(("\r\n".join([header, *rows]) + "\r\n").encode("latin-1"))


def test_aduana_cl_imports_facade_parses_latin1_decimal_commas_and_accented_header(tmp_path: Path) -> None:
    sample = tmp_path / "Ingresos_DIC_2023.csv"
    _write_latin1(
        sample,
        '"PERIODO";"MES";"COD_ADUANA_TRAMITACION";"COD_TIPO_OPERACION";"COD_PAIS_ORIGEN";"COD_PAIS_ADQUISICION";'
        '"COD_REGIMEN_IMPORTACION";"COD_PUERTO_EMBARQUE";"COD_PUERTO_DESEMBARQUE";"COD_VIA_TRANSPORTE";"CL_COMPRA";'
        '"ITEM_SA";"CIF_US";"AD_VALOREM_US";"MONEDA";"CANTIDAD_MERCANCÍA";"COD_UNIDAD_MEDIDA";"TPO_CARGA"',
        [
            '2023;3;48;151;336;336;1;180;992;4;1;"87032391";38215034,84;0;13;1250,5;6;"R"',
            '2023;7;48;122;225;225;1;141;992;11;0;"02013000";5253,83;315,22;0;47;6;',
        ],
    )
    path = _discovery_rows("x2023")["imports"][2]
    local_sql = path.replace(f"zip://{IMPORTS_BASE}ingresos_dic_2023.zip/Ingresos_DIC_2023.csv", sample.as_posix())
    result = duckdb.connect().execute(local_sql)

    assert [column[0] for column in result.description] == IMPORTS_COLUMNS
    assert [tuple(str(v) for v in row) for row in result.fetchall()] == [
        ("2023", "3", "48", "151", "336", "336", "1", "180", "992", "4", "1", "87032391",
         "38215034.84", "0.00", "13", "1250.5000", "6", "R"),
        ("2023", "7", "48", "122", "225", "225", "1", "141", "992", "11", "0", "02013000",
         "5253.83", "315.22", "0", "47.0000", "6", "None"),
    ]


def test_aduana_cl_2020_exports_facade_reorders_columns(tmp_path: Path) -> None:
    sample = tmp_path / "salidas_2020.csv"
    _write_latin1(
        sample,
        '"PERIODO";"MES";"COD_ADUANA_TRAMITACION";"COD_TIPO_OPERACION";"COD_REGION_ORIGEN";"COD_VIA_TRANSPORTE";'
        '"COD_PUERTO_EMBARQUE";"COD_PUERTO_DESEMBARQUE";"COD_PAIS_DESTINO";"COD_MODALIDAD_VENTA";"COD_TIPO_CARGA";'
        '"ITEM_SA";"FOB_US_DUSLEG";"FOB_US_IVV";"PESO_BRUTO_KG";"CANTIDAD_MERCANCIA";"COD_UNIDAD_MEDIDA";"MONEDA";'
        '"CLAUSULA_VENTA"',
        ['2020;1;3;200;1;1;901;252;219;1;"R";"31025000";119626,14;119626,14;294432;288000;6;13;1'],
    )
    path = _discovery_rows("x2020")["exports"][2]
    local_sql = path.replace(
        f"zip://{EXPORTS_BASE}salidas_2020_datosagregados_diciembre2020.zip/salidas_2020_datosagregados_diciembre2020.csv",
        sample.as_posix(),
    )
    result = duckdb.connect().execute(local_sql)

    assert [column[0] for column in result.description] == EXPORTS_COLUMNS
    assert [tuple(str(v) for v in row) for row in result.fetchall()] == [
        ("2020", "1", "3", "200", "1", "1", "901", "252", "219", "1", "13", "1", "R", "31025000",
         "119626.14", "119626.14", "294432.0000", "288000.0000", "6"),
    ]


def test_aduana_cl_tables_have_matching_2023_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == f"odd.aduana_cl.x2023.{table_id}"
        assert validation["release"] == "x2023"
        assert validation["source_release"] == "2023"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;\nINSTALL zipfs FROM community; LOAD zipfs;\n")
        assert "encoding = 'latin-1', decimal_separator = ','" in direct_sql
        assert f"FROM odd.aduana_cl.x2023.{table_id}\n" in odd_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            match = re.search(r"\nWHERE ", sql)
            assert match is not None
            return select + sql[match.start() :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)

    imports = _tables()["imports"]["validations"][0]["direct_sql"]
    assert f"zip://{IMPORTS_BASE}ingresos_dic_2023.zip/Ingresos_DIC_2023.csv" in imports
    assert "cod_tipo_operacion IN (101, 102, 103, 104, 105, 113, 115, 116, 119, 120, 121, 122, 123, 129, 130, 134, 142, 151, 152, 165, 171, 179, 180)" in imports
    exports = _tables()["exports"]["validations"][0]["direct_sql"]
    assert f"zip://{EXPORTS_BASE}salidas_dic_2023.zip/Salidas_dic_2023.csv" in exports
    assert "item_sa = '74031100'" in exports


def test_aduana_cl_warnings_cover_customs_trade_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "not reconciled official trade statistics" in warnings
        assert "kept as VARCHAR" in warnings
        assert "cod_unidad_medida" in warnings
        assert "integer customs codes, not ISO" in warnings
        assert "encoding = 'latin-1'" in warnings
        assert "SET VARIABLE aduana_cl_year" in warnings
        assert "RAR" in warnings
        assert "re-pins the file name on refresh" in warnings
        assert "zipfs availability" in warnings
        assert "odepa.comex" in warnings
        assert "cepii.baci" in warnings
        ask_for = "\n".join(table["ask_for"])
        assert "x2023 by default" in ask_for
    imports = "\n".join(tables["imports"]["warnings"])
    assert "101, 102, 103, 104, 105, 113, 115, 116, 119, 120, 121, 122, 123, 129, 130, 134, 142, 151, 152, 165, 171, 179, 180" in imports
    assert "x2024 has exports only" in imports
    exports = "\n".join(tables["exports"]["warnings"])
    assert "cod_tipo_operacion = 200" in exports
    assert "fob_us_dusleg" in exports and "fobus_ajustado_ivv" in exports
    assert "salidas2025.rar" in exports
