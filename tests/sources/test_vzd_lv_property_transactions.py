from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "vzd_lv.property-transactions"
NAMESPACE = "odd.vzd_lv.latest"
PREMISES = "premises_sales"
BUILDINGS = "land_building_sales"
API = "https://data.gov.lv/dati/api/3/action/package_show?id="
PACKAGES = {PREMISES: "darijumi-ar-telpu-grupam", BUILDINGS: "darijumi-ar-zemes-vienibam-un-buvem"}
PREFIXES = {PREMISES: "tg", BUILDINGS: "zvb"}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip
ROWS = {
    PREMISES: {
        "DeaId": "1238079", "ObjType": "Dz", "ProCadNr": "01000450058", "Std": "Kalna iela 13A - 52, Rīga, LV-1003",
        "ArCity": "Rīga", "DeaDate": "2025-03-20", "DeaAmount": "7000.5", "ParNrOfShares": "1402048553273",
        "PurCode": "07", "BuiExploitYear": "2022, 2023", "Deprecation": "V5", "PregFloorMin": "-1", "FlatCount": "1",
    },
    BUILDINGS: {
        "DeaId": "1306745", "ObjType": "ZE", "ProCadNr": "01000450058", "Std": "Krasta iela 95 k-1, Rīga, LV-1019",
        "ArCity": "Rīga", "DeaDate": "2026-06-03", "DeaAmount": "5000", "ParNrOfShares": "238756886784",
        "PurCode": "0601", "BuiExploitYear": "1973", "Deprecation": "30", "MlandAvgNLiz": "40, 45", "Forest": "505.97",
    },
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _localize(sql: str, tmp_path: Path) -> str:
    for package in PACKAGES.values():
        sql = sql.replace(API + package, str(tmp_path / f"{package}.json"))
    assert API not in sql
    return sql.rstrip().removesuffix(";")


@pytest.fixture
def portal(tmp_path: Path) -> Path:
    """Local copies of the two CKAN responses and one-row CSVs with the upstream headers."""
    for table_id, table in _tables().items():
        prefix = PREFIXES[table_id]
        columns = list(table["columns_hint"])
        assert set(ROWS[table_id]) <= set(columns)
        lines = [columns, [ROWS[table_id].get(column, "") for column in columns]]
        current = tmp_path / f"{prefix}_darijumi_01012016-30112026.csv"
        current.write_text("\ufeff" + "".join(",".join(f'"{value}"' for value in line) + "\n" for line in lines), encoding="utf-8")
        names = [f"{prefix}_koordinatas_01012016-30112026.csv", f"{prefix}_darijumi_01012016-30112026.xlsx", current.name]
        resources = [{"url": str(tmp_path / name), "last_modified": "2026-12-10T09:43:21"} for name in names]
        (tmp_path / f"{PACKAGES[table_id]}.json").write_text(json.dumps({"success": True, "result": {"resources": resources}}))
    return tmp_path


def _discover(portal: Path) -> dict[str, str]:
    rows = duckdb.connect().execute(_localize(_source()["discovery"]["discover_sql"], portal)).fetchall()
    assert [row[1] for row in rows] == ["sql", "sql"]
    return {row[0]: row[2] for row in rows}


def test_vzd_is_a_cc_by_latvian_ckan_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "LV"}]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE


def test_vzd_source_sql_passes_the_native_blocklist(portal: Path) -> None:
    source = _source()
    statements = [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]]
    for sql in [statement.rstrip().removesuffix(";") for statement in statements] + list(_discover(portal).values()):
        assert ";" not in sql
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_vzd_release_is_the_last_month_in_the_file_name(portal: Path) -> None:
    sql = _localize(_source()["release"]["latest"]["resolve_sql"], portal)
    assert duckdb.connect().execute(sql).fetchall() == [("2026-11",)]


def test_vzd_discovery_picks_the_transactions_csv(portal: Path) -> None:
    paths = _discover(portal)
    assert set(paths) == {PREMISES, BUILDINGS}
    for table_id, path in paths.items():
        assert f"/{PREFIXES[table_id]}_darijumi_01012016-30112026.csv'" in path
        assert "koordinatas" not in path


@pytest.mark.parametrize("table_id", [PREMISES, BUILDINGS])
def test_vzd_reader_columns_and_types_match_the_hints(portal: Path, table_id: str) -> None:
    described = duckdb.connect().execute(f"DESCRIBE {_discover(portal)[table_id]}").fetchall()
    hints = _tables()[table_id]["columns_hint"]
    assert [(row[0], row[1]) for row in described] == [(name, hint.split()[0]) for name, hint in hints.items()]


def test_vzd_readers_cast_numbers_and_keep_codes_and_lists(portal: Path) -> None:
    con = duckdb.connect()
    paths = _discover(portal)
    shared = "DeaId, ProCadNr, Std, ArDistrict, DeaDate, DeaAmount, ParNrOfShares, PurCode, BuiExploitYear, Deprecation"
    assert con.execute(f"SELECT {shared}, PregFloorMin, FlatCount FROM ({paths[PREMISES]})").fetchall() == [
        (1238079, "01000450058", "Kalna iela 13A - 52, Rīga, LV-1003", None, datetime.date(2025, 3, 20), 7000.5,
         1402048553273, "07", "2022, 2023", "V5", -1, 1),
    ]  # fmt: skip
    assert con.execute(f"SELECT {shared}, MlandAvgNLiz, Forest FROM ({paths[BUILDINGS]})").fetchall() == [
        (1306745, "01000450058", "Krasta iela 95 k-1, Rīga, LV-1019", None, datetime.date(2026, 6, 3), 5000.0,
         238756886784, "0601", "1973", "30", "40, 45", 505.97),
    ]  # fmt: skip


def test_vzd_validation_pairs_compare_the_same_file() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["source_release_floats"] is True
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert f"/{PREFIXES[table_id]}_darijumi_" in validation["direct_sql"]


def test_vzd_docs_cover_the_main_traps() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "DeaAmount" in warnings
        assert "Cupr columns describe the seller and Prev columns the buyer" in warnings
        assert "seller" in table["columns_hint"]["CuprPersType"]
        assert "buyer" in table["columns_hint"]["PrevPersType"]
        assert "Aggregate before publishing" in warnings
    assert "Sales of land alone are not published" in "\n".join(tables[BUILDINGS]["warnings"])
    assert tables[BUILDINGS]["columns_hint"]["ObjType"].count("land and buildings") == 1
