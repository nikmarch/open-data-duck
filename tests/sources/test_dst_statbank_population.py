from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dst.statbank.population"
NAMESPACE = "odd.dst_statbank.latest"
BULK = "https://api.statbank.dk/v1/data/FOLK1A/BULK?lang=en&valuePresentation=Code&{dims}"
URLS = {
    "population_quarterly": BULK.format(dims="OMR%C3%85DE=%2A&K%C3%98N=%2A&ALDER=IALT&CIVILSTAND=TOT&Tid=%2A"),
    "population_by_age_latest": BULK.format(dims="OMR%C3%85DE=%2A&K%C3%98N=%2A&ALDER=%2A&CIVILSTAND=TOT&Tid=%281%29"),
}
COLUMNS = {
    "OMRÅDE": "VARCHAR",
    "KØN": "VARCHAR",
    "ALDER": "VARCHAR",
    "CIVILSTAND": "VARCHAR",
    "TID": "VARCHAR",
    "INDHOLD": "BIGINT",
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


def test_dst_statbank_population_is_a_keyless_attribution_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.dst.dk/en/presse/kildeangivelse"
    assert "Statistics Denmark" in source["authority"]
    assert "StatBank.dk/FOLK1A" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == URLS["population_quarterly"]
    assert source["release"]["latest"]["method"] == "static-statbank-api-bulk-csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(URLS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_dst_statbank_population_urls_pin_every_mandatory_variable() -> None:
    for url in URLS.values():
        # A literal * makes DuckDB treat the HTTP URL as a glob; Å/Ø must be URL-encoded.
        assert "*" not in url and "(" not in url
        assert "Å" not in url and "Ø" not in url
        assert "OMR%C3%85DE=%2A" in url and "K%C3%98N=%2A" in url
        # BULK answers HTTP 400 EXTRACT-NOTALLOWED when a non-eliminable variable is missing.
        assert "CIVILSTAND=TOT" in url
        assert "valuePresentation=Code" in url
    assert "ALDER=IALT&CIVILSTAND=TOT&Tid=%2A" in URLS["population_quarterly"]
    # Newest period only: StatBank period rule (1), percent-encoded.
    assert "ALDER=%2A&CIVILSTAND=TOT&Tid=%281%29" in URLS["population_by_age_latest"]


def test_dst_statbank_population_row_estimates_are_dated() -> None:
    for table_id in ("population_quarterly", "population_by_age_latest"):
        table = _table(table_id)
        assert table["rows_estimate"] > 0
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_basis"] == "full"


def test_dst_statbank_population_quarterly_validation_pair_matches() -> None:
    table = _table("population_quarterly")
    [validation] = table["validations"]

    assert table["ref"] == f"{NAMESPACE}.population_quarterly"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["area", "quarter"]
    assert validation["limit"] == 10
    assert f"'{URLS['population_quarterly']}'" in validation["direct_sql"]
    assert "delim = ';'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert 'SELECT "OMRÅDE" AS area, "KØN" AS sex, TID AS quarter, INDHOLD AS persons' in sql
        assert "WHERE \"OMRÅDE\" IN ('000', '101', '751') AND \"KØN\" = 'TOT' AND TID IN ('2025K4', '2026K4')" in sql
        assert "ORDER BY area, quarter" in sql
        assert "LIMIT 10" in sql


def test_dst_statbank_population_by_age_validation_pair_matches() -> None:
    table = _table("population_by_age_latest")
    [validation] = table["validations"]

    assert table["ref"] == f"{NAMESPACE}.population_by_age_latest"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["area", "age"]
    assert validation["limit"] == 10
    assert f"'{URLS['population_by_age_latest']}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "WHERE \"OMRÅDE\" IN ('000', '101') AND \"KØN\" = 'TOT' AND ALDER IN ('0', '30', 'IALT')" in sql
        # The quarter floats with each release, so the pair never pins TID.
        assert "TID IN" not in sql and "TID =" not in sql
        assert "ORDER BY area, age" in sql
        assert "LIMIT 10" in sql


def test_dst_statbank_population_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    # Native validation rejects any semicolon, so the delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(URLS)
    for name, reader, path, layer, reader_options in rows:
        assert (reader, path, layer) == ("read_csv", URLS[name], None)
        assert json.loads(reader_options) == {"delim": ";", "header": True, "columns": COLUMNS}


def test_dst_statbank_population_reader_options_keep_leading_zeros(tmp_path: Path) -> None:
    # StatBank BULK: semicolon CSV, UTF-8 header with Å/Ø, CRLF line endings.
    csv_path = tmp_path / "FOLK1A.csv"
    csv_path.write_bytes(
        (
            "OMRÅDE;KØN;ALDER;CIVILSTAND;TID;INDHOLD\r\n"
            "000;TOT;IALT;TOT;2026K4;6044001\r\n"
            "081;2;IALT;TOT;2026K4;297000\r\n"
            "101;TOT;0;TOT;2026K4;9404\r\n"
            "411;2;IALT;TOT;2026K4;34\r\n"
        ).encode()
    )
    rows = duckdb.connect().execute(
        "SELECT * FROM read_csv(?, delim = ';', header = true, columns = ?) ORDER BY ALL",
        [str(csv_path), COLUMNS],
    ).fetchall()
    assert rows == [
        ("000", "TOT", "IALT", "TOT", "2026K4", 6044001),
        ("081", "2", "IALT", "TOT", "2026K4", 297000),
        ("101", "TOT", "0", "TOT", "2026K4", 9404),
        ("411", "2", "IALT", "TOT", "2026K4", 34),
    ]


def test_dst_statbank_population_columns_hint_and_warnings() -> None:
    quarterly = _table("population_quarterly")
    by_age = _table("population_by_age_latest")

    for table in (quarterly, by_age):
        assert set(table["columns_hint"]) == set(COLUMNS)
        warnings = "\n".join(table["warnings"]).casefold()
        assert "000" in warnings and "081-085" in warnings
        assert "%2a" in warnings
        assert "quote them in sql" in warnings
        assert "smoke sample on 2026-12-22" in warnings

    quarterly_warnings = "\n".join(quarterly["warnings"]).casefold()
    assert "triples" in quarterly_warnings
    assert "extract-notallowed" in quarterly_warnings
    assert "dst.statbank.crime" in quarterly_warnings
    assert "eurostat.dissemination-api" in quarterly_warnings and "ssb.statbank.population" in quarterly_warnings

    by_age_warnings = "\n".join(by_age["warnings"]).casefold()
    assert "newest quarter" in by_age_warnings
    assert "try_cast(alder as integer)" in by_age_warnings
    assert "means 0 persons" in by_age_warnings
    assert "tid=yyyykq" in by_age_warnings
