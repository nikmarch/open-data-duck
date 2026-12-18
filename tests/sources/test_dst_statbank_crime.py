from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dst.statbank.crime"
NAMESPACE = "odd.dst_statbank.latest"
BULK_URL = (
    "https://api.statbank.dk/v1/data/STRAF11/BULK?lang=en&valuePresentation=Code"
    "&OMR%C3%85DE=%2A&OVERTR%C3%86D=%2A&Tid=%2A"
)
COLUMNS = {"OMRÅDE": "VARCHAR", "OVERTRÆD": "VARCHAR", "TID": "VARCHAR", "INDHOLD": "BIGINT"}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_dst_statbank_crime_is_a_keyless_attribution_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.dst.dk/en/presse/kildeangivelse"
    assert "Statistics Denmark" in source["authority"]
    assert "StatBank.dk/STRAF11" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == BULK_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["reported_offences"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_dst_statbank_crime_url_is_percent_encoded() -> None:
    # A literal * makes DuckDB treat the HTTP URL as a glob; Å/Æ must be URL-encoded.
    assert "*" not in BULK_URL
    assert "Å" not in BULK_URL and "Æ" not in BULK_URL
    assert "OMR%C3%85DE=%2A" in BULK_URL and "OVERTR%C3%86D=%2A" in BULK_URL


def test_dst_statbank_crime_validation_pair_matches() -> None:
    table = _source()["tables"][0]
    [validation] = table["validations"]

    assert table["ref"] == f"{NAMESPACE}.reported_offences"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["OMRÅDE", "OVERTRÆD", "TID"]
    assert validation["limit"] == 10
    assert f"'{BULK_URL}'" in validation["direct_sql"]
    assert "delim = ';'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert (
            "WHERE \"OMRÅDE\" = '101' AND \"OVERTRÆD\" IN ('TOT', '1') AND TID IN ('2026K1', '2026K2')" in sql
        )
        assert 'ORDER BY "OMRÅDE", "OVERTRÆD", TID' in sql
        assert "LIMIT 10" in sql


def test_dst_statbank_crime_discovery_row_is_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    # Native validation rejects any semicolon, so the delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert len(rows) == 1
    name, reader, path, layer, reader_options = rows[0]
    assert (name, reader, path, layer) == ("reported_offences", "read_csv", BULK_URL, None)
    assert json.loads(reader_options) == {"delim": ";", "header": True, "columns": COLUMNS}


def test_dst_statbank_crime_reader_options_keep_leading_zeros(tmp_path: Path) -> None:
    # StatBank BULK: semicolon CSV, UTF-8 header with Å/Æ, CRLF line endings.
    csv_path = tmp_path / "STRAF11.csv"
    csv_path.write_bytes(
        "OMRÅDE;OVERTRÆD;TID;INDHOLD\r\n000;TOT;2026K3;105413\r\n084;1230;2026K3;2\r\n101;1;2026K1;15205\r\n".encode()
    )
    rows = duckdb.connect().execute(
        "SELECT * FROM read_csv(?, delim = ';', header = true, columns = ?) ORDER BY ALL",
        [str(csv_path), COLUMNS],
    ).fetchall()
    assert rows == [
        ("000", "TOT", "2026K3", 105413),
        ("084", "1230", "2026K3", 2),
        ("101", "1", "2026K1", 15205),
    ]


def test_dst_statbank_crime_columns_hint_and_warnings() -> None:
    table = _source()["tables"][0]

    assert set(table["columns_hint"]) == set(COLUMNS)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "sparse" in warnings and "means 0" in warnings
    assert "double counts" in warnings
    assert "2013" in warnings
    assert "%2a" in warnings
    assert "politie.misdrijven" in warnings
