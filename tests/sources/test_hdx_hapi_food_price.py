from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.food_price"
NAMESPACE = "odd.hdx_hapi.x2024"
CSV_URL = (
    "https://data.humdata.org/dataset/918e2128-64dc-4413-bfa8-3ac05f8e09c0/resource/"
    "a37586ae-efc8-43de-a910-4f78da5ff40e/download/hdx_hapi_food_price_global_2024.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_hdx_hapi_food_price_is_a_cc_by_igo_year_file_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY-IGO" in source["attribution"]
    assert "World Food Programme" in source["attribution"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["food_price"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_food_price_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    options = json.loads(_discovery_rows()[0][4])

    assert table["ref"] == f"{NAMESPACE}.food_price"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["reference_period_start"]
    assert validation["limit"] == 12
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "quote = '\"'" in validation["direct_sql"]
    assert "escape = '\"'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "location_code = 'SDN'" in sql
        assert "price_flag = 'actual'" in sql
        assert "price_type = 'Retail'" in sql
        assert "error IS NULL" in sql
    for column, column_type in options["columns"].items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_food_price_discovery_row_is_safe_and_pins_quote_and_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("food_price", "read_csv", CSV_URL, None)
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql
    options = json.loads(reader_options)
    assert options["header"] is True
    assert options["quote"] == '"'
    # Embedded quotes are doubled; without an explicit escape the sniffer fails.
    assert options["escape"] == '"'
    columns = options["columns"]
    assert len(columns) == 29
    assert (columns["market_code"], columns["commodity_code"]) == ("VARCHAR", "VARCHAR")
    assert (columns["lat"], columns["lon"], columns["price"], columns["usd_price"]) == (
        "DOUBLE",
        "DOUBLE",
        "DOUBLE",
        "DOUBLE",
    )
    assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")


def test_hdx_hapi_food_price_reader_options_parse_quoted_and_doubled_quote_rows(tmp_path: Path) -> None:
    options = json.loads(_discovery_rows()[0][4])
    # The upstream file uses CRLF line endings, quotes names with commas, and
    # escapes embedded quotes by doubling them.
    header = ",".join(options["columns"])
    rows = [
        "AFG,Y,Y,Badakhshan,Argo,AF17,Badakhshan,AF1702,Argo,2,Badakhshan,3690,37.04,70.46,non-food,"
        '"Wage (non-qualified labour, non-agricultural)",465,Day,aggregate,Retail,AFN,300,4.23,'
        "2024-01-15,2024-02-14,a,b,,",
        "BGD,N,Y,Chittagong,Chittagong,BD20,Chattogram,BD2015,Chattogram,2,Bhashan Char,6424,22.33,91.16,"
        '"meat, fish and eggs","Fish (dry, belt 10-12)""",1076,KG,actual,Retail,BDT,550,5.02,'
        "2024-02-15,2024-03-14,a,b,,",
    ]
    path = tmp_path / "food_price.csv"
    path.write_text(header + "\r\n" + "".join(f"{row}\r\n" for row in rows), encoding="utf-8")
    columns_sql = "{" + ", ".join(f"'{k}': '{v}'" for k, v in options["columns"].items()) + "}"
    result = duckdb.connect().execute(
        f"SELECT market_code, commodity_name, unit, price, usd_price, strftime(reference_period_start, '%Y-%m-%d'), error "
        f"FROM read_csv('{path}', header = true, quote = '{options['quote']}', escape = '{options['escape']}', "
        f"columns = {columns_sql}) ORDER BY market_code"
    ).fetchall()
    assert result == [
        ("3690", "Wage (non-qualified labour, non-agricultural)", "Day", 300.0, 4.23, "2024-01-15", None),
        ("6424", 'Fish (dry, belt 10-12)"', "KG", 550.0, 5.02, "2024-02-15", None),
    ]


def test_hdx_hapi_food_price_columns_hint_matches_reader_and_warns_about_pitfalls() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "error is null" in warnings
    assert "aggregate" in warnings
    assert "same unit" in warnings
    assert "usd_price" in warnings
    assert "signed s3" in warnings
