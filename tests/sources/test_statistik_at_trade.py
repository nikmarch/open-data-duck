from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statistik_at.trade"
NAMESPACE = "odd.statistik_at_trade.latest"
DATA_BASE = "https://data.statistik.gv.at/data/"
ITGS_YEARS = (2022, 2023, 2024, 2025)
# table id -> Statistik Austria dataset id(s)
DATASETS = {
    "goods_cn8_partner_annual": [f"OGD_itgs_hvd_ogdonly_HVD_ITGSEUKON_{year}" for year in ITGS_YEARS],
    "goods_partner_annual": ["OGD_1531kn2_Aussenhandel_4"],
    "goods_sitc_partner_annual": ["OGD_watlas12_WATLAS_12"],
    "goods_sitc_annual": ["OGD_ahlgrhs_Aussenhandel_2"],
    "goods_country_group_annual": ["OGD_ahlgrhs_Aussenhandel_3"],
}
COLUMNS = {
    "goods_cn8_partner_annual": [
        "year", "partner", "cn8", "import_quantity_kg", "import_value_eur", "import_supplementary_unit",
        "export_quantity_kg", "export_value_eur", "export_supplementary_unit",
    ],
    "goods_partner_annual": ["year", "partner", "import_value_eur", "export_value_eur"],
    "goods_sitc_partner_annual": [
        "year", "sitc", "partner", "imports_eur_thousand", "exports_eur_thousand", "balance_eur_thousand",
    ],
    "goods_sitc_annual": ["year", "sitc1", "import_value_eur", "export_value_eur"],
    "goods_country_group_annual": ["year", "country_group", "import_value_eur", "export_value_eur"],
}
# Statistik Austria source column codes as they appear in the raw CSV headers.
SOURCE_HEADERS = {
    "goods_cn8_partner_annual": [
        "C-A10-0", "C-PLITGS-0", "C-KN8ITGS_HVD-0", "F-ITGSHVD_EINMENGE", "F-ITGSHVD_EINWERT", "F-ITGSHVD_EINSOME",
        "F-ITGSHVD_AUSMENGE", "F-ITGSHVD_AUSWERT", "F-ITGSHVD_AUSSOME",
    ],
    "goods_partner_annual": ["C-SDBTIJ-0", "C-UBL1531-0", "F-AHG-EINWERT", "F-AHG-AUSWERT"],
    "goods_sitc_annual": ["C-AHLGR-0", "C-SDBTIJ-0", "C-SITC1-0", "F-EIN-WERT", "F-AUS-WERT"],
    "goods_country_group_annual": ["C-SDBTIJ-0", "C-AHLGR-0", "F-EIN-WERT", "F-AUS-WERT"],
}
VALIDATION_FILTERS = {
    "goods_cn8_partner_annual": ("WHERE year = '2025' AND partner = 'DE'", "ORDER BY export_value_eur DESC, cn8", ["export_value_eur DESC", "cn8"]),
    "goods_partner_annual": ("WHERE partner = '004'", "ORDER BY year DESC", ["year DESC"]),
    "goods_sitc_partner_annual": ("WHERE sitc = '0' AND partner = '0'", "ORDER BY year DESC", ["year DESC"]),
    "goods_sitc_annual": ("WHERE sitc1 = '7'", "ORDER BY year DESC", ["year DESC"]),
    "goods_country_group_annual": ("WHERE country_group = 'L16'", "ORDER BY year DESC", ["year DESC"]),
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


def _local_facade_sql(table_id: str, csv_paths: list[Path]) -> str:
    """Rewrite the discovery path so its remote read_csv reads local files instead."""
    path = _discovery_rows()[table_id][2]
    urls = [f"'{DATA_BASE}{dataset}.csv'" for dataset in DATASETS[table_id]]
    locals_ = [f"'{csv_path}'" for csv_path in csv_paths]
    for url, local in zip(urls, locals_):
        assert url in path
        path = path.replace(url, local)
    return path


def test_statistik_at_trade_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistik Austria (Bundesanstalt Statistik Österreich)")
    assert "data.statistik.gv.at" in source["authority"]
    assert source["license_url"] == "https://data.statistik.gv.at/web/?page=terms"
    assert source["attribution"].startswith("Source: Statistik Austria — data.statistik.gv.at")
    assert "CC BY 4.0" in source["attribution"]
    assert "Datenquelle: Statistik Austria — data.statistik.gv.at" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{DATA_BASE}OGD_itgs_hvd_ogdonly_HVD_ITGSEUKON_2025.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(DATASETS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_statistik_at_trade_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert set(table["columns_hint"]) == set(COLUMNS[table_id])
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-19" in warnings
        assert "Reader:" in warnings
        assert "delim ';'" in warnings


def test_statistik_at_trade_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        where, order_by, order_by_list = VALIDATION_FILTERS[table_id]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by_list
        assert validation["limit"] == 3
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
            assert "LIMIT 3" in sql


def test_statistik_at_trade_direct_sql_keeps_codes_as_text() -> None:
    tables = _tables()
    for table_id, headers in SOURCE_HEADERS.items():
        direct_sql = tables[table_id]["validations"][0]["direct_sql"]
        for header in headers:
            duck_type = "VARCHAR" if header.startswith("C-") else "BIGINT"
            assert f"'{header}': '{duck_type}'" in direct_sql
    watlas = tables["goods_sitc_partner_annual"]["validations"][0]["direct_sql"]
    for column in ("year", "sitc", "partner"):
        assert f"'{column}': 'VARCHAR'" in watlas
    for column in ("imports_eur_thousand", "exports_eur_thousand", "balance_eur_thousand"):
        assert f"'{column}': 'BIGINT'" in watlas


def test_statistik_at_discovery_is_safe_source_controlled_sql() -> None:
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
        assert "delim = chr(59), header = true, columns = {" in path
        for column in COLUMNS[table_id]:
            assert f" AS {column}" in path or f"'{column}': '" in path, (table_id, column)


def test_statistik_at_cn8_facade_unions_the_four_annual_files(tmp_path: Path) -> None:
    # One ITGS file per final year: semicolon delimiter, CRLF, integer values, codes
    # with leading zeros that the sniffer would type as BIGINT.
    header = "C-A10-0;C-PLITGS-0;C-KN8ITGS_HVD-0;F-ITGSHVD_EINMENGE;F-ITGSHVD_EINWERT;F-ITGSHVD_EINSOME;F-ITGSHVD_AUSMENGE;F-ITGSHVD_AUSWERT;F-ITGSHVD_AUSSOME\r\n"
    rows_by_year = {
        2022: "A10-2022;DE;01012100;1200;350000;3;0;0;0\r\n",
        2023: "A10-2023;AD;19042091;0;0;0;13;597;0\r\n",
        2024: "A10-2024;XK;22030001;0;0;0;21000;25000;21000\r\n",
        2025: "A10-2025;DE;71081200;0;0;0;15400;1356705916;0\r\nA10-2025;DE;84073499;0;0;0;1900000;1089539690;25000\r\n",
    }
    csv_paths = []
    for year in ITGS_YEARS:
        csv_path = tmp_path / f"OGD_itgs_hvd_ogdonly_HVD_ITGSEUKON_{year}.csv"
        csv_path.write_bytes((header + rows_by_year[year]).encode("utf-8"))
        csv_paths.append(csv_path)

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('goods_cn8_partner_annual', csv_paths)}) ORDER BY year, partner, cn8"
    )

    assert [d[0] for d in result.description] == COLUMNS["goods_cn8_partner_annual"]
    assert [d[1] for d in result.description] == ["VARCHAR"] * 3 + ["BIGINT"] * 6
    assert result.fetchall() == [
        ("2022", "DE", "01012100", 1200, 350000, 3, 0, 0, 0),
        ("2023", "AD", "19042091", 0, 0, 0, 13, 597, 0),
        ("2024", "XK", "22030001", 0, 0, 0, 21000, 25000, 21000),
        ("2025", "DE", "71081200", 0, 0, 0, 15400, 1356705916, 0),
        ("2025", "DE", "84073499", 0, 0, 0, 1900000, 1089539690, 25000),
    ]


