from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dst.statbank.housing"
NAMESPACE = "odd.dst_statbank.latest"
EJ56_URL = (
    "https://api.statbank.dk/v1/data/EJ56/BULK?lang=en&valuePresentation=Code"
    "&OMR%C3%85DE=%2A&EJENDOMSKATE=%2A&TAL=%2A&Tid=%2A"
)
EJEN77_URL = (
    "https://api.statbank.dk/v1/data/EJEN77/BULK?lang=en&valuePresentation=Code"
    "&OMR%C3%85DE=%2A&EJENDOMSKATE=%2A&BN%C3%98GLE=%2A&OVERDRAG=1&Tid=%2A"
)
TABLES = {
    "property_price_index_quarterly": EJ56_URL,
    "property_sales_quarterly": EJEN77_URL,
}
COLUMNS = {
    "property_price_index_quarterly": ["area", "property_category", "unit", "quarter", "value"],
    "property_sales_quarterly": ["area", "property_category", "key_figure", "transfer_type", "quarter", "value"],
}
RENAMES = {
    "property_price_index_quarterly": '"OMRÅDE" AS area, EJENDOMSKATE AS property_category, TAL AS unit, TID AS quarter',
    "property_sales_quarterly": (
        '"OMRÅDE" AS area, EJENDOMSKATE AS property_category, "BNØGLE" AS key_figure, '
        "OVERDRAG AS transfer_type, TID AS quarter"
    ),
}
# Explicit schemas: codes stay VARCHAR (leading zeros), INDHOLD is DOUBLE with '..' as NULL.
# TRY_CAST over all_varchar is not an option: DuckDB pushes the cast into the CSV reader.
READER_COLUMNS = {
    "property_price_index_quarterly": (
        "{'OMRÅDE': 'VARCHAR', 'EJENDOMSKATE': 'VARCHAR', 'TAL': 'VARCHAR', 'TID': 'VARCHAR', 'INDHOLD': 'DOUBLE'}"
    ),
    "property_sales_quarterly": (
        "{'OMRÅDE': 'VARCHAR', 'EJENDOMSKATE': 'VARCHAR', 'BNØGLE': 'VARCHAR', 'OVERDRAG': 'VARCHAR', "
        "'TID': 'VARCHAR', 'INDHOLD': 'DOUBLE'}"
    ),
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_dst_statbank_housing_is_a_keyless_attribution_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.dst.dk/en/presse/kildeangivelse"
    assert "Statistics Denmark" in source["authority"]
    assert "StatBank.dk/EJ56 and StatBank.dk/EJEN77" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == EJ56_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_dst_statbank_housing_shares_namespace_with_other_dst_sources_without_colliding() -> None:
    registry = load_registry(REGISTRY_PATH)
    housing_refs = {table["ref"] for table in _source()["tables"]}
    siblings = [
        source for source in registry["sources"]
        if source["id"].startswith("dst.statbank.") and source["id"] != SOURCE_ID
    ]
    assert {source["id"] for source in siblings} >= {"dst.statbank.crime", "dst.statbank.trade"}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] == NAMESPACE
        assert not housing_refs & {table["ref"] for table in sibling["tables"]}


def test_dst_statbank_housing_urls_are_percent_encoded() -> None:
    # A literal * makes DuckDB treat the HTTP URL as a glob; Å/Ø must be URL-encoded.
    for url in TABLES.values():
        assert "*" not in url
        assert "Å" not in url and "Ø" not in url
        assert "OMR%C3%85DE=%2A" in url and "EJENDOMSKATE=%2A" in url and "Tid=%2A" in url
    assert "TAL=%2A" in EJ56_URL
    # The sales facade is pinned to ordinary free trade to keep the read at ~9 MB.
    assert "BN%C3%98GLE=%2A&OVERDRAG=1" in EJEN77_URL


def test_dst_statbank_housing_discovery_rows_are_safe_sql_facades() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_SOURCE_SQL_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_SOURCE_SQL_TOKENS
        assert path.startswith(f"SELECT {RENAMES[table_id]}, INDHOLD AS value FROM read_csv(")
        assert path.endswith(
            f"read_csv('{TABLES[table_id]}', delim = chr(59), header = true, "
            f"columns = {READER_COLUMNS[table_id]}, nullstr = '..')"
        )
        assert "all_varchar" not in path and "TRY_CAST" not in path


