from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ssb.statbank.crime"
NAMESPACE = "odd.ssb_statbank.latest"
BASE = "https://data.ssb.no/api/pxwebapi/v2/tables/{table}/data?lang=en&outputFormat=csv"
TABLES = {
    "offences_by_type": {
        "statbank": "08484",
        "url": BASE.format(table="08484")
        + "&valueCodes%5BLovbruddKrim%5D=%2A&valueCodes%5BContentsCode%5D=%2A&valueCodes%5BTid%5D=%2A"
        + "&stub=LovbruddKrim,Tid&heading=ContentsCode",
        "dims": ["LovbruddKrim", "Tid"],
        "order_by": ["LovbruddKrim", "Tid"],
        "limit": 9,
        "filter": "LovbruddKrim IN ('1AAAAA-9ZZZZz', '4ACZZZ', '5AAAAA-5ZZZZz')",
    },
    "offences_by_police_district": {
        "statbank": "08485",
        "url": BASE.format(table="08485")
        + "&valueCodes%5BRegion%5D=%2A&valueCodes%5BLovbruddKrim%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
        + "&valueCodes%5BTid%5D=%2A&stub=Region,LovbruddKrim,Tid&heading=ContentsCode",
        "dims": ["Region", "LovbruddKrim", "Tid"],
        "order_by": ["Region", "LovbruddKrim"],
        "limit": 6,
        "filter": "Region IN ('p01-p99', 'p01', 'p07')",
    },
    "offences_by_scene": {
        "statbank": "08486",
        "url": BASE.format(table="08486")
        + "&valueCodes%5BGjerningssted%5D=%2A&valueCodes%5BLovbruddKrim%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
        + "&valueCodes%5BTid%5D=%2A&stub=Gjerningssted,LovbruddKrim,Tid&heading=ContentsCode",
        "dims": ["Gjerningssted", "LovbruddKrim", "Tid"],
        "order_by": ["Gjerningssted", "Tid"],
        "limit": 8,
        "filter": "Gjerningssted IN ('01-99', '01-97', '03', 'KS01')",
    },
}
MEASURES = {"AnmeldteLovbrudd": "BIGINT", "AnmLovbrPer1000": "DOUBLE"}
NULLSTR = [":", ".", ".."]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _columns(table_id: str) -> dict[str, str]:
    return {dim: "VARCHAR" for dim in TABLES[table_id]["dims"]} | MEASURES


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_ssb_crime_is_a_cc_by_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "Statistics Norway" in source["authority"]
    assert "08484/08485/08486" in source["attribution"] and "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == TABLES["offences_by_type"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_ssb_crime_shares_the_ssb_statbank_namespace_without_table_collisions() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs: list[str] = []
    for source in registry["sources"]:
        if source.get("discovery", {}).get("namespace") == NAMESPACE:
            refs.extend(table["ref"] for table in source["tables"])
    assert len(refs) == len(set(refs))
    assert {f"{NAMESPACE}.{table_id}" for table_id in TABLES} <= set(refs)


def test_ssb_crime_urls_are_percent_encoded_whole_table_reads() -> None:
    for table_id, spec in TABLES.items():
        url = spec["url"]
        # A literal * makes DuckDB treat the HTTP URL as a glob.
        assert "*" not in url
        assert "[" not in url and "]" not in url
        assert f"/tables/{spec['statbank']}/data?" in url
        # The full tables are 13.9k / 27.6k / 40.9k rows, far under the 800,000-cell PxWebApi cap,
        # so every dimension is requested whole and no top(n) window is needed.
        assert "top(" not in url
        for dim in spec["dims"]:
            assert f"valueCodes%5B{dim}%5D=%2A" in url
        assert f"&stub={','.join(spec['dims'])}&heading=ContentsCode" in url