def test_statistik_at_partner_facade_keeps_three_digit_codes(tmp_path: Path) -> None:
    csv_path = tmp_path / "OGD_1531kn2_Aussenhandel_4.csv"
    csv_path.write_bytes(
        (
            "C-SDBTIJ-0;C-UBL1531-0;F-AHG-EINWERT;F-AHG-AUSWERT\r\n"
            "SDBTIJ-2007;001;3674128747;4134963386\r\n"
            "SDBTIJ-2025;004;63433709056;56193403776\r\n"
            "SDBTIJ-2025;977;12;0\r\n"
        ).encode("utf-8")
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('goods_partner_annual', [csv_path])}) ORDER BY year, partner"
    )

    assert [d[0] for d in result.description] == COLUMNS["goods_partner_annual"]
    assert result.fetchall() == [
        ("2007", "001", 3674128747, 4134963386),
        ("2025", "004", 63433709056, 56193403776),
        ("2025", "977", 12, 0),
    ]


def test_statistik_at_small_series_facades_strip_prefixes(tmp_path: Path) -> None:
    watlas = tmp_path / "OGD_watlas12_WATLAS_12.csv"
    watlas.write_bytes(
        (
            "C-WIAJAHR-1;C-WIASITC-1;C-WIAAHLAND-1;F-SUMEINF-1;F-SUMAUSF-1;F-WVKBL-1\r\n"
            "1995;0;0;48548061;42151143;-6396918\r\n"
            "2025;10;48;1234;5678;4444\r\n"
        ).encode("utf-8")
    )
    sitc = tmp_path / "OGD_ahlgrhs_Aussenhandel_2.csv"
    sitc.write_bytes(
        (
            "C-AHLGR-0;C-SDBTIJ-0;C-SITC1-0;F-EIN-WERT;F-AUS-WERT\r\n"
            "AHLGR-I00;SDBTIJ-1995;SITC1-0;2561694551;1395171343\r\n"
            "AHLGR-I00;SDBTIJ-2025;SITC1-7;67740534473;70630633073\r\n"
        ).encode("utf-8")
    )
    groups = tmp_path / "OGD_ahlgrhs_Aussenhandel_3.csv"
    groups.write_bytes(
        (
            "C-SDBTIJ-0;C-AHLGR-0;F-EIN-WERT;F-AUS-WERT\r\n"
            "SDBTIJ-1995;AHLGR-I00;48548060728;42151142620\r\n"
            "SDBTIJ-2025;AHLGR-L16;129030932424;129109014044\r\n"
        ).encode("utf-8")
    )
    con = duckdb.connect()

    result = con.execute(f"SELECT * FROM ({_local_facade_sql('goods_sitc_partner_annual', [watlas])}) ORDER BY year")
    assert [d[0] for d in result.description] == COLUMNS["goods_sitc_partner_annual"]
    assert [d[1] for d in result.description] == ["VARCHAR"] * 3 + ["BIGINT"] * 3
    assert result.fetchall() == [
        ("1995", "0", "0", 48548061, 42151143, -6396918),
        ("2025", "10", "48", 1234, 5678, 4444),
    ]

    result = con.execute(f"SELECT * FROM ({_local_facade_sql('goods_sitc_annual', [sitc])}) ORDER BY year")
    assert [d[0] for d in result.description] == COLUMNS["goods_sitc_annual"]
    assert result.fetchall() == [
        ("1995", "0", 2561694551, 1395171343),
        ("2025", "7", 67740534473, 70630633073),
    ]

    result = con.execute(f"SELECT * FROM ({_local_facade_sql('goods_country_group_annual', [groups])}) ORDER BY year")
    assert [d[0] for d in result.description] == COLUMNS["goods_country_group_annual"]
    assert result.fetchall() == [
        ("1995", "I00", 48548060728, 42151142620),
        ("2025", "L16", 129030932424, 129109014044),
    ]


