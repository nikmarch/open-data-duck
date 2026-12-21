from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dst.statbank.folketing"
NAMESPACE = "odd.dst_statbank.latest"
BULK = "https://api.statbank.dk/v1/data/{table}/BULK?lang=en&valuePresentation=Code&{dims}"
TABLES = {
    # table id -> (StatBank table, dims query, columns)
    "folketing_municipality": (
        "FVKOM",
        "VALRES=%2A&OMR%C3%85DE=%2A&Tid=%2A",
        {"VALRES": "VARCHAR", "OMRÅDE": "VARCHAR", "TID": "VARCHAR", "INDHOLD": "BIGINT"},
    ),
    "folketing_2026_polling_districts": (
        "FV26TOTA",
        "VALRES=%2A&OMR%C3%85DE=%2A&Tid=%2A",
        {"VALRES": "VARCHAR", "OMRÅDE": "VARCHAR", "TID": "VARCHAR", "INDHOLD": "BIGINT"},
    ),
    "folketing_2026_candidates": (
        "FV26KAND",
        "OPKANDIDAT=%2A&VALRES=%2A&PARTI=%2A&OMR%C3%85DE=%2A&Tid=%2A",
        {
            "OPKANDIDAT": "VARCHAR",
            "VALRES": "VARCHAR",
            "PARTI": "VARCHAR",
            "OMRÅDE": "VARCHAR",
            "TID": "VARCHAR",
            "INDHOLD": "BIGINT",
        },
    ),
    "folketing_turnout": (
        "FVPCT",
        "VALRES=%2A&Tid=%2A",
        {"VALRES": "VARCHAR", "TID": "VARCHAR", "INDHOLD": "DOUBLE"},
    ),
}
URLS = {table_id: BULK.format(table=statbank, dims=dims) for table_id, (statbank, dims, _) in TABLES.items()}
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


def test_dst_statbank_folketing_is_a_keyless_attribution_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.dst.dk/en/presse/kildeangivelse"
    assert "Statistics Denmark" in source["authority"]
    for statbank_table in ("FVKOM", "FV26TOTA", "FV26KAND", "FVPCT"):
        assert statbank_table in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-statbank-api-bulk-csv"
    assert source["release"]["latest"]["url"] == URLS["folketing_municipality"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_dst_statbank_folketing_urls_are_percent_encoded() -> None:
    # A literal * makes DuckDB treat the HTTP URL as a glob; Å must be URL-encoded.
    for url in URLS.values():
        assert "*" not in url
        assert "Å" not in url
        assert "=%2A" in url
    for table_id in ("folketing_municipality", "folketing_2026_polling_districts", "folketing_2026_candidates"):
        assert "OMR%C3%85DE=%2A" in URLS[table_id]
    assert "OMR" not in URLS["folketing_turnout"]


def test_dst_statbank_folketing_tables_share_the_dst_namespace() -> None:
    for table_id, (_, _, columns) in TABLES.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert set(table["columns_hint"]) == set(columns)


def test_dst_statbank_folketing_validation_pairs_match() -> None:
    expected_filters = {
        "folketing_municipality": (
            "WHERE \"OMRÅDE\" IN ('101', '751') AND TID = '2026' AND VALRES IN ('5891', '5903')",
            'ORDER BY "OMRÅDE", VALRES',
            ["OMRÅDE", "VALRES"],
            4,
        ),
        "folketing_2026_polling_districts": (
            "WHERE \"OMRÅDE\" = '0' AND VALRES IN ('GYLD_IALT', 'VAELG', '5891')",
            "ORDER BY VALRES",
            ["VALRES"],
            3,
        ),
        "folketing_2026_candidates": (
            "WHERE OPKANDIDAT IN ('1003373', '1003238')",
            "ORDER BY OPKANDIDAT",
            ["OPKANDIDAT"],
            2,
        ),
        "folketing_turnout": (
            "WHERE TID IN ('1971', '2026')",
            "ORDER BY TID, VALRES",
            ["TID", "VALRES"],
            6,
        ),
    }
    for table_id, (where, order, order_by, limit) in expected_filters.items():
        table = _table(table_id)
        [validation] = table["validations"]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit
        assert f"'{URLS[table_id]}'" in validation["direct_sql"]
        assert "delim = ';'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert where in sql
            assert order in sql
            assert f"LIMIT {limit}" in sql


def test_dst_statbank_folketing_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    # Native validation rejects any semicolon, so the delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(TABLES)
    for name, reader, path, layer, reader_options in rows:
        _, _, columns = TABLES[name]
        assert (reader, path, layer) == ("read_csv", URLS[name], None)
        assert json.loads(reader_options) == {"delim": ";", "header": True, "columns": columns}


def test_dst_statbank_folketing_reader_options_keep_codes_as_text(tmp_path: Path) -> None:
    # StatBank BULK: semicolon CSV, UTF-8 header with Å, CRLF line endings. Area code '0'
    # (All Denmark) and 7-digit candidate codes must stay VARCHAR.
    csv_path = tmp_path / "FV26TOTA.csv"
    csv_path.write_bytes(
        "VALRES;OMRÅDE;TID;INDHOLD\r\nGYLD_IALT;0;2026;3567625\r\n1003373;0;2026;41721\r\n5891;1058;2026;726\r\n".encode()
    )
    rows = duckdb.connect().execute(
        "SELECT * FROM read_csv(?, delim = ';', header = true, columns = ?) ORDER BY ALL",
        [str(csv_path), TABLES["folketing_2026_polling_districts"][2]],
    ).fetchall()
    assert rows == [
        ("1003373", "0", "2026", 41721),
        ("5891", "1058", "2026", 726),
        ("GYLD_IALT", "0", "2026", 3567625),
    ]

    pct_path = tmp_path / "FVPCT.csv"
    pct_path.write_bytes("VALRES;TID;INDHOLD\r\nSTEMPCT;1971;87.16\r\nUGYLPCT;2026;1.29\r\n".encode())
    rows = duckdb.connect().execute(
        "SELECT * FROM read_csv(?, delim = ';', header = true, columns = ?) ORDER BY ALL",
        [str(pct_path), TABLES["folketing_turnout"][2]],
    ).fetchall()
    assert rows == [("STEMPCT", "1971", 87.16), ("UGYLPCT", "2026", 1.29)]


def test_dst_statbank_folketing_warnings_cover_the_traps() -> None:
    municipality = "\n".join(_table("folketing_municipality")["warnings"]).casefold()
    assert "never sum all rows" in municipality
    assert "sparse" in municipality and "means 0" in municipality
    assert "no all denmark" in municipality
    assert "%2a" in municipality
    assert "ssb.statbank.storting" in municipality and "kiesraad.tweede_kamer" in municipality

    polling = "\n".join(_table("folketing_2026_polling_districts")["warnings"]).casefold()
    assert "hierarchy nests" in polling
    assert "personal votes" in polling and "already included" in polling
    assert "2026 only" in polling

    candidates = "\n".join(_table("folketing_2026_candidates")["warnings"]).casefold()
    assert "list votes" in candidates
    assert "faroese" in candidates and "greenlandic" in candidates

    turnout = "\n".join(_table("folketing_turnout")["warnings"]).casefold()
    assert "percentages" in turnout and "not fractions" in turnout
