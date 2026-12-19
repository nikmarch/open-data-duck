from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "czso.trade"
NAMESPACE = "odd.czso_trade.latest"
OPENDATA_BASE = "https://data.csu.gov.cz/opendata/sady/"
MONTHLY_COLUMNS = {
    "indicator_label": "VARCHAR",
    "indicator_type": "VARCHAR",
    "commodity_label": "VARCHAR",
    "cn8": "VARCHAR",
    "partner_label": "VARCHAR",
    "partner": "VARCHAR",
    "territory_label": "VARCHAR",
    "territory": "VARCHAR",
    "month_label": "VARCHAR",
    "month": "VARCHAR",
    "value_czk_mn": "DOUBLE",
    "unit_label": "VARCHAR",
    "unit_symbol": "VARCHAR",
}
ANNUAL_COLUMNS = {
    "indicator_label": "VARCHAR",
    "indicator_type": "VARCHAR",
    "territory_label": "VARCHAR",
    "territory": "VARCHAR",
    "year_label": "VARCHAR",
    "year": "VARCHAR",
    "cpa_label": "VARCHAR",
    "cpa": "VARCHAR",
    "partner_label": "VARCHAR",
    "partner": "VARCHAR",
    "adjustment_label": "VARCHAR",
    "adjustment": "VARCHAR",
    "price_type_label": "VARCHAR",
    "price_type": "VARCHAR",
    "value_czk_mn": "DOUBLE",
    "unit_label": "VARCHAR",
    "unit_symbol": "VARCHAR",
}
# table id -> (ČSÚ dataset code, flow codes)
MONTHLY_TABLES = {
    "goods_kn8_partner_monthly": ("VZO01AM", ("8491", "8476")),
    "goods_movement_kn8_partner_monthly": ("VZO01BM", ("5755", "5754")),
}
ANNUAL_TABLE = "goods_cpa_partner_annual"
ALL_TABLES = [*MONTHLY_TABLES, ANNUAL_TABLE]
READER_OPTIONS_PREFIX = {"header": True, "quote": '"', "escape": '"'}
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


def _csv_url(code: str) -> str:
    return f"{OPENDATA_BASE}{code}/distribuce/csv"


def test_czso_trade_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    assert "Czech Statistical Office" in source["authority"]
    assert "ČSÚ" in source["authority"]
    assert source["attribution"].startswith("Source: Czech Statistical Office (ČSÚ)")
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == _csv_url("VZOOR")
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ALL_TABLES
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_czso_trade_monthly_validation_pairs_match() -> None:
    for table_id, (code, _flows) in MONTHLY_TABLES.items():
        table = _table(table_id)
        [validation] = table["validations"]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["month", "indicator_type"]
        assert validation["limit"] == 3
        assert f"'{_csv_url(code)}'" in validation["direct_sql"]
        assert "header = true, quote = '\"', escape = '\"'" in validation["direct_sql"]
        for column, duck_type in MONTHLY_COLUMNS.items():
            assert f"'{column}': '{duck_type}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert "SELECT month, indicator_type, cn8, partner, value_czk_mn" in sql
            # The 5 GB files are only affordable in CI because the inner LIMIT stops the scan early.
            assert "WHERE" not in sql
            assert sql.count("LIMIT 3") == 2
            assert "ORDER BY month, indicator_type" in sql


def test_czso_trade_annual_validation_pair_matches() -> None:
    table = _table(ANNUAL_TABLE)
    [validation] = table["validations"]
    expected_where = "WHERE indicator_type = '8491' AND partner = 'DE' AND cpa = '29' AND year >= '2023'"

    assert table["ref"] == f"{NAMESPACE}.{ANNUAL_TABLE}"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["year"]
    assert validation["limit"] == 3
    assert f"'{_csv_url('VZOOR')}'" in validation["direct_sql"]
    assert "header = true, quote = '\"', escape = '\"'" in validation["direct_sql"]
    for column, duck_type in ANNUAL_COLUMNS.items():
        assert f"'{column}': '{duck_type}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "SELECT year, indicator_type, partner, cpa, value_czk_mn" in sql
        assert expected_where in sql
        assert "ORDER BY year DESC" in sql
        assert "LIMIT 3" in sql


