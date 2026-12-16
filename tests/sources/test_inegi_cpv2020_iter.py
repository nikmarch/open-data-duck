from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "inegi.cpv2020.iter"
TABLE_REF = "odd.inegi.x2020.cpv_iter"
ZIP_URL = "https://www.inegi.org.mx/contenidos/programas/ccpv/2020/datosabiertos/iter/iter_00_cpv2020_csv.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/iter_00_cpv2020/conjunto_de_datos/conjunto_de_datos_iter_00CSV20.csv"
SELECTED_COLUMNS = "ENTIDAD, NOM_ENT, MUN, NOM_MUN, LOC, POBTOT, POBFEM, POBMAS, VIVTOT"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_inegi_iter_is_a_zipfs_census_source_in_the_x2020_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://www.inegi.org.mx/inegi/terminos.html"
    assert "Fuente: INEGI. Censo de Población y Vivienda 2020" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-zip-member", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == "odd.inegi.x2020"
    assert [table["id"] for table in source["tables"]] == ["cpv_iter"]


def test_inegi_iter_validation_pair_matches_direct_zip_read_and_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2020"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["ENTIDAD"]
    assert validation["limit"] == 5
    assert f"read_csv('{MEMBER_PATH}', all_varchar = true)" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert "WHERE MUN = '000' AND LOC = '0000'" in sql
        assert "ORDER BY ENTIDAD" in sql
        assert "LIMIT 5;" in sql


def test_inegi_iter_hints_cover_geography_keys_and_caveats() -> None:
    [table] = _source()["tables"]
    for column in ("ENTIDAD", "MUN", "LOC", "LONGITUD", "LATITUD", "POBTOT", "VIVTOT"):
        assert column in table["columns_hint"]
    warnings = "\n".join(table["warnings"])
    assert "double-count" in warnings
    assert "'*'" in warnings and "'N/D'" in warnings and "TRY_CAST" in warnings
    assert "degree-minute-second" in warnings
    assert "zipfs" in warnings


def test_inegi_iter_discovery_sql_is_safe_and_reader_options_parse() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert "'cpv_iter' AS name" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{MEMBER_PATH}' AS path" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    assert json.loads(discover_sql[start:end]) == {"header": True, "all_varchar": True}