def test_dst_statbank_housing_price_index_facade_nulls_dots_and_keeps_codes(tmp_path: Path) -> None:
    # StatBank BULK: semicolon CSV, CRLF, '..' for not-available cells, codes with leading zeros.
    csv_path = tmp_path / "EJ56.csv"
    csv_path.write_bytes(
        (
            "OMRÅDE;EJENDOMSKATE;TAL;TID;INDHOLD\r\n"
            "000;0111;100;2026K2;115.3\r\n"
            "01;0801;100;2026K2;..\r\n"
            "084;2103;310;2026K1;-1.2\r\n"
            "01;0111;210;1992K1;..\r\n"
        ).encode()
    )
    path = _discovery_rows()["property_price_index_quarterly"][2]
    local_sql = path.replace(EJ56_URL, str(csv_path)).replace("delim = chr(59)", "delim = ';'")
    result = duckdb.connect().execute(local_sql + " ORDER BY ALL")

    assert [d[0] for d in result.description] == COLUMNS["property_price_index_quarterly"]
    assert [str(d[1]) for d in result.description] == ["VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "DOUBLE"]
    assert result.fetchall() == [
        ("000", "0111", "100", "2026K2", 115.3),
        ("01", "0111", "210", "1992K1", None),
        ("01", "0801", "100", "2026K2", None),
        ("084", "2103", "310", "2026K1", -1.2),
    ]


def test_dst_statbank_housing_sales_facade_nulls_dots_and_keeps_codes(tmp_path: Path) -> None:
    csv_path = tmp_path / "EJEN77.csv"
    csv_path.write_bytes(
        (
            "OMRÅDE;EJENDOMSKATE;BNØGLE;OVERDRAG;TID;INDHOLD\r\n"
            "000;0111;1;1;2026K2;15273\r\n"
            "000;0111;3;1;2026K2;3209\r\n"
            "000;0111;4;1;2026K2;..\r\n"
            "01;0509;5;1;2026K2;1265\r\n"
        ).encode()
    )
    path = _discovery_rows()["property_sales_quarterly"][2]
    local_sql = path.replace(EJEN77_URL, str(csv_path)).replace("delim = chr(59)", "delim = ';'")
    result = duckdb.connect().execute(local_sql + " ORDER BY ALL")

    assert [d[0] for d in result.description] == COLUMNS["property_sales_quarterly"]
    assert result.fetchall() == [
        ("000", "0111", "1", "1", "2026K2", 15273.0),
        ("000", "0111", "3", "1", "2026K2", 3209.0),
        ("000", "0111", "4", "1", "2026K2", None),
        ("01", "0509", "5", "1", "2026K2", 1265.0),
    ]


def test_dst_statbank_housing_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    expected_where = {
        "property_price_index_quarterly": (
            "WHERE quarter IN ('2026K1', '2026K2') AND unit = '100' AND area IN ('000', '01')"
        ),
        "property_sales_quarterly": (
            "WHERE area = '000' AND property_category IN ('0111', '2103') AND key_figure IN ('1', '3') "
            "AND quarter IN ('2026K1', '2026K2')"
        ),
    }
    expected_limit = {"property_price_index_quarterly": 12, "property_sales_quarterly": 8}
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        # Statistics Denmark republishes the BULK CSV in place every quarter, so latest floats.
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == expected_limit[table_id]

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "read_csv" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        # The control query wraps the same facade SELECT with a literal ';' delimiter.
        facade = rows[table_id][2].replace("delim = chr(59)", "delim = ';'")
        assert f"FROM ({facade})\n" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            return select + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)
        assert expected_where[table_id] in odd_sql
        assert f"LIMIT {expected_limit[table_id]};" in odd_sql
        assert ", ".join(validation["order_by"]) in odd_sql


def test_dst_statbank_housing_warnings_cover_property_pitfalls() -> None:
    tables = _tables()
    index = "\n".join(tables["property_price_index_quarterly"]["warnings"]).casefold()
    assert "2022 = 100" in index
    assert "four quarters are preliminary" in index
    assert "pin unit" in index
    assert "%2a" in index and "omr%c3%85de" in index
    assert "ssb.statbank.housing" in index and "hmlr.ukhpi" in index
    assert "1,818" in index

    sales = "\n".join(tables["property_sales_quarterly"]["warnings"]).casefold()
    assert "never sum or average across key_figure" in sales
    assert "dkk thousand" in sales
    assert "overdrag=1" in sales and "1,020,510" in sales
    assert "data break between 2022k1 and 2022k2" in sales
    assert "hierarchical" in sales
    assert "%2a" in sales and "bn%c3%98gle" in sales
    assert "property_price_index_quarterly" in sales
    assert "pinned to '1'" in tables["property_sales_quarterly"]["columns_hint"]["transfer_type"]
