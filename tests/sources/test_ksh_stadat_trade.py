from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ksh.stadat.trade"
NAMESPACE = "odd.ksh_stadat_trade.latest"
URLS = {
    "trade_by_country_annual": "https://www.ksh.hu/stadat_files/kkr/en/kkr0007.csv",
    "trade_by_main_partner_eur": "https://www.ksh.hu/stadat_files/kkr/en/kkr0008.csv",
}
COLUMNS = {
    "trade_by_country_annual": ["flow", "country", "year", "methodology", "value_mn_huf"],
    "trade_by_main_partner_eur": ["flow", "country", "year", "methodology", "value_mn_eur", "value_index_prev_year"],
}
TYPES = {
    "trade_by_country_annual": ["VARCHAR", "VARCHAR", "INTEGER", "VARCHAR", "DOUBLE"],
    "trade_by_main_partner_eur": ["VARCHAR", "VARCHAR", "INTEGER", "VARCHAR", "DOUBLE", "DOUBLE"],
}
READ_OPTIONS = (
    "delim = chr(59), header = false, skip = 1, names = ['country'], all_varchar = true, "
    "encoding = 'windows-1250', null_padding = true"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Minimal Windows-1250 fixtures with the real STADAT layout: a title row, a header
# row whose years repeat once per methodology series, then section / data rows.
KKR0007 = (
    "17.1.1.7. External trade in goods in HUF by countries [at current prices, million HUF];;;;;;\r\n"
    "Country, region;2001;2003;2003;2024;2022;2024\r\n"
    "Imports;;;;;;\r\n"
    "Germany;1 000,5;2 000,0;2 000,0;12 076 334,0;9 000,1;12 100,2\r\n"
    "Bonaire, Sint Eustatius \xe9s Saba;\u2013;\u2013;0,0;\u2013;\u2013;1,5\r\n"
    "Total;9 665 060,0;10 695 408,4;10 695 408,4;53 187 847,1;49 000,0;53 698 155,2\r\n"
    "Exports;;;;;;\u2013\r\n"
    "Germany ;3,0;4,0;4,0;14 500,0;11 000,0;14 600,0\r\n"
    "Total;8 748 170,0;9 643 709,8;9 643 709,8;56 923 328,6;52 000,0;57 126 961,5\r\n"
)
KKR0008 = (
    "17.1.1.8. EUR value and value indices of external trade in goods by main partner countries [at current prices];;;;;;;;;;\r\n"
    "Country, region;2024 Imports value, million EUR;2024 Exports value, million EUR;2024 Balance value, million EUR;"
    "2024 Imports value index, previous year = 100.0%;2024 Exports value index, previous year = 100.0%;"
    "2022 Imports value, million EUR;2022 Exports value, million EUR;2022 Balance value, million EUR;"
    "2022 Imports value index, previous year = 100.0%;2022 Exports value index, previous year = 100.0%;"
    "2025 Imports value, million EUR;2025 Exports value, million EUR;2025 Balance value, million EUR;"
    "2025 Imports value index, previous year = 100.0%;2025 Exports value index, previous year = 100.0%\r\n"
    "Total;134 510,8;143 964,0;9 453,2;95,7;96,2;151 843,5;142 366,6;-9 476,9;..;..;139 974,6;148 697,7;8 723,1;103,1;102,9\r\n"
    "Germany;20 000,0;22 000,0;2 000,0;99,0;98,5;25 000,0;24 000,0;-1 000,0;..;..;30 870,6;37 304,9;6 434,3;100,9;103,7\r\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _local_facade(table_id: str, tmp_path: Path, text: str) -> duckdb.DuckDBPyRelation:
    csv_path = tmp_path / Path(URLS[table_id]).name
    csv_path.write_bytes(text.encode("windows-1250"))
    path = _discovery_rows()[table_id][2]
    assert f"read_csv('{URLS[table_id]}', {READ_OPTIONS})" in path
    local_sql = path.replace(f"'{URLS[table_id]}'", f"'{csv_path}'")
    connection = duckdb.connect()
    connection.execute("INSTALL encodings; LOAD encodings;")
    return connection.sql(local_sql)


def test_ksh_stadat_trade_is_a_cc_by_windows_1250_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Hungarian Central Statistical Office")
    assert "STADAT" in source["authority"]
    assert source["license_url"] == "https://www.ksh.hu/copyright_hungarian_central_statistical_office"
    assert source["attribution"].startswith("Source: HCSO / ksh.hu, STADAT tables 17.1.1.7")
    assert "Creative Commons Attribution 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert source["release"]["latest"] == {"method": "static-url", "url": URLS["trade_by_country_annual"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_ksh_stadat_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char and
    # rejects any semicolon, so the delimiter must be chr(59) and the 'Imports' /
    # 'Exports' literals must never collapse to a bare import/export token.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path.count("read_csv(") == 1
        assert f"read_csv('{URLS[table_id]}', {READ_OPTIONS})" in path
        assert "UNPIVOT raw ON COLUMNS(* EXCLUDE (rn, country))" in path
        assert "lag(year) OVER (ORDER BY pos)" in path  # methodology series from repeated header years
    assert "IN ('Imports', 'Exports')" in rows["trade_by_country_annual"][2]
    assert "(Imports|Exports|Balance)" in rows["trade_by_main_partner_eur"][2]


def test_ksh_stadat_huf_facade_unpivots_sections_series_and_locale_numbers(tmp_path: Path) -> None:
    rel = _local_facade("trade_by_country_annual", tmp_path, KKR0007)

    assert rel.columns == COLUMNS["trade_by_country_annual"]
    assert [str(t) for t in rel.types] == TYPES["trade_by_country_annual"]
    rows = rel.order("flow, country, year, methodology").fetchall()
    assert len(rows) == 5 * 6  # five data rows x six value columns; section rows dropped
    assert {row[0] for row in rows} == {"imports", "exports"}
    assert {row[3] for row in rows} == {"until April 2004", "May 2004 to December 2024", "from January 2025"}
    # Header years repeat per series: 2001, 2003 | 2003, 2024 | 2022, 2024.
    assert sorted({(row[2], row[3]) for row in rows}, key=lambda item: (item[1], item[0])) == [
        (2003, "May 2004 to December 2024"),
        (2024, "May 2004 to December 2024"),
        (2022, "from January 2025"),
        (2024, "from January 2025"),
        (2001, "until April 2004"),
        (2003, "until April 2004"),
    ]
    assert [row for row in rows if row[1] == "Germany" and row[2] == 2024] == [
        ("exports", "Germany", 2024, "May 2004 to December 2024", 14500.0),
        ("exports", "Germany", 2024, "from January 2025", 14600.0),
        ("imports", "Germany", 2024, "May 2004 to December 2024", 12076334.0),
        ("imports", "Germany", 2024, "from January 2025", 12100.2),
    ]
    # Windows-1250 label decoded, dash -> NULL, trailing space trimmed from 'Germany '.
    bonaire = [row for row in rows if row[1].startswith("Bonaire")]
    assert {row[1] for row in bonaire} == {"Bonaire, Sint Eustatius és Saba"}
    assert [row[4] for row in sorted(bonaire, key=lambda r: (r[3], r[2]))] == [0.0, None, None, 1.5, None, None]
    assert [row for row in rows if row[1] == "Total" and row[0] == "exports" and row[2] == 2001] == [
        ("exports", "Total", 2001, "until April 2004", 8748170.0),
    ]


def test_ksh_stadat_eur_facade_parses_flow_measure_and_series_from_headers(tmp_path: Path) -> None:
    rel = _local_facade("trade_by_main_partner_eur", tmp_path, KKR0008)

    assert rel.columns == COLUMNS["trade_by_main_partner_eur"]
    assert [str(t) for t in rel.types] == TYPES["trade_by_main_partner_eur"]
    rows = rel.order("country, methodology, year, flow").fetchall()
    # Header years 2024 | 2022, 2025: the drop from 2024 to 2022 starts the new series.
    assert rows == [
        ("balance", "Germany", 2022, "from January 2025", -1000.0, None),
        ("exports", "Germany", 2022, "from January 2025", 24000.0, None),
        ("imports", "Germany", 2022, "from January 2025", 25000.0, None),
        ("balance", "Germany", 2025, "from January 2025", 6434.3, None),
        ("exports", "Germany", 2025, "from January 2025", 37304.9, 103.7),
        ("imports", "Germany", 2025, "from January 2025", 30870.6, 100.9),
        ("balance", "Germany", 2024, "until December 2024", 2000.0, None),
        ("exports", "Germany", 2024, "until December 2024", 22000.0, 98.5),
        ("imports", "Germany", 2024, "until December 2024", 20000.0, 99.0),
        ("balance", "Total", 2022, "from January 2025", -9476.9, None),
        ("exports", "Total", 2022, "from January 2025", 142366.6, None),
        ("imports", "Total", 2022, "from January 2025", 151843.5, None),
        ("balance", "Total", 2025, "from January 2025", 8723.1, None),
        ("exports", "Total", 2025, "from January 2025", 148697.7, 102.9),
        ("imports", "Total", 2025, "from January 2025", 139974.6, 103.1),
        ("balance", "Total", 2024, "until December 2024", 9453.2, None),
        ("exports", "Total", 2024, "until December 2024", 143964.0, 96.2),
        ("imports", "Total", 2024, "until December 2024", 134510.8, 95.7),
    ]


def test_ksh_stadat_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["flow", "country"]

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "read_csv" not in odd_sql
        assert "encoding" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "year = 2025" in odd_sql
        assert "INSTALL httpfs; LOAD httpfs; INSTALL encodings; LOAD encodings;" in direct_sql
        assert f"read_csv('{URLS[table_id]}', delim = ';', header = false, skip = 2," in direct_sql
        assert "encoding = 'windows-1250'" in direct_sql
        assert "ORDER BY flow, country" in direct_sql and "ORDER BY flow, country" in odd_sql
        assert f"LIMIT {validation['limit']};" in direct_sql and f"LIMIT {validation['limit']};" in odd_sql
        # Direct SQL pins the 2025 new-methodology column(s); the facade filters by name.
        assert "methodology = 'from January 2025'" in odd_sql or "flow IN ('exports', 'imports')" in odd_sql
    assert "column29" in _tables()["trade_by_country_annual"]["validations"][0]["direct_sql"]
    eur_direct = _tables()["trade_by_main_partner_eur"]["validations"][0]["direct_sql"]
    assert all(f"column{n}" in eur_direct for n in (71, 72, 74, 75))


def test_ksh_stadat_warnings_cover_methodology_and_label_pitfalls() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        warnings = "\n".join(table["warnings"])
        assert "methodology" in warnings
        assert "encodings extension" in warnings
        assert "7 August 2026" in warnings
        assert any("methodology" in item for item in table["ask_for"])
    huf_warnings = "\n".join(tables["trade_by_country_annual"]["warnings"])
    assert "Undefined trade" in huf_warnings
    assert "Czech Republic" in huf_warnings and "Czechia" in huf_warnings
    assert "eurostat.comext.ds-045409" in huf_warnings
    assert "NULL" in huf_warnings
    eur_warnings = "\n".join(tables["trade_by_main_partner_eur"]["warnings"])
    assert "balance" in eur_warnings
    assert "recompute the balance" in eur_warnings
    assert "54 main partners" in eur_warnings
    assert "trade_by_country_annual" in eur_warnings
