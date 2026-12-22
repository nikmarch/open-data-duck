from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "surs.sistat.trade"
NAMESPACE = "odd.surs_sistat_trade.latest"
BASE_URL = "https://pxweb.stat.si/SiStatData/api/v1/en/Data/"
TABLE_URL = f"{BASE_URL}2490003S.px"
# One facade per PxWeb unit code: the cube mixes euros, dollars and kilograms in a
# single measure column, and the all-units cube is 26 MB / 30 s per POST.
UNITS = {
    "trade_by_country_monthly_eur": "EUR",
    "trade_by_country_monthly_usd": "USD",
    "trade_by_country_monthly_kg": "MASA",
}
# Dimension codes as published by SURS (note the slash and the Ž), then the measure.
COLUMNS = ["UVOZ/IZVOZ", "ENOTA", "DRŽAVA", "MESEC", "Exports and imports"]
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


def test_surs_sistat_trade_is_an_attribution_only_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.stat.si/StatWeb/en/StaticPages/Index/Copyright"
    assert "Source: SURS" in source["attribution"]
    assert "acknowledged as the source" in source["attribution"]
    assert "2490003S" in source["attribution"]
    assert "Statistical Office of the Republic of Slovenia" in source["authority"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(UNITS)
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_surs_sistat_trade_discovery_rows_are_one_unit_slice_each() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        (name, "open_data_pxweb_v1_post", TABLE_URL, None) for name in UNITS
    ]
    for row in rows:
        # The replacement scan passes reader_options["query"] verbatim as the POST body.
        # Selecting exactly one ENOTA value keeps every other dimension whole, so each
        # facade is the full 2 x 254 x 322 = 163,576-cell slice for one unit.
        options = json.loads(row[4])
        assert list(options) == ["query"]
        assert options["query"] == {
            "query": [{"code": "ENOTA", "selection": {"filter": "item", "values": [UNITS[row[0]]]}}]
        }
        assert "/api/v1/" in row[2] and row[2].startswith("https://")


def test_surs_sistat_trade_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] == 2 * 254 * 322
        assert list(table["columns_hint"]) == COLUMNS

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["flow", "partner"]

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert re.search(rf"open_data_pxweb_v1_post\(\s*'{re.escape(TABLE_URL)}',", direct_sql)
        assert "open_data_pxweb_v1_post" not in odd_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {ref}\n" in odd_sql
        # 2024M12 is final, so the pair survives the monthly provisional revisions.
        assert '"values":["2024M12"]' in direct_sql
        assert "MESEC = '2024M12'" in odd_sql
        # The direct POST pins the same unit the facade is built from.
        assert f'{{"code":"ENOTA","selection":{{"filter":"item","values":["{UNITS[table_id]}"]}}}}' in direct_sql
        # Non-ASCII and slashed dimension codes are double-quoted on both sides.
        assert '"DRŽAVA"' in direct_sql and '"DRŽAVA"' in odd_sql
        assert '"UVOZ/IZVOZ"' in direct_sql and '"UVOZ/IZVOZ"' in odd_sql

        def tail(sql: str) -> str:
            select = sql.index("SELECT")
            return sql[select : sql.index("\nFROM", select)] + sql[sql.index("ORDER BY") :]

        assert tail(direct_sql) == tail(odd_sql)
        body = re.search(r"'(\{\"query\":.*?\})'\s*\)", direct_sql, re.S)
        assert body is not None
        query = json.loads(body.group(1))["query"]
        assert all(item["selection"]["filter"] == "item" for item in query)
        assert [item["code"] for item in query] == ["ENOTA", "DRŽAVA", "MESEC"]


def test_surs_sistat_trade_warnings_cover_pxweb_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "'00'" in warnings and "TOTAL" in warnings
        assert '"DRŽAVA"' in warnings and '"UVOZ/IZVOZ"' in warnings
        assert "provisional" in warnings
        assert "SURS" in warnings
        for key in ("ask_for", "warnings"):
            assert all(isinstance(item, str) and len(item) > 10 for item in table[key]), (table_id, key)
        assert all(isinstance(value, str) for value in table["columns_hint"].values())
        assert "'1' = Imports, '2' = Exports" in table["columns_hint"]["UVOZ/IZVOZ"]
        assert f"'{UNITS[table_id]}'" in table["columns_hint"]["ENOTA"]
    eur = "\n".join(_tables()["trade_by_country_monthly_eur"]["warnings"])
    assert "whole euros" in eur
    assert "carry 0, not NULL" in eur
    kg = "\n".join(_tables()["trade_by_country_monthly_kg"]["warnings"])
    assert "kilograms" in kg and "never add them" in kg
