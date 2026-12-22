from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statistik_at.prices"
NAMESPACE = "odd.statistik_at_prices.latest"
DATA_BASE = "https://data.statistik.gv.at/data/"
# table id -> Statistik Austria dataset file(s) the facade reads, in read order
DATASETS = {
    "cpi_coicop_monthly": [
        "OGD_vpi25c18_VPI_2025COICOP18_1",
        "OGD_vpi25c18_VPI_2025COICOP18_1_C-VPICOICOP18_5-0",
        "OGD_vpi25c18_VPI_2025COICOP18_1_C-VPIZR-0",
    ],
    "hicp_coicop_monthly": [
        "OGD_hvpi25_HVD_HVPI_2025_1",
        "OGD_hvpi25_HVD_HVPI_2025_1_C-HVPICOICOP18_5-0",
        "OGD_hvpi25_HVD_HVPI_2025_1_C-VPIZR-0",
    ],
    "retail_price_index_chain": ["OGD_vpikhpi_VPI_KHPI_1", "OGD_vpikhpi_VPI_KHPI_1_C-VPIZR-0"],
}
PERIOD_COLUMNS = ["period", "year", "month", "period_label", "provisional"]
COLUMNS = {
    "cpi_coicop_monthly": PERIOD_COLUMNS + [
        "coicop", "coicop_name_en", "parent_coicop", "index_value", "index_prev_month", "index_prev_year",
        "mom_pct", "yoy_pct", "mom_contribution", "yoy_contribution", "weight",
    ],
    "hicp_coicop_monthly": PERIOD_COLUMNS + ["coicop", "coicop_name_en", "parent_coicop", "index_value", "weight"],
    "retail_price_index_chain": PERIOD_COLUMNS + ["index_value"],
}
# Statistik Austria source column codes as they appear in the raw CSV headers.
SOURCE_HEADERS = {
    "cpi_coicop_monthly": {
        "C-VPIZR-0": "VARCHAR", "C-VPICOICOP18_5-0": "VARCHAR", "F-VPIMZBM": "DOUBLE", "F-VPIMZVM": "DOUBLE",
        "F-VPIMZVJM": "DOUBLE", "F-VPIPZVM": "DOUBLE", "F-VPIPZVJM": "DOUBLE", "F-VPIEFVM": "DOUBLE",
        "F-VPIEFVJM": "DOUBLE", "F-VPIGEWBM": "DOUBLE",
    },
    "hicp_coicop_monthly": {
        "C-VPIZR-0": "VARCHAR", "C-HVPICOICOP18_5-0": "VARCHAR", "F-VPIMZBM": "DOUBLE", "F-VPIGEWBM": "DOUBLE",
    },
    "retail_price_index_chain": {"C-VPIZR-0": "VARCHAR", "C-VPI1-0": "VARCHAR", "F-VPIMZBM": "DOUBLE"},
}
VALIDATION_FILTERS = {
    "cpi_coicop_monthly": (
        "period, coicop, coicop_name_en, index_value, yoy_pct, weight",
        "WHERE coicop IN ('0', '01') AND period IN ('202610', '202611')",
        "ORDER BY period, coicop",
        ["period", "coicop"],
        10,
    ),
    "hicp_coicop_monthly": (
        "period, coicop, coicop_name_en, index_value, weight",
        "WHERE coicop IN ('0', '01') AND period IN ('202511', '202512')",
        "ORDER BY period, coicop",
        ["period", "coicop"],
        10,
    ),
    "retail_price_index_chain": (
        "period, year, month, index_value",
        "WHERE period IN ('1948', '194807', '2000', '202511')",
        "ORDER BY period",
        ["period"],
        4,
    ),
}
ROWS_ESTIMATE = {"cpi_coicop_monthly": 4455, "hicp_coicop_monthly": 8799, "retail_price_index_chain": 1019}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

