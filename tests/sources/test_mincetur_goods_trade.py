from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mincetur.goods_trade"
NAMESPACE = "odd.mincetur.latest"
BASE_URL = "https://datosabiertos.mincetur.gob.pe/DGIECE/Comercio_exterior_bienes_"
COLUMNS = [
    "cut_off_date", "flow", "year", "month", "subpartida", "description", "sector", "export_type",
    "partner_code", "partner", "continent", "bloc_1", "bloc_2", "usd_millions", "tonnes", "cuode",
    "transport_code", "transport_mode",
]
UPSTREAM_COLUMNS = [
    "FECHA_CORTE", "FLUJO_COMERCIAL", "ANIO", "MES", "SUBPARTIDA", "DESCRIPCION", "SECTOR", "TIPO",
    "CODIGO_PAIS", "DESTINO_ORIGEN", "CONTINENTE", "BLOQUE_1", "BLOQUE_2", "USD_MILLONES", "TM", "CUODE",
    "CODIGO_VIA", "VIA_TRANSPORTE",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows(release: str) -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _path(year: int) -> str:
    ((name, reader, path, layer, options),) = _discovery_rows(f"y{year}")
    assert (name, reader, layer, options) == ("goods_trade", "sql", None, None)
    return path


def _tokens(sql: str) -> set[str]:
    # Native ValidateSourceControlledSql splits on every non-alphanumeric/underscore char.
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _after_from(sql: str) -> str:
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_mincetur_goods_trade_is_a_keyless_odc_by_xlsx_source_with_yearly_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministerio de Comercio Exterior y Turismo (MINCETUR)")
    assert source["license_url"].startswith("https://www.datosabiertos.gob.pe/dataset/comercio-exterior-de-bienes")
    assert "ODC-BY 1.0" in source["attribution"]
    assert "FECHA_CORTE" in source["attribution"]
    assert "Namibia" in source["attribution"]  # modifications are declared
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert "auth" not in source

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'y2024' AS release;"
    assert release["latest"]["url"] == f"{BASE_URL}2024.xlsx"
    assert release["latest"]["source_release"] == "2024"
    assert release["pinned"] == {"duckdb_setting": "mincetur_year", "example": "y2023"}


def test_mincetur_goods_trade_discovery_sql_is_safe_and_maps_each_year_to_its_file() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not _tokens(discover_sql) & BLOCKED_TOKENS

    for year in range(2019, 2025):
        path = _path(year)
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert len(duckdb.connect().extract_statements(path)) == 1
        assert path.endswith(f"FROM read_xlsx('{BASE_URL}{year}.xlsx', all_varchar = true)")

    # Unpublished years (2018 and 2025 are 404) and malformed ids yield a NULL
    # path so the facade reports "no table" instead of a 404.
    for release in ("y2018", "latest", "2024", "x2024", "y20244"):
        assert all(row[2] is None for row in _discovery_rows(release))


def test_mincetur_goods_trade_facade_casts_comma_decimals_and_restores_namibia() -> None:
    # all_varchar = true: every upstream column arrives as VARCHAR; Namibia's
    # ISO code 'NA' is an empty cell upstream and comes back as NULL.
    fixture = (
        f"(SELECT {', '.join(f'CAST({c} AS VARCHAR) AS {c}' for c in UPSTREAM_COLUMNS)} FROM (VALUES "
        "('20260512', 'EXPORTACION', '2024', '1', '0806100000', 'UVAS FRESCAS', 'AGROPECUARIO', 'NO TRADICIONAL', "
        "'US', 'ESTADOS UNIDOS', 'AMÉRICA', 'APEC', '-', '174,2595448', '51326,67646', 'I. BIENES DE CONSUMO', '1', 'MARÍTIMO'), "
        "('20260512', 'EXPORTACION', '2024', '4', '0303540000', 'CABALLAS', 'PESQUERO', 'NO TRADICIONAL', "
        "NULL, 'NAMIBIA', 'ÁFRICA', '-', '-', '0,030186', '27', 'I. BIENES DE CONSUMO', '1', 'MARÍTIMO'), "
        "('20260512', 'IMPORTACION', '2024', '12', '0101210000', 'REPRODUCTORES', 'AGROPECUARIO', 'NO TRADICIONAL', "
        "NULL, 'OTRO', NULL, '-', '-', '0', '0,5', 'III. BIENES DE CAPITAL Y MATERIALES DE CONSTRUCCION', '99', 'OTROS')) "
        f"AS t({', '.join(UPSTREAM_COLUMNS)}))"
    )
    path = _path(2024)
    read_xlsx = f"read_xlsx('{BASE_URL}2024.xlsx', all_varchar = true)"
    relation = duckdb.connect().sql(path.replace(read_xlsx, fixture))
    assert relation.columns == COLUMNS
    assert [str(t) for t in relation.types] == [
        "DATE", "VARCHAR", "INTEGER", "INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR",
        "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "DOUBLE", "DOUBLE", "VARCHAR",
        "INTEGER", "VARCHAR",
    ]
    grapes, mackerel, other = relation.order("month").fetchall()
    assert str(grapes[0]) == "2026-05-12"
    assert grapes[2:5] == (2024, 1, "0806100000")
    assert grapes[13:15] == (174.2595448, 51326.67646)
    assert grapes[16] == 1
    assert mackerel[8:10] == ("NA", "NAMIBIA")
    assert mackerel[13] == 0.030186
    assert other[8] is None  # only Namibia is restored
    assert other[13:15] == (0.0, 0.5)
    assert other[16] == 99


def test_mincetur_goods_trade_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["id"] == "goods_trade"
    assert table["ref"] == f"{NAMESPACE}.goods_trade"
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == COLUMNS

    (validation,) = table["validations"]
    assert validation["id"] == "odd.mincetur.y2024.goods_trade"
    assert validation["release"] == "y2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert validation["order_by"] == ["usd_millions DESC", "partner_code", "transport_mode"]
    direct, odd = validation["direct_sql"], validation["odd_sql"]
    assert f"read_xlsx('{BASE_URL}2024.xlsx', all_varchar = true)" in direct
    assert "INSTALL excel;" in direct
    assert "FROM odd.mincetur.y2024.goods_trade\n" in odd
    assert "read_" not in odd
    assert _source()["discovery"]["force_download"] is True
    assert "SET force_download = true;" in direct
    assert "force_download" not in odd
    for sql in (direct, odd):
        assert "ORDER BY usd_millions DESC, partner_code, transport_mode\n" in sql
        assert "LIMIT 5;" in sql
    assert _after_from(direct) == _after_from(odd).replace(
        "flow = 'EXPORTACION' AND month = 1 AND subpartida = '0806100000'",
        "FLUJO_COMERCIAL = 'EXPORTACION' AND MES = '1' AND SUBPARTIDA = '0806100000'",
    )


def test_mincetur_goods_trade_hints_and_warnings_cover_pitfalls() -> None:
    (table,) = _source()["tables"]
    hints = table["columns_hint"]
    assert "leading zeros" in hints["subpartida"]
    assert "MILLIONS" in hints["usd_millions"]
    assert "'1B'" in hints["partner_code"] and "'NA'" in hints["partner_code"]

    warnings = "\n".join(table["warnings"])
    assert "force_download" not in warnings
    assert "SET VARIABLE mincetur_year = 'y2023'" in warnings
    assert "odd.mincetur.y2023.goods_trade" in warnings
    assert "MILLIONS of US dollars" in warnings
    assert "SUM over transport_code" in warnings
    assert "ZONAS FRANCAS" in warnings
    assert "BCRP" in warnings
    assert "HTTP 418" in warnings
    assert "cepii.baci" in warnings and "indec.comex" in warnings
    assert any("y2024 is the default" in item for item in table["ask_for"])
