from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ssb.statbank.housing"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
FULL_CUBE = (
    "/data?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
    "&valueCodes%5BRegion%5D=%2A&valueCodes%5BBoligtype%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
    "&valueCodes%5BTid%5D=%2A&stub=Region,Boligtype,Tid&heading=ContentsCode"
)
CSV_URLS = {
    "dwelling_price_index_quarterly": API + "07221" + FULL_CUBE,
    "price_per_sqm_quarterly": API + "14310" + FULL_CUBE,
    "price_per_sqm_annual_2002_2024": API + "06035" + FULL_CUBE,
}
# price_per_sqm_quarterly is read through open_data_api_query (issue #1432): one {dim}
# variable per query dimension, filled from the user's WHERE; ContentsCode stays fixed.
API_TABLE = "price_per_sqm_quarterly"
API_TEMPLATE = (
    API + "14310/data?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
    "&valueCodes%5BRegion%5D={Region}&valueCodes%5BBoligtype%5D={Boligtype}&valueCodes%5BContentsCode%5D=%2A"
    "&valueCodes%5BTid%5D={Tid}&stub=Region,Boligtype,Tid&heading=ContentsCode"
)
PRICE_COLUMNS = {"Region": "VARCHAR", "Boligtype": "VARCHAR", "Tid": "VARCHAR", "KvPris": "BIGINT", "Omsetninger": "BIGINT"}
COLUMNS = {
    "dwelling_price_index_quarterly": {
        "Region": "VARCHAR", "Boligtype": "VARCHAR", "Tid": "VARCHAR", "Boligindeks": "DOUBLE", "SesJustBoligindeks": "DOUBLE",
    },
    "price_per_sqm_quarterly": PRICE_COLUMNS,
    "price_per_sqm_annual_2002_2024": PRICE_COLUMNS,
}
NULLSTR = ["..", ".", ":"]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _registry() -> dict:
    return load_registry(REGISTRY_PATH)