CODE_LIST_HEADER = "code;name;FK;en_name;de_desc;de_link;en_desc;en_link;de_syn;en_syn\r\n"
PERIOD_LIST_HEADER = "code;name;;en_name;de_desc;de_link;en_desc;en_link;de_syn;en_syn\r\n"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _local_facade_sql(table_id: str, csv_paths: list[Path]) -> str:
    """Rewrite the discovery path so its remote read_csv calls read local files instead."""
    path = _discovery_rows()[table_id][2]
    for dataset, csv_path in zip(DATASETS[table_id], csv_paths, strict=True):
        url = f"'{DATA_BASE}{dataset}.csv'"
        assert url in path, (table_id, dataset)
        path = path.replace(url, f"'{csv_path}'")
    return path


def test_statistik_at_prices_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistik Austria (Bundesanstalt Statistik Österreich)")
    assert "data.statistik.gv.at" in source["authority"]
    assert "Verbraucherpreisindex" in source["authority"]
    assert "HighValueDataset" in source["authority"]
    # Same portal terms already accepted for statistik_at.trade and statistik_at.housing.
    assert source["license_url"] == "https://data.statistik.gv.at/web/?page=terms"
    assert source["attribution"].startswith("Source: Statistik Austria — data.statistik.gv.at")
    assert "CC BY 4.0" in source["attribution"]
    assert "Datenquelle: Statistik Austria — data.statistik.gv.at" in source["attribution"]
    for dataset in ("OGD_vpi25c18_VPI_2025COICOP18_1", "OGD_hvpi25_HVD_HVPI_2025_1", "OGD_vpikhpi_VPI_KHPI_1"):
        assert dataset in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{DATA_BASE}OGD_vpi25c18_VPI_2025COICOP18_1.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(DATASETS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_statistik_at_prices_does_not_collide_with_sibling_statistik_at_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [source for source in registry["sources"] if source["id"].startswith("statistik_at.") and source["id"] != SOURCE_ID]

    assert {source["id"] for source in siblings} >= {"statistik_at.trade", "statistik_at.housing"}
    own_refs = {table["ref"] for table in _tables().values()}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert not own_refs & {table["ref"] for table in sibling["tables"]}


def test_statistik_at_prices_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert table["rows_as_of"] == "2026-12-22"
        assert table["rows_estimate"] == ROWS_ESTIMATE[table_id]
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-22" in warnings
        assert "Reader:" in warnings
        assert "delim ';'" in warnings
        assert "decimal_separator ','" in warnings
        assert "Overlap:" in warnings
        assert "provisional" in warnings


def test_statistik_at_prices_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        select, where, order_by, order_by_list, limit = VALIDATION_FILTERS[table_id]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by_list
        assert validation["limit"] == limit
        for dataset in DATASETS[table_id]:
            assert f"'{DATA_BASE}{dataset}.csv'" in validation["direct_sql"]
        assert "delim = ';', header = true" in validation["direct_sql"]
        assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert f"SELECT {select}" in sql
            assert where in sql
            assert order_by in sql
            assert f"LIMIT {limit}" in sql


def test_statistik_at_prices_direct_sql_types_codes_as_text_and_values_as_double() -> None:
    tables = _tables()
    for table_id, headers in SOURCE_HEADERS.items():
        direct_sql = tables[table_id]["validations"][0]["direct_sql"]
        for header, duck_type in headers.items():
            assert f"'{header}': '{duck_type}'" in direct_sql, (table_id, header)
        assert "decimal_separator = ','" in direct_sql
        assert "all_varchar = true" in direct_sql  # the code lists
        assert "replace(d.\"C-VPIZR-0\", 'VPIZR-', '')" in direct_sql
    assert "'VPICOICOP18-'" in tables["cpi_coicop_monthly"]["validations"][0]["direct_sql"]
    assert "'HVPI-'" in tables["hicp_coicop_monthly"]["validations"][0]["direct_sql"]


def test_statistik_at_prices_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert "';'" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(DATASETS)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        for dataset in DATASETS[table_id]:
            assert f"'{DATA_BASE}{dataset}.csv'" in path
        assert path.count("read_csv(") == len(DATASETS[table_id])
        assert path.count("delim = chr(59), header = true") == len(DATASETS[table_id])
        assert "decimal_separator = ','" in path
        for header, duck_type in SOURCE_HEADERS[table_id].items():
            assert f"'{header}': '{duck_type}'" in path, (table_id, header)
        for column in COLUMNS[table_id]:
            assert f" AS {column}" in path, (table_id, column)
        # The facade is a plain SELECT; the sample period and codes are chosen in the validation, not here.
        assert " WHERE " not in path


def _write_period_list(path: Path, rows: list[tuple[str, str]]) -> None:
    body = "".join(f"{code};{label};;{label};;;;;;\r\n" for code, label in rows)
    path.write_bytes((PERIOD_LIST_HEADER + body).encode("utf-8"))


def test_statistik_at_cpi_facade_strips_prefixes_joins_labels_and_flags_provisional(tmp_path: Path) -> None:
    # Decimal comma with five decimals, CRLF, 'VPIZR-' / 'VPICOICOP18-' prefixes; a future
    # annual-average row has a four-digit period.
    data_path = tmp_path / "OGD_vpi25c18_VPI_2025COICOP18_1.csv"
    data_path.write_bytes(
        (
            "C-VPIZR-0;C-VPICOICOP18_5-0;F-VPIMZBM;F-VPIMZVM;F-VPIMZVJM;F-VPIPZVM;F-VPIPZVJM;F-VPIEFVM;F-VPIEFVJM;F-VPIGEWBM\r\n"
            "VPIZR-202610;VPICOICOP18-0;104,20000;103,90000;100,60000;0,30000;3,60000;0,20000;3,60000;100,00000\r\n"
            "VPIZR-202611;VPICOICOP18-0;104,00000;104,20000;100,90000;-0,20000;3,10000;-0,12000;3,10000;100,00000\r\n"
            "VPIZR-202611;VPICOICOP18-01;99,70000;100,20000;101,10000;-0,50000;-1,40000;-0,05900;-0,16100;11,80385\r\n"
            "VPIZR-202611;VPICOICOP18-01111;93,70000;96,30000;98,70000;-2,70000;-5,10000;-0,00200;-0,00400;0,07103\r\n"
            "VPIZR-202611;VPICOICOP18-SE;112,10000;114,90000;100,20000;-2,40000;11,90000;-0,21600;0,98700;8,18653\r\n"
            "VPIZR-2026;VPICOICOP18-0;103,00000;100,00000;100,00000;3,00000;3,00000;3,00000;3,00000;100,00000\r\n"
        ).encode("utf-8")
    )
    codes_path = tmp_path / "OGD_vpi25c18_VPI_2025COICOP18_1_C-VPICOICOP18_5-0.csv"
    codes_path.write_bytes(
        (
            CODE_LIST_HEADER
            + "VPICOICOP18-0;GESAMTINDEX;;TOTAL INDEX;;;;;;\r\n"
            + "VPICOICOP18-S;Sonderaggregate;;Special Aggregates;;;;;;\r\n"
            + "VPICOICOP18-01;01 NAHRUNGSMITTEL UND ALKOHOLFREIE GETRÄNKE;VPICOICOP18-0;01 FOOD AND NON-ALCOHOLIC BEVERAGES;;;;;;\r\n"
            + "VPICOICOP18-0111;0111   Getreide und Getreideerzeugnisse (V);VPICOICOP18-011;0111  Cereals and cereal products (ND);;;;;;\r\n"
            + "VPICOICOP18-01111;01111   Getreide (V);VPICOICOP18-0111;01111  Cereals (ND);;;;;;\r\n"
            + "VPICOICOP18-SE;Sonderaggregat E – Energie;VPICOICOP18-S;E – Energy;;;;;;\r\n"
        ).encode("utf-8")
    )
    periods_path = tmp_path / "OGD_vpi25c18_VPI_2025COICOP18_1_C-VPIZR-0.csv"
    _write_period_list(periods_path, [("VPIZR-202610", "October 2026"), ("VPIZR-202611", "November 2026 (prel.)"), ("VPIZR-2026", "annual average 2026")])

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('cpi_coicop_monthly', [data_path, codes_path, periods_path])}) "
        "ORDER BY period, coicop"
    )

    assert [d[0] for d in result.description] == COLUMNS["cpi_coicop_monthly"]
    assert [d[1] for d in result.description] == ["VARCHAR", "INTEGER", "INTEGER", "VARCHAR", "BOOLEAN", "VARCHAR", "VARCHAR", "VARCHAR"] + ["DOUBLE"] * 8
    assert result.fetchall() == [
        ("2026", 2026, None, "annual average 2026", False, "0", "TOTAL INDEX", None, 103.0, 100.0, 100.0, 3.0, 3.0, 3.0, 3.0, 100.0),
        ("202610", 2026, 10, "October 2026", False, "0", "TOTAL INDEX", None, 104.2, 103.9, 100.6, 0.3, 3.6, 0.2, 3.6, 100.0),
        ("202611", 2026, 11, "November 2026 (prel.)", True, "0", "TOTAL INDEX", None, 104.0, 104.2, 100.9, -0.2, 3.1, -0.12, 3.1, 100.0),
        ("202611", 2026, 11, "November 2026 (prel.)", True, "01", "FOOD AND NON-ALCOHOLIC BEVERAGES", "0", 99.7, 100.2, 101.1, -0.5, -1.4, -0.059, -0.161, 11.80385),
        ("202611", 2026, 11, "November 2026 (prel.)", True, "01111", "Cereals (ND)", "0111", 93.7, 96.3, 98.7, -2.7, -5.1, -0.002, -0.004, 0.07103),
        ("202611", 2026, 11, "November 2026 (prel.)", True, "SE", "E – Energy", "S", 112.1, 114.9, 100.2, -2.4, 11.9, -0.216, 0.987, 8.18653),
    ]


