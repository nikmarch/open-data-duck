from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "sedatu.sniiv"
NAMESPACE = "odd.sedatu.latest"
RESOLVER = "https://sniiv.sedatu.gob.mx/api/ReporteAPI/GetDocumentoAnio/"
TIPOS = {"housing_finance": 2, "bank_mortgages": 7, "conavi_subsidies": 1}
GEO = ["year", "month", "cve_ent", "entidad", "cve_mun", "municipio", "cvegeo"]
BORROWER = ["sexo", "edad_rango", "ingresos_rango", "vivienda_valor"]
COLUMNS = {
    "housing_finance": [*GEO, "organismo", "modalidad", "destino", "tipo", *BORROWER, "acciones", "monto"],
    "bank_mortgages": [
        *GEO, "modalidad", "linea_credito", "esquema", "intermediario_financiero", *BORROWER,
        "poblacion_indigena", "zona", "monto", "acciones",
    ],
    "conavi_subsidies": [*GEO, "modalidad", "destino", *BORROWER, "acciones", "monto"],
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


def _discover_sql(release: str) -> str:
    return _source()["discovery"]["discover_sql"].replace("{release}", release).rstrip().rstrip(";")


def _resolver_sql(release: str, tmp_path: Path) -> str:
    """Point the resolver URLs at local JSON files that name placeholder CSV URLs."""
    root = tmp_path / "GetDocumentoAnio"
    for year in ("2025", release[1:]):
        for name, tipo in TIPOS.items():
            folder = root / str(tipo) / year
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "1").write_text(f'{{"documento": "https://example.invalid/{name}_{year}.csv?a=true"}}')
    return _discover_sql(release).replace(RESOLVER, f"{root}/")


def test_sedatu_sniiv_is_a_keyless_cc_by_csv_source_with_yearly_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "datos.gob.mx/dataset/financiamientos_subsidios_vivienda" in source["attribution"]
    assert source["authority"].startswith("Secretaría de Desarrollo Agrario, Territorial y Urbano (SEDATU)")
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'x2026' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "sedatu_sniiv_year", "example": "x2025"}
    assert list(_tables()) == list(TIPOS)


def test_sedatu_sniiv_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    # The node id in each CSV URL changes when SEDATU replaces a file; never pin it.
    assert "alfresco" not in discover_sql
    assert RESOLVER in discover_sql
    # The repodatos.atdt.gob.mx mirror answers 403 to automated reads.
    assert "repodatos" not in discover_sql


def test_sedatu_sniiv_discovery_names_only_files_that_exist(tmp_path: Path) -> None:
    con = duckdb.connect()

    def names(release: str) -> list[str]:
        return [row[0] for row in con.execute(_resolver_sql(release, tmp_path)).fetchall()]

    # CNBV bank files start in 2016; the resolver answers 204 before that, so it is not asked.
    assert names("x2013") == ["conavi_subsidies", "housing_finance"]
    assert names("x2015") == ["conavi_subsidies", "housing_finance"]
    assert names("x2016") == ["bank_mortgages", "conavi_subsidies", "housing_finance"]
    assert names("x2026") == ["bank_mortgages", "conavi_subsidies", "housing_finance"]
    # Unknown releases yield no table instead of an HTTP error.
    for release in ["x2012", "x2027", "latest", "2025"]:
        assert names(release) == []


