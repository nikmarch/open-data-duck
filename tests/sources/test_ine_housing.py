from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ine.housing"
NAMESPACE = "odd.ine.latest"
CSV_BASE = "https://www.ine.es/jaxiT3/files/t/en/csv_bdsc/"
INE_TABLES = {
    "house_price_index_quarterly": "79563",
    "dwelling_sales_by_province_monthly": "6150",
}
COLUMNS = {
    "house_price_index_quarterly": ["region", "index_type", "measure", "period", "year", "quarter", "value"],
    "dwelling_sales_by_province_monthly": ["region", "province", "dwelling_type", "period", "year", "month", "sales"],
}
VALUE_CAST = {
    # IPV uses a decimal comma; ETDP uses a dot thousands separator.
    "house_price_index_quarterly": "TRY_CAST(replace(Total, ',', '.') AS DOUBLE) AS value",
    "dwelling_sales_by_province_monthly": "TRY_CAST(replace(Total, '.', '') AS BIGINT) AS sales",
}
BLOCKED_TOKENS = {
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


def test_ine_housing_is_a_keyless_free_reuse_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Instituto Nacional de Estadística (INE), Spain")
    assert "Índice de Precios de Vivienda" in source["authority"]
    assert "Transmisiones de Derechos de la Propiedad" in source["authority"]
    # INE's own legal notice (free re-use with source + last-update date), not a CC licence.
    assert source["license_url"].startswith("https://www.ine.es/ss/Satellite?")
    assert "cid=1254735849170" in source["license_url"]
    assert source["attribution"].startswith("Source: INE website: www.ine.es")
    # The licence requires the last-update date of each table.
    assert "table 79563, last updated 2026-12-04" in source["attribution"]
    assert "table 6150, last updated 2026-12-16" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{CSV_BASE}79563.csv"
    # Shares the odd.ine.latest namespace with ine.convictions; table ids must not collide.
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(INE_TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ine_housing_does_not_collide_with_ine_convictions_tables() -> None:
    registry = load_registry(REGISTRY_PATH)
    ine_sources = [source for source in registry["sources"] if source.get("discovery", {}).get("namespace") == NAMESPACE]
    assert {source["id"] for source in ine_sources} >= {"ine.convictions", SOURCE_ID}
    refs = [table["ref"] for source in ine_sources for table in source["tables"]]
    assert len(refs) == len(set(refs))


def test_ine_housing_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(INE_TABLES)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert (
            f"read_csv('{CSV_BASE}{INE_TABLES[table_id]}.csv', delim = chr(59), header = true, all_varchar = true)"
            in path
        )
        assert VALUE_CAST[table_id] in path
        assert "Periodo AS period" in path
        assert "TRY_CAST(left(Periodo, 4) AS INTEGER) AS year" in path


def test_ine_house_price_index_parses_decimal_comma_and_roman_quarters() -> None:
    path = _discovery_rows()["house_price_index_quarterly"][2]
    # Swap the remote read_csv (always the last clause) for raw INE-shaped rows:
    # decimal comma, Roman-numeral quarter, NULL national region, empty suppressed cell.
    sample = (
        "(VALUES "
        "('Nacional', NULL, 'General', 'Index', '2026QIII', '114,039'), "
        "('Nacional', '13 Madrid, Comunidad de', 'General', 'Annual variation', '2025QIV', '12,9'), "
        "('Nacional', '09 Cataluña', 'Second-hand dwelling', 'Index', '2014QI', '52,921'), "
        "('Nacional', '18 Ceuta', 'New dwelling', 'Index', '2007QII', NULL)"
        ') AS t("National Total", "Autonomous Communities and Cities", "Index type", "Indices and rates", Periodo, Total)'
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    result = duckdb.connect().execute(local_sql)

    assert [d[0] for d in result.description] == COLUMNS["house_price_index_quarterly"]
    assert [str(d[1]) for d in result.description][3:] == ["VARCHAR", "INTEGER", "INTEGER", "DOUBLE"]
    assert result.fetchall() == [
        (None, "General", "Index", "2026QIII", 2026, 3, 114.039),
        ("13 Madrid, Comunidad de", "General", "Annual variation", "2025QIV", 2025, 4, 12.9),
        ("09 Cataluña", "Second-hand dwelling", "Index", "2014QI", 2014, 1, 52.921),
        ("18 Ceuta", "New dwelling", "Index", "2007QII", 2007, 2, None),
    ]


def test_ine_dwelling_sales_facade_parses_dot_thousands_and_subtotals(tmp_path: Path) -> None:
    # INE jaxiT3 CSV: UTF-8 BOM, semicolon delimiter, dot thousands separator, CRLF,
    # national / regional subtotal rows with empty geography cells.
    csv_path = tmp_path / "6150.csv"
    csv_path.write_bytes(
        b"\xef\xbb\xbf"
        + "National Total;Autonomous Communities and Cities;Provinces;Regime and state;Periodo;Total\r\n"
        "National Total;;;Dwellings: Total;2026M10;52.172\r\n"
        "National Total;13 Madrid, Comunidad de;;Dwellings: Total;2026M10;5.681\r\n"
        "National Total;13 Madrid, Comunidad de;28 Madrid;Protected dwelling;2026M10;278\r\n"
        "National Total;09 Cataluña;08 Barcelona;New dwelling;2007M01;1.465\r\n".encode()
    )
    path = _discovery_rows()["dwelling_sales_by_province_monthly"][2]
    local_sql = path.replace(f"{CSV_BASE}6150.csv", str(csv_path)).replace("delim = chr(59)", "delim = ';'")
    result = duckdb.connect().execute(local_sql)

    assert [d[0] for d in result.description] == COLUMNS["dwelling_sales_by_province_monthly"]
    assert result.fetchall() == [
        (None, None, "Dwellings: Total", "2026M10", 2026, 10, 52172),
        ("13 Madrid, Comunidad de", None, "Dwellings: Total", "2026M10", 2026, 10, 5681),
        ("13 Madrid, Comunidad de", "28 Madrid", "Protected dwelling", "2026M10", 2026, 10, 278),
        ("09 Cataluña", "08 Barcelona", "New dwelling", "2007M01", 2007, 1, 1465),
    ]


def test_ine_housing_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        # INE republishes the same table id in place every quarter/month, so latest floats.
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == 10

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


def test_ine_housing_warnings_cover_housing_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "Cite the last-update date" in warnings
        assert "Smoke sample on 2026-12-22" in warnings
    ipv = "\n".join(tables["house_price_index_quarterly"]["warnings"])
    assert "always filter measure" in ipv
    assert "Base 2025 = 100" in ipv and "25171" in ipv
    assert "Roman numerals" in ipv and "order by year, quarter" in ipv
    assert "1,264 rows have NULL value" in ipv and "Ceuta" in ipv
    assert "region IS NULL is the Spain national total" in ipv
    etdp = "\n".join(tables["dwelling_sales_by_province_monthly"]["warnings"])
    assert "province IS NOT NULL" in etdp
    assert "Never sum across dwelling_type" in etdp
    assert "provisional" in etdp
    assert "6149" in etdp and "6146" in etdp