def test_statistik_at_hicp_facade_keeps_unlabelled_rows_and_yearly_weights(tmp_path: Path) -> None:
    data_path = tmp_path / "OGD_hvpi25_HVD_HVPI_2025_1.csv"
    data_path.write_bytes(
        (
            "C-VPIZR-0;C-HVPICOICOP18_5-0;F-VPIMZBM;F-VPIGEWBM\r\n"
            "VPIZR-202501;HVPI-0;98,65000;100,00000\r\n"
            "VPIZR-202512;HVPI-01;100,89000;12,12010\r\n"
            "VPIZR-202601;HVPI-01;100,10000;11,83977\r\n"
            # A code missing from the code list must survive the LEFT JOIN with NULL labels.
            "VPIZR-202601;HVPI-99;50,00000;0,00000\r\n"
        ).encode("utf-8")
    )
    codes_path = tmp_path / "OGD_hvpi25_HVD_HVPI_2025_1_C-HVPICOICOP18_5-0.csv"
    codes_path.write_bytes(
        (
            CODE_LIST_HEADER
            + "HVPI-0;GESAMTINDEX;;TOTAL INDEX;;;;;;\r\n"
            + "HVPI-01;01   NAHRUNGSMITTEL UND ALKOHOLFREIE GETRÄNKE;HVPI-0;01  FOOD AND NON-ALCOHOLIC BEVERAGES;;;;;;\r\n"
        ).encode("utf-8")
    )
    periods_path = tmp_path / "OGD_hvpi25_HVD_HVPI_2025_1_C-VPIZR-0.csv"
    # The period list is missing 202601 on purpose: provisional must still be a non-NULL false.
    _write_period_list(periods_path, [("VPIZR-202501", "January 2025"), ("VPIZR-202512", "December 2025")])

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('hicp_coicop_monthly', [data_path, codes_path, periods_path])}) "
        "ORDER BY period, coicop"
    )

    assert [d[0] for d in result.description] == COLUMNS["hicp_coicop_monthly"]
    assert [d[1] for d in result.description] == ["VARCHAR", "INTEGER", "INTEGER", "VARCHAR", "BOOLEAN", "VARCHAR", "VARCHAR", "VARCHAR", "DOUBLE", "DOUBLE"]
    assert result.fetchall() == [
        ("202501", 2025, 1, "January 2025", False, "0", "TOTAL INDEX", None, 98.65, 100.0),
        ("202512", 2025, 12, "December 2025", False, "01", "FOOD AND NON-ALCOHOLIC BEVERAGES", "0", 100.89, 12.1201),
        ("202601", 2026, 1, None, False, "01", "FOOD AND NON-ALCOHOLIC BEVERAGES", "0", 100.1, 11.83977),
        ("202601", 2026, 1, None, False, "99", None, None, 50.0, 0.0),
    ]


