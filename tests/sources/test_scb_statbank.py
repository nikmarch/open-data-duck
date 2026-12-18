from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "scb.statbank"
NAMESPACE = "odd.scb_statbank.latest"
CSV_URL = (
    "https://statistikdatabasen.scb.se/api/v2/tables/TAB1169/data?lang=en&outputFormat=csv"
    "&outputFormatParams=UseCodes&valueCodes%5BRegion%5D=%2A&valueCodes%5BFastighetstyp%5D=%2A"
    "&valueCodes%5BContentsCode%5D=%2A&valueCodes%5BTid%5D=%2A"
    "&stub=Region,Fastighetstyp,Tid&heading=ContentsCode"
)
COLUMNS = {
    "Region": "VARCHAR",
    "Fastighetstyp": "VARCHAR",
    "Tid": "VARCHAR",
    "BO0501C1": "BIGINT",
    "BO0501C2": "BIGINT",
    "BO0501C3": "BIGINT",
    "BO0501C4": "DOUBLE",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_scb_statbank_is_a_cc0_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "Statistics Sweden" in source["authority"]
    assert "TAB1169" in source["attribution"] and "CC0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["sold_one_two_dwelling_buildings"]


def test_scb_statbank_url_is_percent_encoded_and_under_cell_limit() -> None:
    # A literal * makes DuckDB treat the HTTP URL as a glob.
    assert "*" not in CSV_URL
    assert "[" not in CSV_URL and "]" not in CSV_URL
    assert "statistikdatabasen.scb.se/api/v2/" in CSV_URL
    # PxWebApi maxDataCells = 150,000; 312 regions x 2 types x 45 years x 4 measures fits in one GET.
    assert 312 * 2 * 45 * 4 < 150_000


def test_scb_statbank_validation_pair_matches() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.sold_one_two_dwelling_buildings"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Region", "Tid"]
    assert validation["limit"] == 10
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "nullstr = '..'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "Region IN ('00', '0180', '1280', '1480') AND Fastighetstyp = '220' AND Tid IN ('2000', '2024')" in sql
        assert "ORDER BY Region, Tid" in sql
        assert "LIMIT 10" in sql


def test_scb_statbank_discovery_row_is_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    row = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert len(row) == 1
    name, reader, path, layer, reader_options = row[0]
    assert (name, reader, path, layer) == ("sold_one_two_dwelling_buildings", "read_csv", CSV_URL, None)
    assert json.loads(reader_options) == {"header": True, "nullstr": "..", "columns": COLUMNS}


def test_scb_statbank_reader_options_parse_suppressed_cells(tmp_path: Path) -> None:
    # SCB writes '..' for suppressed cells in every measure column.
    csv_path = tmp_path / "TAB1169.csv"
    csv_path.write_bytes(
        b'"Region","Fastighetstyp","Tid","BO0501C1","BO0501C2","BO0501C3","BO0501C4"\r\n'
        b'"00","220","2024",52797,3758,2967,1.33\r\n'
        b'"0117","220","1981",..,..,..,..\r\n'
    )
    rows = duckdb.connect().execute(
        "SELECT * FROM read_csv(?, header = true, nullstr = '..', columns = ?) ORDER BY Region",
        [str(csv_path), COLUMNS],
    ).fetchall()
    assert rows == [
        ("00", "220", "2024", 52797, 3758, 2967, 1.33),
        ("0117", "220", "1981", None, None, None, None),
    ]


def test_scb_statbank_columns_hint_and_warnings() -> None:
    table = _source()["tables"][0]

    assert set(table["columns_hint"]) == set(COLUMNS)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "nominal" in warnings
    assert "nullstr" in warnings
    assert "double counts" in warnings
    assert "150,000" in warnings
    assert "%2a" in warnings
    assert "boundaries" in warnings