def test_czso_trade_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    # Native source SQL validation rejects any semicolon except the trailing one.
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == ALL_TABLES
    by_name = {row[0]: row for row in rows}
    for table_id, (code, _flows) in MONTHLY_TABLES.items():
        name, reader, path, layer, reader_options = by_name[table_id]
        assert (reader, path, layer) == ("read_csv", _csv_url(code), None)
        assert json.loads(reader_options) == {**READER_OPTIONS_PREFIX, "columns": MONTHLY_COLUMNS}
    name, reader, path, layer, reader_options = by_name[ANNUAL_TABLE]
    assert (reader, path, layer) == ("read_csv", _csv_url("VZOOR"), None)
    assert json.loads(reader_options) == {**READER_OPTIONS_PREFIX, "columns": ANNUAL_COLUMNS}


def test_czso_trade_monthly_reader_options_keep_codes_and_doubled_quotes(tmp_path: Path) -> None:
    # Quoted comma CSV with CRLF endings. The sniffer would type IndicatorType and KN8 as BIGINT
    # (dropping the leading zero of 01012100) and chokes on the RFC 4180 doubled quote in the
    # beef label, so the facade pins quote/escape and the column schema.
    csv_path = tmp_path / "VZO01AM.csv"
    csv_path.write_bytes(
        (
            '"Ukazatel","IndicatorType","Druh zboží","KN8","Země","CZEM","Území","Uz0","Měsíce","CasM","Hodnota","MJ_TEXT","MJ_SYMBOL"\r\n'
            '"Vývoz (v mil. Kč, FOB)","8491","Celkem","0","Slovinsko","SI","Česko","CZ","leden 2005","2005-01","790.0","milion korun českých","mil. Kč"\r\n'
            '"Vývoz (v mil. Kč, FOB)","8491","Celkem","0","Celkem","0","Česko","CZ","prosinec 2025","2025-12","358761.463982","milion korun českých","mil. Kč"\r\n'
            '"Vývoz (v mil. Kč, FOB)","8491","„Kompenzované"" čtvrti hovězího masa, nevykostěné, čerstvé nebo chlazené","02012020","Slovensko","SK","Česko","CZ","leden 2020","2020-01","1.643654","milion korun českých","mil. Kč"\r\n'
            '"Dovoz (v mil. Kč, CIF)","8476","Živí koně, čistokrevná plemenná zvířata","01012100","Německo","DE","Česko","CZ","září 2026","2026-09","0.0","milion korun českých","mil. Kč"\r\n'
        ).encode("utf-8")
    )
    rows = duckdb.connect().execute(
        """
        SELECT month, indicator_type, cn8, partner, value_czk_mn, commodity_label
        FROM read_csv(?, header = true, quote = '"', escape = '"', columns = ?)
        ORDER BY month, indicator_type
        """,
        [str(csv_path), MONTHLY_COLUMNS],
    ).fetchall()
    assert rows == [
        ("2005-01", "8491", "0", "SI", 790.0, "Celkem"),
        ("2020-01", "8491", "02012020", "SK", 1.643654, "„Kompenzované\" čtvrti hovězího masa, nevykostěné, čerstvé nebo chlazené"),
        ("2025-12", "8491", "0", "0", 358761.463982, "Celkem"),
        ("2026-09", "8476", "01012100", "DE", 0.0, "Živí koně, čistokrevná plemenná zvířata"),
    ]