def _source() -> dict:
    return next(source for source in _registry()["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / ORDER BY / LIMIT)."""
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_ssb_housing_is_a_cc_by_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "Statistics Norway" in source["authority"]
    for table_number in ("07221", "14310", "06035"):
        assert table_number in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "2026-10-12"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(CSV_URLS)


def test_ssb_housing_table_ids_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in _registry()["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))
    assert {f"{NAMESPACE}.{table_id}" for table_id in CSV_URLS} <= set(refs)


def test_ssb_housing_urls_are_percent_encoded() -> None:
    for url in CSV_URLS.values():
        # A literal * or [ makes DuckDB treat the HTTP URL as a glob.
        assert "*" not in url and "[" not in url and "]" not in url
        assert "outputFormatParams=UseCodes" in url
        assert "heading=ContentsCode" in url


def test_ssb_housing_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(CSV_URLS)
    for name, reader, path, layer, reader_options in rows:
        if name == API_TABLE:
            assert (reader, path, layer, reader_options) == ("open_data_api_query", API_TEMPLATE, None, None)
            continue
        assert (reader, path, layer) == ("read_csv", CSV_URLS[name], None)
        assert json.loads(reader_options) == {"header": True, "nullstr": NULLSTR, "columns": COLUMNS[name]}


def test_ssb_housing_price_per_sqm_quarterly_pushes_where_to_ssb() -> None:
    table = _tables()[API_TABLE]
    api = table["api"]

    assert api["dialect"] == "pxweb"
    assert api["path"] == API_TEMPLATE
    # Every query dimension except the fixed ContentsCode is a filter; codes are text.
    assert api["filters"] == {"Region": {"type": "text"}, "Boligtype": {"type": "text"}, "Tid": {"type": "period"}}
    assert api["columns"] == COLUMNS[API_TABLE]
    assert "{where}" not in api["path"] and ":min}" not in api["path"] and ":max}" not in api["path"]
    for column in api["filters"]:
        assert f"valueCodes%5B{column}%5D={{{column}}}" in api["path"]
    # The validation pair keeps the old fixed-sample selection as its WHERE.
    (validation,) = table["validations"]
    assert "WHERE Region IN ('0', '0301', '4601', '5001') AND Boligtype = '03' AND Tid = '2026K3'" in validation["odd_sql"]
    # The gate's narrow probe must be strictly inside the wide one.
    assert table["pushed_filter"] == {"wide": "Boligtype = '03' AND Tid >= '2026K1'", "narrow": "Boligtype = '03' AND Tid = '2026K3'"}
    warnings = "\n".join(table["warnings"]).casefold()
    assert "where on region, boligtype and tid is sent to ssb" in warnings


def test_ssb_housing_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert set(table["columns_hint"]) == set(COLUMNS[table_id])
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] >= 4
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        # The control query always reads the whole fixed cube with httpfs, also for the API table.
        assert f"'{CSV_URLS[table_id]}'" in direct_sql
        assert "nullstr = ['..', '.', ':']" in direct_sql
        for column, column_type in COLUMNS[table_id].items():
            assert f"'{column}': '{column_type}'" in direct_sql
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "read_csv" not in odd_sql
        assert _after_from(direct_sql) == _after_from(odd_sql)
        assert f"LIMIT {validation['limit']};" in direct_sql
        order_by = ", ".join(validation["order_by"])
        assert f"ORDER BY {order_by}\n" in direct_sql


def test_ssb_housing_reader_options_parse_pxweb_null_markers(tmp_path: Path) -> None:
    # SSB writes '.' (not applicable) and ':' (confidential) in numeric cells;
    # with explicit columns a bare '.' would otherwise fail the BIGINT cast.
    csv_path = tmp_path / "14310.csv"
    csv_path.write_bytes(
        b'"Region","Boligtype","Tid","KvPris","Omsetninger"\r\n'
        b'"0301","03","2026K3",101568,4570\r\n'
        b'"1811","01","2026K3",.,3\r\n'
        b'"2111","02","2026K3",:,:\r\n'
    )
    rows = duckdb.connect().execute(
        "SELECT Region, Tid, KvPris, Omsetninger FROM read_csv(?, header = true, nullstr = ?, columns = ?) ORDER BY Region",
        [str(csv_path), NULLSTR, COLUMNS["price_per_sqm_quarterly"]],
    ).fetchall()
    assert rows == [("0301", "2026K3", 101568, 4570), ("1811", "2026K3", None, 3), ("2111", "2026K3", None, None)]

    index_path = tmp_path / "07221.csv"
    index_path.write_bytes(
        b'"Region","Boligtype","Tid","Boligindeks","SesJustBoligindeks"\r\n'
        b'"TOTAL","00","2026K3",158.3,158.0\r\n'
        b'"001","01","1992K1",19.4,.\r\n'
    )
    rows = duckdb.connect().execute(
        "SELECT Region, Tid, Boligindeks, SesJustBoligindeks FROM read_csv(?, header = true, nullstr = ?, columns = ?) ORDER BY Region",
        [str(index_path), NULLSTR, COLUMNS["dwelling_price_index_quarterly"]],
    ).fetchall()
    assert rows == [("001", "1992K1", 19.4, None), ("TOTAL", "2026K3", 158.3, 158.0)]


def test_ssb_housing_warnings_cover_comparability_nulls_codes_and_break() -> None:
    tables = _tables()

    for table_id, table in tables.items():
        warnings = "\n".join(table["warnings"]).casefold()
        assert "never" in warnings and "sum" in warnings, table_id
        assert "%2a" in warnings, table_id
        assert "smoke sample on 2026-12-20" in warnings, table_id

    index = "\n".join(tables["dwelling_price_index_quarterly"]["warnings"]).casefold()
    assert "not across regions" in index
    assert "seasonally adjusted" in index

    quarterly = "\n".join(tables["price_per_sqm_quarterly"]["warnings"]).casefold()
    assert "too few sales" in quarterly
    assert "reads them as null" in quarterly
    assert "ns 3940:2023" in quarterly

    annual = "\n".join(tables["price_per_sqm_annual_2002_2024"]["warnings"]).casefold()
    assert "closed series" in annual
    assert "ns 3940:2023" in annual
    assert "'1201' -> '4601'" in annual
    assert "'1601' -> '5001' in 2018" in annual
    assert "translation error" in tables["price_per_sqm_annual_2002_2024"]["columns_hint"]["KvPris"]
    assert "'00'" in tables["price_per_sqm_annual_2002_2024"]["columns_hint"]["Boligtype"]
