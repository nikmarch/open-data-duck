from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "ofac.sdn"
NAMESPACE = "odd.ofac.latest"
BASE_URL = "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports"
FILES = {"sdn": "SDN.CSV", "alt_names": "ALT.CSV", "addresses": "ADD.CSV"}
# Published layout: no header, "-0- " for missing values, CRLF, and a final 0x1A byte.
SAMPLES = {
    "sdn": (
        '306,"BANCO NACIONAL DE CUBA",-0- ,"CUBA",-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,-0- ,"a.k.a. \'BNC\'."\r\n'
        '4238,"MAR AZUL","vessel","CUBA",-0- ,"CL2192","Tug",-0- ,"212","Cuba","Samir de Navegacion S.A.",-0- \r\n'
    ),
    "alt_names": '306,220,"aka","NATIONAL BANK OF CUBA",-0- \r\n',
    "addresses": (
        '173,129,"Ibex House, The Minories","London EC3N 1DY","United Kingdom",-0- \r\n'
        "424,247,-0- ,-0- ,-0- ,-0- \r\n"
    ),
}
EXPECTED = {
    "sdn": [
        (306, "BANCO NACIONAL DE CUBA", None, "CUBA", *[None] * 7, "a.k.a. 'BNC'."),
        (4238, "MAR AZUL", "vessel", "CUBA", None, "CL2192", "Tug", None, "212", "Cuba", "Samir de Navegacion S.A.", None),
    ],
    "alt_names": [(306, 220, "aka", "NATIONAL BANK OF CUBA", None)],
    "addresses": [
        (173, 129, "Ibex House, The Minories", "London EC3N 1DY", "United Kingdom", None),
        (424, 247, None, None, None, None),
    ],
}
# Same list as ValidateSourceControlledSql in src/open_data_duck_extension.cpp.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {row[1] for row in rows} == {"sql"}
    return {row[0]: row[2] for row in rows}


def test_ofac_declares_three_tables() -> None:
    assert _source()["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in FILES}
    assert set(_paths()) == set(FILES)


def test_ofac_discovery_sql_passes_the_native_sandbox() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].strip().removesuffix(";")
    for sql in (discover_sql, *_paths().values()):
        assert ";" not in sql
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table_id", FILES)
def test_ofac_facade_reads_the_published_layout(tmp_path: Path, table_id: str) -> None:
    sample = tmp_path / FILES[table_id]
    sample.write_bytes(SAMPLES[table_id].encode("ascii") + b"\x1a")
    url = f"{BASE_URL}/{FILES[table_id]}"
    sql = _paths()[table_id]
    assert sql.count(url) == 1
    cursor = duckdb.connect().execute(sql.replace(url, str(sample)))
    assert [column[0] for column in cursor.description] == list(_tables()[table_id]["columns_hint"])
    assert cursor.fetchall() == EXPECTED[table_id]


@pytest.mark.parametrize("table_id", FILES)
def test_ofac_validation_pairs_compare_the_same_rows(table_id: str) -> None:
    table = _tables()[table_id]
    (validation,) = table["validations"]
    assert validation["id"] == table["ref"]
    assert f"'{BASE_URL}/{FILES[table_id]}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_ofac_warns_about_misleading_reads() -> None:
    warnings = {name: "\n".join(table["warnings"]) for name, table in _tables().items()}
    for text in warnings.values():
        assert "Not a compliance check" in text
    assert "sdn_type IS NULL" in warnings["sdn"]
    assert "string_split(program, '] [')" in warnings["sdn"]
    assert "personal data" in warnings["sdn"]
    assert "sdn.remarks" in warnings["alt_names"]
    assert "country IS NOT NULL" in warnings["addresses"]
