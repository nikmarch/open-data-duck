from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.operational_presence"
NAMESPACE = "odd.hdx_hapi.latest"
CSV_URL = (
    "https://data.humdata.org/dataset/5b89fc55-586d-485f-8526-3c7a9a1b0d90/resource/"
    "e3a18c4c-ec1b-457e-9f60-cee283c04e0c/download/hdx_hapi_operational_presence_global.csv"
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


def test_hdx_hapi_operational_presence_is_a_cc_by_igo_rolling_global_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY-IGO" in source["attribution"]
    assert "OCHA country offices" in source["attribution"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["operational_presence"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_operational_presence_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    options = json.loads(_discovery_rows()[0][4])

    assert table["ref"] == f"{NAMESPACE}.operational_presence"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["org_acronym"]
    assert validation["limit"] == 20
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "quote = '\"'" in validation["direct_sql"]
    assert "escape = '\"'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "location_code = 'SDN'" in sql
        assert "admin2_code = 'SD01001'" in sql
        assert "sector_code = 'HEA'" in sql
        assert "error IS NULL" in sql
    for column, column_type in options["columns"].items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_operational_presence_discovery_row_is_safe_and_pins_quote_and_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("operational_presence", "read_csv", CSV_URL, None)
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql
    options = json.loads(reader_options)
    assert options["header"] is True
    assert options["quote"] == '"'
    assert options["escape"] == '"'
    columns = options["columns"]
    assert len(columns) == 21
    assert columns["admin_level"] == "BIGINT"
    assert (columns["admin2_code"], columns["org_acronym"], columns["sector_code"]) == (
        "VARCHAR",
        "VARCHAR",
        "VARCHAR",
    )
    assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")


def test_hdx_hapi_operational_presence_reader_options_parse_quoted_comma_rows(tmp_path: Path) -> None:
    options = json.loads(_discovery_rows()[0][4])
    # The upstream file uses CRLF line endings and quotes names that contain commas.
    header = ",".join(options["columns"])
    rows = [
        "SDN,Y,Y,Khartoum,Jebel Awlia,SD01,Khartoum,SD01001,Jebel Awlia,2,WHO,World Health Organization,"
        "United Nations,HEA,Health,2026-01-01,2026-10-31,a,b,,",
        "TCD,Y,Y,Lac,,TD07,Lac,,,1,X,\"Help, Relief and Care\",,PRO,Protection,"
        "2026-09-01,2026-09-30,a,b,,Unknown sector Resilience",
    ]
    path = tmp_path / "operational_presence.csv"
    path.write_text(header + "\r\n" + "".join(f"{row}\r\n" for row in rows), encoding="utf-8")
    columns_sql = "{" + ", ".join(f"'{k}': '{v}'" for k, v in options["columns"].items()) + "}"
    result = duckdb.connect().execute(
        f"SELECT location_code, admin2_code, admin_level, org_name, org_type_description, "
        f"strftime(reference_period_start, '%Y-%m-%d'), error "
        f"FROM read_csv('{path}', header = true, quote = '{options['quote']}', escape = '{options['escape']}', "
        f"columns = {columns_sql}) ORDER BY location_code"
    ).fetchall()
    assert result == [
        ("SDN", "SD01001", 2, "World Health Organization", "United Nations", "2026-01-01", None),
        ("TCD", None, 1, "Help, Relief and Care", None, "2026-09-01", "Unknown sector Resilience"),
    ]


def test_hdx_hapi_operational_presence_columns_hint_matches_reader_and_warns_about_pitfalls() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "error is null" in warnings
    assert "distinct org_acronym" in warnings
    assert "not activity volume" in warnings
    assert "reporting periods differ by country" in warnings
    assert "signed s3" in warnings