def test_statistik_at_retail_chain_facade_splits_months_from_annual_rows(tmp_path: Path) -> None:
    data_path = tmp_path / "OGD_vpikhpi_VPI_KHPI_1.csv"
    data_path.write_bytes(
        (
            "C-VPIZR-0;C-VPI1-0;F-VPIMZBM\r\n"
            "VPIZR-194807;VPI-0;305,00000\r\n"
            "VPIZR-1948;VPI-0;329,00000\r\n"
            "VPIZR-2000;VPI-0;3622,00000\r\n"
            "VPIZR-202511;VPI-0;6795,70000\r\n"
            "VPIZR-202611;VPI-0;7000,10000\r\n"
        ).encode("utf-8")
    )
    periods_path = tmp_path / "OGD_vpikhpi_VPI_KHPI_1_C-VPIZR-0.csv"
    _write_period_list(
        periods_path,
        [
            ("VPIZR-194807", "July 1948"),
            ("VPIZR-1948", "annual average 1948"),
            ("VPIZR-2000", "annual average 2000"),
            ("VPIZR-202511", "November 2025"),
            ("VPIZR-202611", "November 2026 (prel.)"),
        ],
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('retail_price_index_chain', [data_path, periods_path])}) ORDER BY period"
    )

    assert [d[0] for d in result.description] == COLUMNS["retail_price_index_chain"]
    assert [d[1] for d in result.description] == ["VARCHAR", "INTEGER", "INTEGER", "VARCHAR", "BOOLEAN", "DOUBLE"]
    assert result.fetchall() == [
        ("1948", 1948, None, "annual average 1948", False, 329.0),
        ("194807", 1948, 7, "July 1948", False, 305.0),
        ("2000", 2000, None, "annual average 2000", False, 3622.0),
        ("202511", 2025, 11, "November 2025", False, 6795.7),
        ("202611", 2026, 11, "November 2026 (prel.)", True, 7000.1),
    ]


