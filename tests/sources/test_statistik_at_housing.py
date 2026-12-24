from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statistik_at.housing"
NAMESPACE = "odd.statistik_at_housing.latest"
DATA_BASE = "https://data.statistik.gv.at/data/"
# table id -> Statistik Austria dataset file(s) the facade reads, in read order
DATASETS = {
    "house_price_index_quarterly": ["OGD_hpi2025_HPI_25_1"],
    "dwelling_permits_by_district": ["OGD_bewwohn303_BB303_1", "OGD_bewwohn303_BB303_1_C-GEMOKZ-0"],
}
COLUMNS = {
    "house_price_index_quarterly": [
        "period", "year", "quarter", "hpi_total", "new_dwellings", "existing_dwellings", "existing_houses", "existing_flats",
    ],
    "dwelling_permits_by_district": [
        "year", "level", "area_code", "area_name", "area_name_en", "state_code", "building_type", "dwellings",
    ],
}
# Statistik Austria source column codes as they appear in the raw CSV headers.
SOURCE_HEADERS = {
    "house_price_index_quarterly": {
        "C-HPIQ-0": "VARCHAR", "F-HPI1": "DOUBLE", "F-HPI11": "DOUBLE", "F-HPI12": "DOUBLE", "F-HPI12A": "DOUBLE", "F-HPI12B": "DOUBLE",
    },
    "dwelling_permits_by_district": {
        "C-JAHR-0": "VARCHAR", "C-GEMOKZ-0": "VARCHAR", "C-ARTBAU-0": "VARCHAR", "C-WOHNART4-0": "VARCHAR", "F-ANZWOHN": "BIGINT",
    },
}
VALIDATION_FILTERS = {
    "house_price_index_quarterly": ("WHERE period IN ('20254', '20261', '20262')", "ORDER BY period", ["period"], 5),
    "dwelling_permits_by_district": (
        "WHERE year = 2025 AND level = 'state' AND area_code IN ('AT12', 'AT13')",
        "ORDER BY area_code, building_type",
        ["area_code", "building_type"],
        8,
    ),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

GEMOKZ_CODE_LIST = (
    "code;name;FK;en_name;de_desc;de_link;en_desc;en_link;de_syn;en_syn\r\n"
    "BEZOKZ-1;Eisenstadt (Stadt) <101>;BLOKZ-1;Eisenstadt urban area <101>;;;;;;\r\n"
    "BEZOKZ-43;Wien Umgebung <324>;BLOKZ-3;Vienna suburbs <324>;;;;;;\r\n"
    "BEZOKZ-69;Graz (Stadt) <601>;BLOKZ-6;Graz urban area <601>;;;;;;\r\n"
    "BEZOKZ-121;Wien <900>;BLOKZ-9;Vienna <900>;;;;;;\r\n"
    "BLOKZ-1;Burgenland <AT11>;;Burgenland <AT11>;;;;;;\r\n"
    "BLOKZ-6;Steiermark <AT22>;;Styria <AT22>;;;;;;\r\n"
    "BLOKZ-9;Wien <AT13>;;Vienna <AT13>;;;;;;\r\n"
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


def _local_facade_sql(table_id: str, csv_paths: list[Path]) -> str:
    """Rewrite the discovery path so its remote read_csv calls read local files instead."""
    path = _discovery_rows()[table_id][2]
    for dataset, csv_path in zip(DATASETS[table_id], csv_paths):
        url = f"'{DATA_BASE}{dataset}.csv'"
        assert url in path, (table_id, dataset)
        path = path.replace(url, f"'{csv_path}'")
    return path


def test_statistik_at_housing_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistik Austria (Bundesanstalt Statistik Österreich)")
    assert "data.statistik.gv.at" in source["authority"]
    assert "Eurostat HPI" in source["authority"]
    assert "Gebäude- und Wohnungsregister" in source["authority"]
    # Same portal terms already accepted for statistik_at.trade.
    assert source["license_url"] == "https://data.statistik.gv.at/web/?page=terms"
    assert source["attribution"].startswith("Source: Statistik Austria — data.statistik.gv.at")
    assert "CC BY 4.0" in source["attribution"]
    assert "Datenquelle: Statistik Austria — data.statistik.gv.at" in source["attribution"]
    for dataset in ("OGD_hpi2025_HPI_25_1", "OGD_bewwohn303_BB303_1"):
        assert dataset in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{DATA_BASE}OGD_hpi2025_HPI_25_1.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(DATASETS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_statistik_at_housing_does_not_collide_with_statistik_at_trade() -> None:
    registry = load_registry(REGISTRY_PATH)
    trade = next(source for source in registry["sources"] if source["id"] == "statistik_at.trade")

    assert trade["discovery"]["namespace"] != NAMESPACE
    trade_refs = {table["ref"] for table in trade["tables"]}
    assert not trade_refs & {table["ref"] for table in _tables().values()}


def test_statistik_at_housing_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-22" in warnings
        assert "Reader:" in warnings
        assert "delim ';'" in warnings
        assert "Overlap:" in warnings
    assert _tables()["house_price_index_quarterly"]["rows_estimate"] > 0
    assert _tables()["dwelling_permits_by_district"]["rows_estimate"] > 0


def test_statistik_at_housing_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        where, order_by, order_by_list, limit = VALIDATION_FILTERS[table_id]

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
            assert where in sql
            assert order_by in sql
            assert f"LIMIT {limit}" in sql
            assert f"SELECT {', '.join(COLUMNS[table_id])}" in sql


def test_statistik_at_housing_direct_sql_types_codes_as_text() -> None:
    tables = _tables()
    for table_id, headers in SOURCE_HEADERS.items():
        direct_sql = tables[table_id]["validations"][0]["direct_sql"]
        for header, duck_type in headers.items():
            assert f"'{header}': '{duck_type}'" in direct_sql, (table_id, header)
    hpi = tables["house_price_index_quarterly"]["validations"][0]["direct_sql"]
    assert "decimal_separator = ','" in hpi
    permits = tables["dwelling_permits_by_district"]["validations"][0]["direct_sql"]
    assert "all_varchar = true" in permits
    assert "WHERE d.\"C-ARTBAU-0\" = 'ARTBAU-0'" in permits


def test_statistik_at_housing_discovery_is_safe_source_controlled_sql() -> None:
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
        assert "delim = chr(59), header = true" in path
        for header, duck_type in SOURCE_HEADERS[table_id].items():
            assert f"'{header}': '{duck_type}'" in path, (table_id, header)
        for column in COLUMNS[table_id]:
            assert f" AS {column}" in path, (table_id, column)
    assert "decimal_separator = ','" in rows["house_price_index_quarterly"][2]
    # The code list is joined twice: once for the row's own label, once for its parent state.
    assert rows["dwelling_permits_by_district"][2].count("OGD_bewwohn303_BB303_1_C-GEMOKZ-0.csv") == 2


def test_statistik_at_hpi_facade_splits_quarters_from_annual_rows(tmp_path: Path) -> None:
    # Decimal comma, CRLF, 'HPIZ-' prefix; five-digit codes are quarters, four-digit codes
    # are the calendar-year average.
    csv_path = tmp_path / "OGD_hpi2025_HPI_25_1.csv"
    csv_path.write_bytes(
        (
            "C-HPIQ-0;F-HPI1;F-HPI11;F-HPI12;F-HPI12A;F-HPI12B\r\n"
            "HPIZ-20101;44,93;44,89;45,05;45,82;44,26\r\n"
            "HPIZ-2010;46,29;45,43;46,77;47,48;46,03\r\n"
            "HPIZ-2025;100,00;100,00;100,00;100,00;100,00\r\n"
            "HPIZ-20262;104,61;104,02;104,79;104,03;105,47\r\n"
            "HPIZ-20263;102,96;104,09;102,64;101,26;103,88\r\n"
        ).encode("utf-8")
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('house_price_index_quarterly', [csv_path])}) ORDER BY year, quarter NULLS FIRST"
    )

    assert [d[0] for d in result.description] == COLUMNS["house_price_index_quarterly"]
    assert [d[1] for d in result.description] == ["VARCHAR", "INTEGER", "INTEGER"] + ["DOUBLE"] * 5
    assert result.fetchall() == [
        ("2010", 2010, None, 46.29, 45.43, 46.77, 47.48, 46.03),
        ("20101", 2010, 1, 44.93, 44.89, 45.05, 45.82, 44.26),
        ("2025", 2025, None, 100.0, 100.0, 100.0, 100.0, 100.0),
        ("20262", 2026, 2, 104.61, 104.02, 104.79, 104.03, 105.47),
        ("20263", 2026, 3, 102.96, 104.09, 102.64, 101.26, 103.88),
    ]


def test_statistik_at_permits_facade_joins_code_list_and_drops_duplicate_construction_type(tmp_path: Path) -> None:
    data_path = tmp_path / "OGD_bewwohn303_BB303_1.csv"
    data_path.write_bytes(
        (
            "C-JAHR-0;C-GEMOKZ-0;C-ARTBAU-0;C-WOHNART4-0;F-ANZWOHN\r\n"
            "JAHR-2010;BEZOKZ-1;ARTBAU-0;WOHNART4-1;46\r\n"
            "JAHR-2010;BEZOKZ-1;ARTBAU-0;WOHNART4-3;68\r\n"
            # The source repeats every row under the parent construction-type code.
            "JAHR-2010;BEZOKZ-1;BVMBM2-N;WOHNART4-1;46\r\n"
            "JAHR-2010;BEZOKZ-1;BVMBM2-N;WOHNART4-3;68\r\n"
            "JAHR-2022;BEZOKZ-69;ARTBAU-0;WOHNART4-2;120\r\n"
            "JAHR-2022;BEZOKZ-121;ARTBAU-0;WOHNART4-3;11000\r\n"
            "JAHR-2022;BEZOKZ-121;BVMBM2-N;WOHNART4-3;11000\r\n"
            "JAHR-2025;BLOKZ-9;ARTBAU-0;WOHNART4-3;7876\r\n"
            "JAHR-2025;BLOKZ-9;ARTBAU-0;WOHNART4-4;45\r\n"
            "JAHR-2025;BLOKZ-9;BVMBM2-N;WOHNART4-4;45\r\n"
        ).encode("utf-8")
    )
    codes_path = tmp_path / "OGD_bewwohn303_BB303_1_C-GEMOKZ-0.csv"
    codes_path.write_bytes(GEMOKZ_CODE_LIST.encode("utf-8"))

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('dwelling_permits_by_district', [data_path, codes_path])}) "
        "ORDER BY year, area_code, building_type"
    )

    assert [d[0] for d in result.description] == COLUMNS["dwelling_permits_by_district"]
    assert [d[1] for d in result.description] == ["INTEGER"] + ["VARCHAR"] * 6 + ["BIGINT"]
    assert result.fetchall() == [
        (2010, "district", "101", "Eisenstadt (Stadt)", "Eisenstadt urban area", "AT11", "1-2 dwellings", 46),
        (2010, "district", "101", "Eisenstadt (Stadt)", "Eisenstadt urban area", "AT11", "11+ dwellings", 68),
        (2022, "district", "601", "Graz (Stadt)", "Graz urban area", "AT22", "3-10 dwellings", 120),
        (2022, "district", "900", "Wien", "Vienna", "AT13", "11+ dwellings", 11000),
        (2025, "state", "AT13", "Wien", "Vienna", "AT13", "11+ dwellings", 7876),
        (2025, "state", "AT13", "Wien", "Vienna", "AT13", "non-residential", 45),
    ]


