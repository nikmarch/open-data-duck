from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "indec.comex"
NAMESPACE = "odd.indec_comex.x2025"
BASE_URL = "zip://https://comex.indec.gob.ar/files/zips/"
MEMBERS = {
    "exports_ncm_country": f"{BASE_URL}exports_2025_Y.zip/expona25.csv",
    "exports_ncm_country_monthly": f"{BASE_URL}exports_2025_M.zip/exponm25.csv",
    "imports_ncm_country": f"{BASE_URL}imports_2025_Y.zip/impoa25.csv",
    "imports_ncm_country_monthly": f"{BASE_URL}imports_2025_M.zip/impom25.csv",
}
LOOKUP_URL = "https://comexbe.indec.gob.ar/public-api/report/countries"
COLUMNS = {
    "exports_ncm_country": ["anio", "ncm", "pdes", "pnet_kg", "fob_usd", "fob_band"],
    "exports_ncm_country_monthly": ["anio", "mes", "ncm", "pdes", "pnet_kg", "fob_usd", "fob_band"],
    "imports_ncm_country": ["anio", "ncm", "porg", "pnet_kg", "fob_usd", "flete_usd", "seguro_usd", "cif_usd"],
    "imports_ncm_country_monthly": [
        "anio", "mes", "ncm", "porg", "pnet_kg", "fob_usd", "flete_usd", "seguro_usd", "cif_usd",
    ],
    "partner_countries": ["partner_code", "iso2"],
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


def test_indec_comex_is_a_cc_by_sa_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Instituto Nacional de Estadística y Censos (INDEC)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert source["attribution"].startswith("Fuente: INDEC")
    assert "CC BY-SA 4.0" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_indec_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char,
    # so "exports_2025_Y" style names must never yield a bare "export"/"import" token.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    for name, member in MEMBERS.items():
        path = rows[name][2]
        assert f"read_csv('{member}', delim = chr(59), header = true, encoding = 'latin-1'" in path
        # Codes stay VARCHAR (leading zeros); values are parsed from decimal commas.
        assert "'ncm': 'VARCHAR'" in path
        assert "TRY_CAST(replace(fob, ',', '.') AS DECIMAL(18,2)) AS fob_usd" in path
    assert f"read_json('{LOOKUP_URL}')" in rows["partner_countries"][2]


def test_indec_facade_parses_decimal_commas_and_keeps_secrecy_bands() -> None:
    rows = _discovery_rows()
    path = rows["exports_ncm_country"][2]
    # Swap the remote read_csv (always the last clause) for two raw source rows.
    sample = (
        "(VALUES (2025, '01012100', '203', '17355,000', '200200,00'), "
        "(2025, '01012100', '205', 's', 's3')) AS t(anio, ncm, pdes, pnet, fob)"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    result = duckdb.connect().execute(local_sql).fetchall()

    assert [tuple(str(v) if v is not None else None for v in row) for row in result] == [
        ("2025", "01012100", "203", "17355.000", "200200.00", None),
        ("2025", "01012100", "205", None, None, "s3"),
    ]


def test_indec_tables_have_matching_validation_pairs() -> None:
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
        assert "zipfs" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        if table_id in MEMBERS:
            assert "INSTALL zipfs FROM community;" in direct_sql
            # The control query reads the same member with a literal ';' delimiter.
            facade = rows[table_id][2].replace("delim = chr(59)", "delim = ';'")
            assert f"FROM ({facade})\n" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            match = re.search(r"\n(WHERE|GROUP BY) ", sql)
            assert match is not None
            return select + sql[match.start() :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)


def test_indec_warnings_cover_trade_pitfalls() -> None:
    tables = _tables()
    for table_id in MEMBERS:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "community zipfs" in warnings
        assert "kept as VARCHAR" in warnings
        assert "partner_countries" in warnings
        assert "cepii.baci" in warnings
        assert "2002-2017" in warnings
    for table_id in ("exports_ncm_country", "exports_ncm_country_monthly"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "Statistical secrecy" in warnings
        assert "fob_band" in warnings
        assert "never add the two together" in warnings
    assert "cif_usd" in "\n".join(tables["imports_ncm_country"]["warnings"])
