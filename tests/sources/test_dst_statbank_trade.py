from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dst.statbank.trade"
NAMESPACE = "odd.dst_statbank.latest"
LIVE_URL = (
    "https://api.statbank.dk/v1/data/SITC2R4/BULK?lang=en&valuePresentation=Code"
    "&SITC=%2A&LAND=%2A&INDUD=%2A&UHBEGREB=%2A&Tid=%2A"
)
ARCHIVE_URL = (
    "https://api.statbank.dk/v1/data/SITC2R4M/BULK?lang=en&valuePresentation=Code"
    "&SITC=%2A&LAND=%2A&INDUD=%2A&Tid=%2A"
)
LIVE_COLUMNS = {
    "SITC": "VARCHAR",
    "LAND": "VARCHAR",
    "INDUD": "VARCHAR",
    "UHBEGREB": "VARCHAR",
    "TID": "VARCHAR",
    "INDHOLD": "BIGINT",
}
ARCHIVE_COLUMNS = {key: value for key, value in LIVE_COLUMNS.items() if key != "UHBEGREB"}
TABLES = {
    "sitc_partner_monthly": (LIVE_URL, LIVE_COLUMNS),
    "sitc_partner_monthly_2007_2021": (ARCHIVE_URL, ARCHIVE_COLUMNS),
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_dst_statbank_trade_is_a_keyless_attribution_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.dst.dk/en/presse/kildeangivelse"
    assert "Statistics Denmark" in source["authority"]
    assert "StatBank.dk/SITC2R4 and StatBank.dk/SITC2R4M" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == LIVE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_dst_statbank_trade_shares_namespace_with_crime_without_colliding() -> None:
    registry = load_registry(REGISTRY_PATH)
    crime = next(source for source in registry["sources"] if source["id"] == "dst.statbank.crime")
    assert crime["discovery"]["namespace"] == NAMESPACE
    crime_refs = {table["ref"] for table in crime["tables"]}
    trade_refs = {table["ref"] for table in _source()["tables"]}
    assert not crime_refs & trade_refs


def test_dst_statbank_trade_urls_are_percent_encoded() -> None:
    # A literal * makes DuckDB treat the HTTP URL as a glob.
    for url in (LIVE_URL, ARCHIVE_URL):
        assert "*" not in url
        assert "Tid=%2A" in url and "SITC=%2A" in url and "LAND=%2A" in url
    assert "UHBEGREB=%2A" in LIVE_URL
    assert "UHBEGREB" not in ARCHIVE_URL


def test_dst_statbank_trade_validation_pairs_match() -> None:
    expected_where = {
        "sitc_partner_monthly": (
            "WHERE SITC = 'TOT' AND LAND = 'US' AND UHBEGREB = 'GP' AND TID IN ('2026M09', '2026M10')"
        ),
        "sitc_partner_monthly_2007_2021": "WHERE SITC = 'TOT' AND LAND = 'US' AND TID IN ('2021M11', '2021M12')",
    }
    for table_id, (url, columns) in TABLES.items():
        table = _table(table_id)
        [validation] = table["validations"]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["INDUD", "TID"]
        assert validation["limit"] == 4
        assert f"'{url}'" in validation["direct_sql"]
        assert "delim = ';'" in validation["direct_sql"]
        for column in columns:
            assert f"'{column}': '{columns[column]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert expected_where[table_id] in sql
            assert "ORDER BY INDUD, TID" in sql
            assert "LIMIT 4" in sql


def test_dst_statbank_trade_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    # Native validation rejects any semicolon, so the delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(TABLES)
    for name, reader, path, layer, reader_options in rows:
        url, columns = TABLES[name]
        assert (reader, path, layer) == ("read_csv", url, None)
        assert json.loads(reader_options) == {"delim": ";", "header": True, "columns": columns}


def test_dst_statbank_trade_reader_options_keep_leading_zeros_and_flow_codes(tmp_path: Path) -> None:
    # StatBank BULK: semicolon CSV, CRLF line endings; SITC '03' and INDUD '1' must stay text.
    csv_path = tmp_path / "SITC2R4.csv"
    csv_path.write_bytes(
        (
            "SITC;LAND;INDUD;UHBEGREB;TID;INDHOLD\r\n"
            "TOT;US;1;GP;2026M10;3403243\r\n"
            "03;DE;2;ES;2026M09;437868\r\n"
            "33;CZ;2;GP;2022M03;-12\r\n"
            "0H;W1;1;GP;2026M10;0\r\n"
        ).encode()
    )
    rows = duckdb.connect().execute(
        "SELECT * FROM read_csv(?, delim = ';', header = true, columns = ?) ORDER BY ALL",
        [str(csv_path), LIVE_COLUMNS],
    ).fetchall()
    assert rows == [
        ("03", "DE", "2", "ES", "2026M09", 437868),
        ("0H", "W1", "1", "GP", "2026M10", 0),
        ("33", "CZ", "2", "GP", "2022M03", -12),
        ("TOT", "US", "1", "GP", "2026M10", 3403243),
    ]


def test_dst_statbank_trade_archive_reader_options_have_no_principle_column(tmp_path: Path) -> None:
    csv_path = tmp_path / "SITC2R4M.csv"
    csv_path.write_bytes(
        "SITC;LAND;INDUD;TID;INDHOLD\r\nTOT;US;1;2021M12;2779358\r\nTOT;US;2;2021M12;6072342\r\n".encode()
    )
    rows = duckdb.connect().execute(
        "SELECT * FROM read_csv(?, delim = ';', header = true, columns = ?) ORDER BY ALL",
        [str(csv_path), ARCHIVE_COLUMNS],
    ).fetchall()
    assert rows == [
        ("TOT", "US", "1", "2021M12", 2779358),
        ("TOT", "US", "2", "2021M12", 6072342),
    ]


def test_dst_statbank_trade_columns_hint_and_warnings() -> None:
    live = _table("sitc_partner_monthly")
    assert set(live["columns_hint"]) == set(LIVE_COLUMNS)
    live_warnings = "\n".join(live["warnings"]).casefold()
    assert "double counts" in live_warnings
    assert "gp" in live_warnings and "es" in live_warnings
    assert "world total" in live_warnings
    assert "%2a" in live_warnings
    assert "sitc_partner_monthly_2007_2021" in live_warnings
    assert "eurostat.comext.ds-045409" in live_warnings
    assert "world total" in live["columns_hint"]["LAND"].casefold()

    archive = _table("sitc_partner_monthly_2007_2021")
    assert set(archive["columns_hint"]) == set(ARCHIVE_COLUMNS)
    archive_warnings = "\n".join(archive["warnings"]).casefold()
    assert "no w1" in archive_warnings
    assert "static archive" in archive_warnings
    assert "2007m01-2021m12" in archive_warnings
    assert "%2a" in archive_warnings