def test_statistik_at_trade_hints_explain_concepts_units_and_codes() -> None:
    tables = _tables()

    cn8 = tables["goods_cn8_partner_annual"]
    assert "leading zeros" in cn8["columns_hint"]["cn8"].casefold()
    assert "A10-" in cn8["columns_hint"]["year"]
    for special in ("QP", "QX", "XI", "XK", "XS", "XU"):
        assert special in cn8["columns_hint"]["partner"]
    cn8_warnings = "\n".join(cn8["warnings"])
    assert "separate columns" in cn8_warnings
    assert "EU concept" in cn8_warnings
    assert "404" in cn8_warnings
    assert "eurostat.comext.ds-045409" in cn8_warnings
    assert "czso.trade" in cn8_warnings

    partner = tables["goods_partner_annual"]
    assert "'004' Germany" in partner["columns_hint"]["partner"]
    assert "not ISO" in partner["columns_hint"]["partner"]
    assert "OGD_1531kn2_Aussenhandel_4_C-UBL1531-0.csv" in partner["columns_hint"]["partner"]

    watlas = tables["goods_sitc_partner_annual"]
    assert "offset by one" in watlas["columns_hint"]["sitc"]
    assert "thousand euro" in watlas["columns_hint"]["imports_eur_thousand"]
    watlas_warnings = "\n".join(watlas["warnings"])
    assert "thousand EUR" in watlas_warnings
    assert "Never sum" in watlas_warnings
    assert "2024" in watlas_warnings and "mineral fuels" in watlas_warnings

    sitc = tables["goods_sitc_annual"]
    assert "SITC1-" in sitc["columns_hint"]["sitc1"]
    assert "No total row" in sitc["columns_hint"]["sitc1"]

    groups = tables["goods_country_group_annual"]
    for code in ("I00", "K01", "L16", "K90", "L65"):
        assert f"'{code}'" in groups["columns_hint"]["country_group"]
    assert "never sum across groups" in "\n".join(groups["warnings"])
