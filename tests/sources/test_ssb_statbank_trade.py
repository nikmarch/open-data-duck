from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ssb.statbank.trade"
NAMESPACE = "odd.ssb_statbank.latest"
CSV_URL = (
    "https://data.ssb.no/api/pxwebapi/v2/tables/08806/data?lang=en&outputFormat=csv"
    "&valueCodes%5BImpEks%5D=1,2&valueCodes%5BLand%5D=%2A&valueCodes%5BSITC%5D=%2A"
    "&valueCodes%5BContentsCode%5D=Verdi&valueCodes%5BTid%5D=top(12)"
    "&stub=ImpEks,Land,SITC,Tid&heading=ContentsCode"
)
COLUMNS = {"ImpEks": "VARCHAR", "Land": "VARCHAR", "SITC": "VARCHAR", "Tid": "VARCHAR", "Verdi": "BIGINT"}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_ssb_trade_is_a_cc_by_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "Statistics Norway" in source["authority"]
    assert "08806" in source["attribution"] and "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["trade_by_country_sitc"]


def test_ssb_trade_url_is_percent_encoded_and_bounded() -> None:
    # A literal * makes DuckDB treat the HTTP URL as a glob.
    assert "*" not in CSV_URL
    assert "[" not in CSV_URL and "]" not in CSV_URL
    # PxWebApi maxDataCells = 800,000; 12 months x 43,368 cells stays under it.
    assert "valueCodes%5BTid%5D=top(12)" in CSV_URL


def test_ssb_trade_validation_pair_is_window_stable() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.trade_by_country_sitc"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["ImpEks", "Land", "SITC"]
    assert validation["limit"] == 20
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "nullstr = [':', '.']" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "Land IN ('00', 'DE', 'US') AND SITC IN ('-', '3')" in sql
        # A pinned month would age out of top(12); pick the newest month instead.
        assert "Tid = (SELECT max(Tid) FROM trade)" in sql
        assert "ORDER BY ImpEks, Land, SITC" in sql
        assert "LIMIT 20" in sql


def test_ssb_trade_discovery_row_is_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    row = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert len(row) == 1
    name, reader, path, layer, reader_options = row[0]
    assert (name, reader, path, layer) == ("trade_by_country_sitc", "read_csv", CSV_URL, None)
    assert json.loads(reader_options) == {"header": True, "nullstr": [":", "."], "columns": COLUMNS}


def test_ssb_trade_reader_options_parse_pxweb_null_markers(tmp_path: Path) -> None:
    # SSB writes ':' (confidential) and '.' (not applicable) in numeric cells.
    csv_path = tmp_path / "08806.csv"
    csv_path.write_bytes(
        b'"ImpEks","Land","SITC","Tid","Verdi"\r\n'
        b'"2","00","-","2026M11",228946951\r\n'
        b'"1","05","-","2025M12",.\r\n'
        b'"1","ZZ","33","2026M11",:\r\n'
    )
    rows = duckdb.connect().execute(
        "SELECT ImpEks, Land, Verdi FROM read_csv(?, header = true, nullstr = [':', '.'], columns = ?) ORDER BY Land",
        [str(csv_path), COLUMNS],
    ).fetchall()
    assert rows == [("2", "00", 228946951), ("1", "05", None), ("1", "ZZ", None)]


def test_ssb_trade_columns_hint_and_warnings() -> None:
    table = _source()["tables"][0]

    assert set(table["columns_hint"]) == set(COLUMNS)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "top(12)" in warnings
    assert "double counts" in warnings
    assert "nullstr" in warnings
    assert "preliminary" in warnings
    assert "800,000" in warnings
    assert "%2a" in warnings