def test_statistik_at_prices_hints_explain_bases_aggregates_and_traps() -> None:
    tables = _tables()

    cpi = tables["cpi_coicop_monthly"]
    assert "'VPIZR-'" in cpi["columns_hint"]["period"]
    assert "'VPICOICOP18-'" in cpi["columns_hint"]["coicop"]
    assert "'SKERN'" in cpi["columns_hint"]["coicop"]
    assert "2025 average = 100" in cpi["columns_hint"]["index_value"]
    assert "percentage points" in cpi["columns_hint"]["yoy_contribution"]
    assert "'(prel.)'" in cpi["columns_hint"]["provisional"]
    cpi_warnings = "\n".join(cpi["warnings"])
    assert "OGD_vpi20_VPI_2020_1" in cpi_warnings
    assert "not additive" in cpi_warnings
    assert "length(coicop) = 2" in cpi_warnings
    assert "revised in place" in cpi_warnings
    assert "owner-occupied housing" in cpi_warnings
    assert "eurostat.dissemination-api" in cpi_warnings
    assert "ine.ipc" in cpi_warnings and "ons.mm23" in cpi_warnings
    assert "statistik_at.trade" in cpi_warnings and "statistik_at.housing" in cpi_warnings

    hicp = tables["hicp_coicop_monthly"]
    assert "'HVPI-'" in hicp["columns_hint"]["coicop"]
    assert "384 codes" in hicp["columns_hint"]["coicop"]
    assert "changes every January" in hicp["columns_hint"]["weight"]
    hicp_warnings = "\n".join(hicp["warnings"])
    assert "Do not mix with cpi_coicop_monthly" in hicp_warnings
    assert "No published rates or contributions" in hicp_warnings
    assert "prc_hicp_midx" in hicp_warnings

    chain = tables["retail_price_index_chain"]
    assert "'YYYY'" in chain["columns_hint"]["period"]
    assert "NULL for the annual-average rows" in chain["columns_hint"]["month"]
    assert "March 1938 = 100" in chain["columns_hint"]["index_value"]
    assert "67.309" in chain["columns_hint"]["index_value"]
    chain_warnings = "\n".join(chain["warnings"])
    assert "month IS NOT NULL" in chain_warnings
    assert "Verkettungsfaktoren" in chain_warnings
    assert "lag(index_value)" in chain_warnings
    assert "ons.mm23" in chain_warnings
