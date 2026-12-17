from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "inegi.bcmm"
NAMESPACE = "odd.inegi_bcmm.x2025"
BASE_URL = "zip://https://www.inegi.org.mx/contenidos/programas/comext/datosabiertos/"
MEMBERS = {
    "tariff_country_annual": (
        f"{BASE_URL}conjunto_de_datos_bcmm_anual_csv.zip/conjunto_de_datos/bcmm_anual_tr_cifra_2025.csv"
    ),
    "country_goods_type_monthly": (
        f"{BASE_URL}conjunto_de_datos_bcmm_mensual_paises_bien_csv.zip/"
        "conjunto_de_datos/bcmm_paises_bien_mensual_tr_cifra_*.csv"
    ),
    "countries": f"{BASE_URL}conjunto_de_datos_bcmm_mensual_paises_bien_csv.zip/catalogos/tc_pais.csv",
}
COLUMNS = {
    "tariff_country_annual": [
        "tipo", "anio", "tarifa", "umed", "pais_o_d", "cantidad", "val_mxn", "val_usd", "estatus_cifra", "estatus",
    ],
    "country_goods_type_monthly": [
        "anio", "mes", "tipo", "tipo_bien", "clave_continente", "clave_region", "pais_o_d",
        "val_usd_thousands", "estatus_cifra", "estatus",
    ],
    "countries": ["pais_o_d", "pais_inegi"],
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


def test_inegi_bcmm_is_a_free_use_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Instituto Nacional de Estadística y Geografía (INEGI)")
    assert "MEX-INEGI.EEC6.03-BCMM-2025" in source["authority"]
    assert source["license_url"] == "https://www.inegi.org.mx/inegi/terminos.html"
    assert source["attribution"].startswith("Fuente: INEGI con base en SAT, SE, BANXICO, INEGI.")
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["source_release"] == "2025"
    # Only the conjunto_de_datos_* ZIP names are real; bcmm_anual_csv.zip is an HTML 404 page.
    assert "/conjunto_de_datos_bcmm_anual_csv.zip" in source["release"]["latest"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_inegi_bcmm_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert f"read_csv('{MEMBERS[name]}', header = true, all_varchar = true)" in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    # Tariff codes keep their leading zeros; the monthly value column names its unit.
    assert "TARIFA AS tarifa" in rows["tariff_country_annual"][2]
    assert "CAST(VAL_USD AS BIGINT) AS val_usd," in rows["tariff_country_annual"][2]
    assert "CAST(VAL_USD AS BIGINT) AS val_usd_thousands" in rows["country_goods_type_monthly"][2]


def test_inegi_bcmm_facade_shapes_raw_rows() -> None:
    path = _discovery_rows()["tariff_country_annual"][2]
    # Swap the remote read_csv (always the last clause) for raw all-VARCHAR source rows.
    sample = (
        "(VALUES ('Exportaciones', '2025', '0804', NULL, NULL, NULL, '6913372696', '344751113', "
        "'Disponible', 'Cifras Ajustadas.'), "
        "('Exportaciones', '2025', '0804', NULL, 'AUT', NULL, NULL, NULL, 'Confidencial', 'Cifras Ajustadas.')) "
        "AS t(TIPO, ANIO, TARIFA, UMED, PAIS_O_D, CANTIDAD, VAL_MNX, VAL_USD, ESTATUS_CIFRA, ESTATUS)"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    result = con.execute(local_sql).fetchall()

    assert [d[0] for d in con.description] == COLUMNS["tariff_country_annual"]
    assert result == [
        ("Exportaciones", 2025, "0804", None, None, None, 6913372696, 344751113, "Disponible", "Cifras Ajustadas."),
        ("Exportaciones", 2025, "0804", None, "AUT", None, None, None, "Confidencial", "Cifras Ajustadas."),
    ]


def test_inegi_bcmm_tables_have_matching_validation_pairs() -> None:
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

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "zipfs" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        # The control query wraps exactly the facade SQL.
        assert f"FROM ({rows[table_id][2]})\n" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            where = sql.index("\nWHERE ")
            return select + sql[where:]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)


def test_inegi_bcmm_warnings_cover_trade_pitfalls() -> None:
    tables = _tables()
    annual = "\n".join(tables["tariff_country_annual"]["warnings"])
    assert "community zipfs" in annual
    assert "length(tarifa)" in annual
    assert "world totals" in annual
    assert "Confidencial" in annual
    assert "Never sum cantidad" in annual
    assert "TIGIE" in annual
    assert "cepii.baci" in annual
    monthly = "\n".join(tables["country_goods_type_monthly"]["warnings"])
    assert "THOUSANDS" in monthly
    assert "geography level" in monthly
    assert "census.foreign-trade" in monthly