def test_sedatu_sniiv_reader_normalises_codes_and_types(tmp_path: Path) -> None:
    con = duckdb.connect()
    rows = {row[0]: row for row in con.execute(_resolver_sql("x2025", tmp_path)).fetchall()}
    assert list(rows) == ["bank_mortgages", "conavi_subsidies", "housing_finance"]

    files = {
        # Mixed padding, an unallocated row, a quoted comma in a name, DOUBLE-text counts, Latin-1.
        "housing_finance": (
            "año,mes,cve_ent,entidad,cve_mun,municipio,organismo,modalidad,destino,tipo,sexo,"
            "edad_rango,ingresos_rango,vivienda_valor,acciones,monto\r\n"
            "2025,3,01,Aguascalientes,1,Aguascalientes,1,2,3,2,1,2,6,6,1.0,1475418.03\r\n"
            "2025,3,01,Aguascalientes,001,Aguascalientes,4,1,2,1,2,1,1,,3.0,0.0\r\n"
            "2025,1,,No distribuido,,No distribuido,4,2,1,1,,,,,0.0,0.0\r\n"
            '2025,2,30,Veracruz de Ignacio de la Llave,028,"Boca del Río, Ver.",3,1,2,1,2,2,3,3,2.0,1500000.50\r\n'
        ),
        # 2016 style: unpadded codes and bank id, empty scheme/sex/age.
        "bank_mortgages": (
            "año,mes,cve_ent,entidad,cve_mun,municipio,modalidad,linea_credito,esquema,"
            "intermediario_financiero,sexo,edad_rango,ingresos_rango,vivienda_valor,poblacion_indigena,zona,monto,acciones\r\n"
            "2016,1,1,Aguascalientes,1,Aguascalientes,1,3,,40014,,,5,5,3,1,970100,1\r\n"
            '2022,1,"09",Ciudad de México,"015",Cuauhtémoc,1,4,7,"040012",2,2,6,5,"3","1",2847200,1\r\n'
        ),
        # 2013 style: the municipality column is spelled 'minicipio'.
        "conavi_subsidies": (
            "año,mes,cve_ent,entidad,cve_mun,minicipio,modalidad,destino,sexo,edad_rango,"
            "ingresos_rango,vivienda_valor,acciones,monto\r\n"
            "2013,1,1,Aguascalientes,1,Aguascalientes,1,2,1,1,1,1,8,349167.53\r\n"
        ),
    }
    results = {}
    for name, text in files.items():
        csv = tmp_path / f"{name}.csv"
        csv.write_bytes(text.encode("latin-1"))
        path = rows[name][2]
        assert rows[name][1] == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert "encoding = 'latin-1', header = true, delim = ',', quote = '\"'" in path
        assert len(duckdb.extract_statements(path)) == 1
        sql = path.replace(f"https://example.invalid/{name}_2025.csv?a=true", str(csv))
        assert [d[0] for d in con.execute(f"DESCRIBE {sql}").fetchall()] == COLUMNS[name]
        results[name] = con.execute(sql).fetchall()

    hf = results["housing_finance"]
    assert [(r[2], r[4], r[6], r[7], r[15], r[16]) for r in hf] == [
        ("01", "001", "01001", 1, 1, Decimal("1475418.03")),
        ("01", "001", "01001", 4, 3, Decimal("0.00")),
        (None, None, None, 4, 0, Decimal("0.00")),
        ("30", "028", "30028", 3, 2, Decimal("1500000.50")),
    ]
    assert hf[3][5] == "Boca del Río, Ver."
    assert hf[1][14] is None  # empty vivienda_valor is NULL, not 0

    bank = results["bank_mortgages"]
    assert [(r[6], r[9], r[10], r[11], r[17], r[18]) for r in bank] == [
        ("01001", None, "040014", None, Decimal("970100.00"), 1),
        ("09015", 7, "040012", 2, Decimal("2847200.00"), 1),
    ]
    assert bank[1][5] == "Cuauhtémoc"

    (subsidy,) = results["conavi_subsidies"]
    assert subsidy[:7] == (2013, 1, "01", "Aguascalientes", "001", "Aguascalientes", "01001")
    assert subsidy[-2:] == (8, Decimal("349167.53"))

    types = con.execute(
        "SELECT typeof(year), typeof(cvegeo), typeof(organismo), typeof(acciones), typeof(monto) "
        f"FROM ({rows['housing_finance'][2].replace('https://example.invalid/housing_finance_2025.csv?a=true', str(tmp_path / 'housing_finance.csv'))}) LIMIT 1"
    ).fetchone()
    assert types == ("INTEGER", "VARCHAR", "INTEGER", "BIGINT", "DECIMAL(18,2)")


def test_sedatu_sniiv_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert set(table["columns_hint"]) == set(COLUMNS[table_id])
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        ref = f"odd.sedatu.x2025.{table_id}"
        assert validation["id"] == ref
        assert validation["release"] == "x2025"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert f"{RESOLVER}{TIPOS[table_id]}/2025/1" in validation["direct_sql"]
        assert "encoding = 'latin-1'" in validation["direct_sql"]


def test_sedatu_sniiv_warnings_cover_padding_overlap_and_download_size() -> None:
    tables = _tables()
    housing = "\n".join(tables["housing_finance"]["warnings"])
    assert "No distribuido" in housing
    assert "'1' and padded '001'" in housing
    assert "SHF" in housing
    assert "never union" in housing
    assert "x2026" in housing
    bank = "\n".join(tables["bank_mortgages"]["warnings"])
    assert "organismo 2" in bank
    assert "2 = used home, 3 = improvements" in bank
    assert "organismo 5" in "\n".join(tables["conavi_subsidies"]["warnings"])
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "download" in warnings or "floats" in warnings
        assert "floats" in warnings