def test_czso_trade_annual_reader_options_keep_cpa_leading_zero(tmp_path: Path) -> None:
    csv_path = tmp_path / "VZOOR.csv"
    csv_path.write_bytes(
        (
            '"Ukazatel","IndicatorType","Území","Uz0","Roky","CasR","CZCPA","CZCPAZO","Země","CZEMZO","Očištění","OCIST1","Typ ceny","TYPCENA1","Hodnota","MJ_TEXT","MJ_SYMBOL"\r\n'
            '"Vývoz (v mil. Kč, FOB)","8491","Česko","CZ","2015","2015","Celkem","0","Svět celkem","C","Bez očištění","0","Běžné ceny","0","3262971.222752","milion korun českých","mil. Kč"\r\n'
            '"Vývoz (v mil. Kč, FOB)","8491","Česko","CZ","2025","2025","01 Produkty zemědělství a myslivosti a související služby","01","Německo","DE","Bez očištění","0","Běžné ceny","0","12345.5","milion korun českých","mil. Kč"\r\n'
            '"Vývoz (meziroční index)","8491I","Česko","CZ","2025","2025","Celkem","0","Svět celkem","C","Bez očištění","0","Běžné ceny","0","102.3152368551","%","%"\r\n'
            '"Bilance (v mil. Kč)","8500","Česko","CZ","2025","2025","Celkem","0","EU27_2020","68","Bez očištění","0","Běžné ceny","0","-1500.25","milion korun českých","mil. Kč"\r\n'
        ).encode("utf-8")
    )
    rows = duckdb.connect().execute(
        """
        SELECT year, indicator_type, partner, cpa, adjustment, price_type, value_czk_mn, unit_symbol
        FROM read_csv(?, header = true, quote = '"', escape = '"', columns = ?)
        ORDER BY year, indicator_type
        """,
        [str(csv_path), ANNUAL_COLUMNS],
    ).fetchall()
    assert rows == [
        ("2015", "8491", "C", "0", "0", "0", 3262971.222752, "mil. Kč"),
        ("2025", "8491", "DE", "01", "0", "0", 12345.5, "mil. Kč"),
        ("2025", "8491I", "C", "0", "0", "0", 102.3152368551, "%"),
        ("2025", "8500", "68", "0", "0", "0", -1500.25, "mil. Kč"),
    ]


def test_czso_trade_columns_hint_and_warnings() -> None:
    for table_id, (code, flows) in MONTHLY_TABLES.items():
        table = _table(table_id)
        assert set(table["columns_hint"]) == set(MONTHLY_COLUMNS)
        flow_hint = table["columns_hint"]["indicator_type"]
        for flow in flows:
            assert f"'{flow}'" in flow_hint
        assert "never sum" in flow_hint.casefold()
        assert "leading zeros" in table["columns_hint"]["cn8"].casefold()
        assert "czk million" in table["columns_hint"]["value_czk_mn"].casefold()
        warnings = "\n".join(table["warnings"]).casefold()
        assert "5." in warnings and "gb" in warnings
        assert "create table as" in warnings
        assert "imputation" in warnings
        assert "concept" in warnings
        assert "czk million" in warnings
        assert "refreshed in place" in warnings
        assert f"metadata/sady/{code.casefold()}?verze=" in warnings
        assert "escape" in warnings
        assert "smoke sample on 2026-12-19" in warnings

    national = _table("goods_kn8_partner_monthly")
    national_warnings = "\n".join(national["warnings"])
    assert "eurostat.comext.ds-045409" in national_warnings
    assert "tulli.uljas" in national_warnings
    assert "goods_movement_kn8_partner_monthly" in national_warnings

    movement = _table("goods_movement_kn8_partner_monthly")
    movement_warnings = "\n".join(movement["warnings"])
    assert "goods_kn8_partner_monthly" in movement_warnings
    assert "VZO01CM" in movement_warnings and "VZO01DM" in movement_warnings

    annual = _table(ANNUAL_TABLE)
    assert set(annual["columns_hint"]) == set(ANNUAL_COLUMNS)
    indicator_hint = annual["columns_hint"]["indicator_type"]
    for indicator in ("8491", "8476", "8492", "8500", "8491I", "8476I", "8492I"):
        assert f"'{indicator}'" in indicator_hint
    assert "leading zeros" in annual["columns_hint"]["cpa"].casefold()
    assert "never sum" in annual["columns_hint"]["partner"].casefold()
    annual_warnings = "\n".join(annual["warnings"]).casefold()
    assert "always filter indicator_type" in annual_warnings
    assert "metadata/sady/vzoor?verze=4" in annual_warnings
    assert "smoke sample on 2026-12-19" in annual_warnings
