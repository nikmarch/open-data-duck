from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "aeat.comex"
NAMESPACE = "odd.aeat.m2026x09"
BASE_URL = "https://sede.agenciatributaria.gob.es/static_files/Sede/Tema/Aduanas/Comercio_exterior/"
MEMBERS = {
    "territorial_monthly": [
        f"zip://{BASE_URL}territoriales_mens/2026/septiembre/tr26sp{n}.zip/tr26sp{n}"
        for n in (24, 38, 43, 49, 67, 71, 83, 85, 92, 99)
    ],
    "summary_monthly": [
        f"zip://{BASE_URL}resumenes_mens/2026/septiembre/be26sp{n}.zip/be26sp{n}" for n in (39, 79, 99)
    ],
}
COLUMNS = {
    "territorial_monthly": {
        "year": "INTEGER",
        "month": "INTEGER",
        "flow": "VARCHAR",
        "customs_province": "VARCHAR",
        "province": "VARCHAR",
        "partner": "VARCHAR",
        "cn8": "VARCHAR",
        "transport_mode": "VARCHAR",
        "net_mass_kg": "BIGINT",
        "supplementary_units": "BIGINT",
        "value_eur": "DECIMAL(18,2)",
        "tax_delegation": "VARCHAR",
    },
    "summary_monthly": {
        "year": "INTEGER",
        "month": "INTEGER",
        "partner": "VARCHAR",
        "cn8": "VARCHAR",
        "imp_kg": "BIGINT",
        "imp_value_eur": "DECIMAL(18,2)",
        "imp_units": "BIGINT",
        "exp_kg": "BIGINT",
        "exp_value_eur": "DECIMAL(18,2)",
        "exp_units": "BIGINT",
    },
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Records copied from the September 2026 files, header line included. Every
# territorial record is 66 characters and every summary record 101.
TERRITORIAL_SAMPLE = (
    "AA F AD PR PA POSICION T  PESO (KG.)   UNIDADES    V.ESTADISTI  DF\r\n"
    "26 E 01 01 AE 09102010 4 000000000002 000000000000 000000470000 29\r\n"
    "26 I    08 FR WWWWWWWW   000000001234 000000000007 000000012345 00\r\n"
)
SUMMARY_SAMPLE = (
    "AA MM PA POSICION PESO IMP(KG) VALOR IMP (CEU) UNIDADES IMP PESO EXP(KG) VALOR EXP (CEU) UNIDADES EXP\r\n"
    "26 09 BE 01012100 000000000000 000000000000000 000000000000 000000018268 000000000858598 000000000909\r\n"
    "26 09 BG 01012100 000000000001 000000000007947 000000000001 000000000000 000000000000000 000000000000\r\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered_paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _name, reader, _path in rows)
    return {name: path for name, _reader, path in rows}


def _local_sql(table_id: str, sample: Path) -> str:
    path = _discovered_paths()[table_id]
    local, count = re.subn(r"\[\s*'zip://[^\]]+\]", f"['{sample}']", path)
    assert count == 1
    return local


def test_aeat_comex_is_a_zipfs_source_under_the_aeat_reuse_notice() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Agencia Estatal de Administración Tributaria (AEAT)")
    assert source["license_url"].endswith("/utilizacion-informacion-contenida-web-aeat.html")
    assert "Agencia Tributaria (AEAT)" in source["attribution"]
    assert "euro cents to euro" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["release"]["latest"]["source_release"] == "2026-09"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(MEMBERS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_aeat_comex_discovery_is_safe_and_lists_every_month_zip() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    paths = _discovered_paths()
    assert list(paths) == list(MEMBERS)
    for table_id, path in paths.items():
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert re.findall(r"'(zip://[^']+)'", path) == MEMBERS[table_id]
        assert "delim = chr(1), quote = '', header = false, skip = 1" in path


def test_aeat_comex_territorial_reader_slices_fixed_width_records(tmp_path: Path) -> None:
    sample = tmp_path / "tr26sp99"
    sample.write_bytes(TERRITORIAL_SAMPLE.encode())
    assert {len(line) for line in TERRITORIAL_SAMPLE.splitlines()[1:]} == {66}

    connection = duckdb.connect()
    sql = _local_sql("territorial_monthly", sample)
    schema = {row[0]: row[1] for row in connection.execute(f"DESCRIBE {sql}").fetchall()}
    assert schema == COLUMNS["territorial_monthly"]
    rows = connection.execute(f"SELECT * FROM ({sql}) ORDER BY flow").fetchall()

    assert [tuple(str(value) if value is not None else None for value in row) for row in rows] == [
        ("2026", "9", "E", "01", "01", "AE", "09102010", "4", "2", "0", "4700.00", "29"),
        ("2026", "9", "I", None, "08", "FR", "WWWWWWWW", None, "1234", "7", "123.45", "00"),
    ]


def test_aeat_comex_summary_reader_slices_fixed_width_records(tmp_path: Path) -> None:
    sample = tmp_path / "be26sp39"
    sample.write_bytes(SUMMARY_SAMPLE.encode())
    assert {len(line) for line in SUMMARY_SAMPLE.splitlines()[1:]} == {101}

    connection = duckdb.connect()
    sql = _local_sql("summary_monthly", sample)
    schema = {row[0]: row[1] for row in connection.execute(f"DESCRIBE {sql}").fetchall()}
    assert schema == COLUMNS["summary_monthly"]
    rows = connection.execute(f"SELECT * FROM ({sql}) ORDER BY partner").fetchall()

    assert [tuple(str(value) for value in row) for row in rows] == [
        ("2026", "9", "BE", "01012100", "0", "0.00", "0", "18268", "8585.98", "909"),
        ("2026", "9", "BG", "01012100", "1", "79.47", "1", "0", "0.00", "0"),
    ]


def test_aeat_comex_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == list(COLUMNS[table_id])
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "m2026x09"
        assert validation["source_release"] == "2026-09"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert re.findall(r"'(zip://[^']+)'", direct_sql) == MEMBERS[table_id]
        assert "delim = chr(1), quote = '', header = false, skip = 1" in direct_sql
        assert "zipfs" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql

        # Both sides must select, filter, order and limit identically.
        def tail(sql: str) -> str:
            last = sql.rindex("SELECT")
            select = sql[last : sql.index("\n", last)]
            return select + "\n" + sql[sql.rindex("WHERE") :]

        assert tail(direct_sql) == tail(odd_sql)


def test_aeat_comex_warnings_cover_trade_pitfalls() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "community zipfs" in warnings
        assert "fixed-width" in warnings
        assert "NN999999" in warnings
        assert "provisional" in warnings
        assert "September 2026" in warnings
        assert "eurostat.comext" in warnings
    territorial = "\n".join(_tables()["territorial_monthly"]["warnings"])
    assert "66 characters" in territorial
    assert "tax_delegation is the declarant's fiscal domicile" in territorial
    assert "101 characters" in "\n".join(_tables()["summary_monthly"]["warnings"])
