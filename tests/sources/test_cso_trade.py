from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cso.trade"
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
TABLES = {
    "sitc_partner_monthly": {
        "cube": "TSM10",
        "columns": {
            "STATISTIC": "VARCHAR",
            "Statistic Label": "VARCHAR",
            "TLIST(M1)": "BIGINT",
            "Month": "VARCHAR",
            "C02487V03011": "VARCHAR",
            "Commodity group": "VARCHAR",
            "C03409V04104": "VARCHAR",
            "Countries and Territories": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "BIGINT",
        },
        "select": [
            "TLIST(M1)",
            "C02487V03011",
            "Commodity group",
            "C03409V04104",
            "Countries and Territories",
            "STATISTIC",
            "VALUE",
        ],
        "order_by": ["TLIST(M1)", "STATISTIC"],
        "limit": 6,
    },
    "partner_monthly": {
        "cube": "TSM13",
        "columns": {
            "STATISTIC": "VARCHAR",
            "Statistic Label": "VARCHAR",
            "TLIST(M1)": "BIGINT",
            "Month": "VARCHAR",
            "C03599V04340": "VARCHAR",
            "Countries and Territories": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "BIGINT",
        },
        "select": ["TLIST(M1)", "C03599V04340", "Countries and Territories", "STATISTIC", "VALUE"],
        "order_by": ["C03599V04340", "STATISTIC"],
        "limit": 8,
    },
    "sitc_partner_annual": {
        "cube": "TSA10",
        "columns": {
            "STATISTIC": "VARCHAR",
            "Statistic Label": "VARCHAR",
            "TLIST(A1)": "BIGINT",
            "Year": "BIGINT",
            "C02487V03011": "VARCHAR",
            "Commodity Group": "VARCHAR",
            "C03409V04104": "VARCHAR",
            "Countries and Territories": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "BIGINT",
        },
        "select": ["TLIST(A1)", "C02487V03011", "C03409V04104", "Countries and Territories", "STATISTIC", "VALUE"],
        "order_by": ["C03409V04104", "STATISTIC"],
        "limit": 6,
    },
    "sitc_country_annual": {
        "cube": "TSA14",
        "columns": {
            "STATISTIC": "VARCHAR",
            "Statistic Label": "VARCHAR",
            "TLIST(A1)": "BIGINT",
            "Year": "BIGINT",
            "C03409V04104": "VARCHAR",
            "Countries and Territories": "VARCHAR",
            "C02487V03011": "VARCHAR",
            "Commodity Group": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "DOUBLE",
        },
        "select": [
            "TLIST(A1)",
            "C03409V04104",
            "Countries and Territories",
            "C02487V03011",
            "Commodity Group",
            "STATISTIC",
            "VALUE",
        ],
        "order_by": ["C02487V03011", "STATISTIC"],
        "limit": 6,
    },
}
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discover_rows(discover_sql: str) -> dict[str, dict]:
    rows = {}
    for block in discover_sql.split("UNION ALL"):
        name = re.search(r"'([a-z_]+)' AS name", block)
        path = re.search(r"'(https://[^']+)' AS path", block)
        reader_options = re.search(r"'(\{.*\})' AS reader_options", block, re.S)
        assert name and path and reader_options, block
        rows[name.group(1)] = {"path": path.group(1), "reader_options": json.loads(reader_options.group(1))}
    return rows


def test_cso_trade_declares_cc_by_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "Central Statistics Office Ireland" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "TSM10 / TSM13 / TSA10 / TSA14" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.cso_trade.latest"
    assert source["release"]["latest"]["url"] == CUBE_URL.format(cube="TSM10")
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cso_trade_discover_sql_pins_every_column_type() -> None:
    source = _load_source()
    rows = _discover_rows(source["discovery"]["discover_sql"])
    assert list(rows) == list(TABLES)
    for table_id, expected in TABLES.items():
        assert rows[table_id]["path"] == CUBE_URL.format(cube=expected["cube"])
        assert rows[table_id]["reader_options"] == {"header": True, "columns": expected["columns"]}
        # Commodity codes such as '001001' must stay VARCHAR so leading zeros survive.
        if "C02487V03011" in expected["columns"]:
            assert expected["columns"]["C02487V03011"] == "VARCHAR"


def test_cso_trade_tables_have_matching_validation_pairs() -> None:
    source = _load_source()
    for table in source["tables"]:
        expected = TABLES[table["id"]]
        url = CUBE_URL.format(cube=expected["cube"])
        assert table["ref"] == f"odd.cso_trade.latest.{table['id']}"
        assert table["ask_for"]
        assert set(table["columns_hint"]) == set(expected["columns"])
        assert any("Smoke sample on 2026-12-18" in warning for warning in table["warnings"])
        assert any("double-quote" in warning for warning in table["warnings"])
        assert any("ignores Range" in warning for warning in table["warnings"])
        assert any("Great Britain (XB) and Northern Ireland (XI)" in warning for warning in table["warnings"])
        assert any("provisional" in warning for warning in table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"read_csv_auto('{url}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        select_list = ", ".join(f'"{column}"' for column in expected["select"])
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT {select_list}" in sql
            assert f"LIMIT {expected['limit']};" in sql
        assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_cso_trade_warns_about_hierarchies_and_dimension_codes() -> None:
    tables = {table["id"]: table for table in _load_source()["tables"]}
    for table_id in ("sitc_partner_monthly", "sitc_partner_annual", "sitc_country_annual"):
        assert any("never sum across commodity groups" in warning for warning in tables[table_id]["warnings"])
    for table_id in ("sitc_partner_monthly", "sitc_partner_annual"):
        assert any("ZZEU99" in warning for warning in tables[table_id]["warnings"])
    assert any("C03599V04340" in warning and "C03409V04104" in warning for warning in tables["partner_monthly"]["warnings"])
    assert any("DOUBLE" in warning for warning in tables["sitc_country_annual"]["warnings"])
    assert any("trade@cso.ie" in warning for warning in tables["sitc_country_annual"]["warnings"])
    assert "DOUBLE" in tables["sitc_country_annual"]["columns_hint"]["VALUE"]
    assert "BIGINT" in tables["sitc_partner_monthly"]["columns_hint"]["VALUE"]


def test_cso_trade_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count("AS reader_options") == len(TABLES)


def test_cso_trade_is_classified_as_trade_coverage() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, plan.classify) == ("trade", "developed-national")
    assert classify_source("cso.crime", plan.classify) == ("national-statistics-intl", "developed-national")