def test_ssb_crime_validation_pairs_match_their_table_refs() -> None:
    for table_id, table in _tables().items():
        spec = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert len(table["validations"]) == 1
        validation = table["validations"][0]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == spec["order_by"]
        assert validation["limit"] == spec["limit"]
        assert f"'{spec['url']}'" in validation["direct_sql"]
        assert "nullstr = [':', '.', '..']" in validation["direct_sql"]
        assert "'Tid': 'VARCHAR'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert spec["filter"] in sql
            assert f"ORDER BY {', '.join(spec['order_by'])}" in sql
            assert f"LIMIT {spec['limit']}" in sql


def test_ssb_crime_validation_pairs_pin_years_inside_the_published_range() -> None:
    # The tables are read whole, so pinned years never age out; they only need to exist.
    tables = _tables()
    assert "Tid IN ('2003', '2015', '2025')" in tables["offences_by_type"]["validations"][0]["direct_sql"]
    assert "Tid = '2025'" in tables["offences_by_police_district"]["validations"][0]["direct_sql"]
    assert "Tid IN ('2016', '2025')" in tables["offences_by_scene"]["validations"][0]["direct_sql"]
    # Post-2016 lower-case district codes and the current classification only exist from 2016.
    district_sql = tables["offences_by_police_district"]["validations"][0]["direct_sql"]
    assert "LovbruddKrim IN ('1AAAAA-9ZZZZz', '4AAAAA-4ZZZZz')" in district_sql
    assert "'P01'" not in district_sql


def test_ssb_crime_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(TABLES)
    for name, reader, path, layer, reader_options in rows:
        assert reader == "read_csv"
        assert path == TABLES[name]["url"]
        assert layer is None
        assert json.loads(reader_options) == {"header": True, "nullstr": NULLSTR, "columns": _columns(name)}


def test_ssb_crime_reader_options_parse_pxweb_null_markers(tmp_path: Path) -> None:
    # SSB writes ':' (confidential), '.' (not applicable) and '..' (missing) in numeric cells.
    csv_path = tmp_path / "08485.csv"
    csv_path.write_bytes(
        b'"Region","LovbruddKrim","Tid","AnmeldteLovbrudd","AnmLovbrPer1000"\r\n'
        b'"p01-p99","1AAAAA-9ZZZZz","2025",348508,62.3\r\n'
        b'"p40","1AAAAA-9ZZZZz","2025",71,.\r\n'
        b'"P01","1AAAAA-9ZZZZz","2025",..,..\r\n'
        b'"p99","4ACZZZ","2025",:,:\r\n'
    )
    rows = duckdb.connect().execute(
        "SELECT Region, AnmeldteLovbrudd, AnmLovbrPer1000 FROM read_csv(?, header = true, nullstr = ?, columns = ?) ORDER BY Region",
        [str(csv_path), NULLSTR, _columns("offences_by_police_district")],
    ).fetchall()
    assert rows == [
        ("P01", None, None),
        ("p01-p99", 348508, 62.3),
        ("p40", 71, None),
        ("p99", None, None),
    ]


def test_ssb_crime_columns_hint_and_warnings() -> None:
    for table_id, table in _tables().items():
        assert set(table["columns_hint"]) == set(_columns(table_id))
        assert len(table["ask_for"]) >= 3
        warnings = "\n".join(table["warnings"]).casefold()
        assert "two offence classifications" in warnings
        assert "double counts" in warnings
        assert "nullstr" in warnings
        assert "%2a" in warnings
        assert "june" in warnings
        assert "smoke sample on 2026-12-18" in warnings

    hints = _tables()
    assert "case-sensitive" in hints["offences_by_police_district"]["columns_hint"]["Region"]
    assert "p01" in hints["offences_by_police_district"]["columns_hint"]["Region"]
    assert "P01" in hints["offences_by_police_district"]["columns_hint"]["Region"]
    assert "KS01" in hints["offences_by_scene"]["columns_hint"]["Gjerningssted"]
    assert "4ACZZZ" in hints["offences_by_type"]["columns_hint"]["LovbruddKrim"]
    assert "reporting year" in "\n".join(hints["offences_by_type"]["warnings"]).casefold()