def test_statistik_at_housing_hints_explain_periods_levels_and_traps() -> None:
    tables = _tables()

    hpi = tables["house_price_index_quarterly"]
    assert "HPIZ-" in hpi["columns_hint"]["period"]
    assert "NULL for the annual-average rows" in hpi["columns_hint"]["quarter"]
    assert "2025 average = 100" in hpi["columns_hint"]["hpi_total"]
    assert "component of existing_dwellings" in hpi["columns_hint"]["existing_houses"]
    hpi_warnings = "\n".join(hpi["warnings"])
    assert "quarter IS NOT NULL" in hpi_warnings
    assert "Base 2025 = 100" in hpi_warnings
    assert "new dataset id" in hpi_warnings
    assert "revised in place" in hpi_warnings
    assert "decimal_separator ','" in hpi_warnings
    assert "ine.housing" in hpi_warnings and "cbs.housing" in hpi_warnings and "hmlr.ukhpi" in hpi_warnings
    assert "statistik_at.trade" in hpi_warnings

    permits = tables["dwelling_permits_by_district"]
    assert "'district'" in permits["columns_hint"]["level"] and "'state'" in permits["columns_hint"]["level"]
    assert "'900' Wien" in permits["columns_hint"]["area_code"]
    assert "'AT13' Wien" in permits["columns_hint"]["area_code"]
    assert "Wien Umgebung" in permits["columns_hint"]["area_name"]
    assert "NUTS-2" in permits["columns_hint"]["state_code"]
    for building_type in ("'1-2 dwellings'", "'3-10 dwellings'", "'11+ dwellings'", "'non-residential'"):
        assert building_type in permits["columns_hint"]["building_type"]
    assert "Permits, not completions" in permits["columns_hint"]["dwellings"]
    permits_warnings = "\n".join(permits["warnings"])
    assert "Double-counting trap 1" in permits_warnings
    assert "Double-counting trap 2" in permits_warnings
    assert "'BVMBM2-N'" in permits_warnings and "'ARTBAU-0'" in permits_warnings
    assert "2023-2025 are estimates" in permits_warnings
    assert "no rows after 2022" in permits_warnings
    assert "missing, not 0" in permits_warnings
    assert "census.bps-county-annual" in permits_warnings
    assert "2025 31,980" in permits_warnings
