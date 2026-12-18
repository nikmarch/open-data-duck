from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "douane.regional"
NAMESPACE = "odd.douane_regional.x2025"
BASE_URL = "https://www.douane.gouv.fr/sites/default/files/2026-12/08/202610-"
PATHS = {
    "regional_exports": f"zip://{BASE_URL}Regional-2025-export.zip/Regional-2025-export/Region_2025_Export.txt",
    "regional_imports": f"zip://{BASE_URL}Regional-2025-import.zip/Regional-2025-import/Region_2025_Import.txt",
}
FLUX = {"regional_exports": "E", "regional_imports": "I"}
COLUMNS = {
    "flux": "VARCHAR",
    "trimestre": "INTEGER",
    "annee": "INTEGER",
    "departement": "VARCHAR",
    "region": "VARCHAR",
    "a129": "VARCHAR",
    "cpf4": "VARCHAR",
    "pays": "VARCHAR",
    "valeur_eur": "BIGINT",
    "masse_kg": "BIGINT",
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


def test_douane_regional_is_a_licence_ouverte_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Direction générale des douanes et droits indirects (DGDDI)")
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence"
    assert "DSECE" in source["attribution"]
    assert "Licence Ouverte 2.0" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["source_release"] == "202610"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PATHS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_douane_regional_discovery_is_safe_and_pins_column_types() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char
    # and rejects "export"/"import" and any semicolon, even inside literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(PATHS)
    for table_id, path in PATHS.items():
        assert rows[table_id][1:4] == ("read_csv", path, None)
        options = json.loads(rows[table_id][4])
        assert options == {"delim": ";", "header": False, "columns": COLUMNS}


def test_douane_regional_reader_keeps_codes_as_text(tmp_path: Path) -> None:
    sample = tmp_path / "Region_2025_Import.txt"
    sample.write_bytes(
        b"I;4;2025;00;NA;C14Z;1413;CN;742;1\r\n"
        b"I;4;2025;01;18;A01Z;0111;BE;210205;215606\r\n"
        b"I;1;2025;9A;9A;C11Z;1102;QU;45;11\r\n"
    )
    options = json.loads(_discovery_rows()["regional_imports"][4])
    columns = ", ".join(f"'{name}': '{kind}'" for name, kind in options["columns"].items())
    result = duckdb.connect().execute(
        f"SELECT departement, region, cpf4, pays, valeur_eur FROM read_csv('{sample}', "
        f"delim = ';', header = false, columns = {{{columns}}})"
    ).fetchall()

    assert result == [
        ("00", "NA", "1413", "CN", 742),
        ("01", "18", "0111", "BE", 210205),
        ("9A", "9A", "1102", "QU", 45),
    ]


def test_douane_regional_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == list(COLUMNS)
        assert f"'{FLUX[table_id]}'" in table["columns_hint"]["flux"]
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "x2025"
        assert validation["source_release"] == "202610"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert f"'{PATHS[table_id]}'," in direct_sql
        assert "delim = ';', header = false" in direct_sql
        for column, column_type in COLUMNS.items():
            assert f"'{column}': '{column_type}'" in direct_sql
        assert "zipfs" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql

        # Both sides must select, filter, order and limit identically.
        def tail(sql: str) -> str:
            select = sql[sql.index("SELECT") : sql.index("\n", sql.index("SELECT"))]
            where = sql[sql.index("WHERE") :]
            return select + "\n" + where

        assert tail(direct_sql) == tail(odd_sql)


def test_douane_regional_warnings_cover_trade_pitfalls() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "community zipfs" in warnings
        assert "pinned to VARCHAR" in warnings
        assert "brutes de collecte" in warnings
        assert "EMEBI" in warnings
        assert "202610-" in warnings
        assert "Libelle_PAYS.txt" in warnings
        assert "eurostat.comext" in warnings
