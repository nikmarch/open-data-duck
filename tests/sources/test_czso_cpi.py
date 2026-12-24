from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "czso.cpi"
NAMESPACE = "odd.czso_cpi.latest"
TABLE_ID = "cpi_coicop"
REF = f"{NAMESPACE}.{TABLE_ID}"
CSV_URL = "https://data.csu.gov.cz/opendata/sady/CEN0101E/distribuce/csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The 17 upstream headers in file order (Czech label column + code column pairs)
# and the read_csv columns schema the facade pins them to.
UPSTREAM_HEADERS = [
    "Ukazatel", "IndicatorType", "Typ indexu", "TYPUDAJE4A",
    "Klasifikace COICOP 2018-Oddíl", "CZCOICOP2.CZCOP1",
    "Klasifikace COICOP 2018-Skupina a třída", "CZCOICOP2.CZCOP23",
    "Skupiny domácností", "EKAKTIOCDS", "Území", "UZ02P",
    "Měsíce, měsíční kumulace, měsíce klouzavých průměrů, čtvrtletí, roky", "CASMKMQRM12",
    "Hodnota", "MJ_TEXT", "MJ_SYMBOL",
]
READ_COLUMNS = {
    "indicator_label": "VARCHAR",
    "indicator_type": "VARCHAR",
    "index_type_name": "VARCHAR",
    "index_type": "VARCHAR",
    "coicop_division_label": "VARCHAR",
    "coicop_division": "VARCHAR",
    "coicop_group_label": "VARCHAR",
    "coicop_group": "VARCHAR",
    "household_group_label": "VARCHAR",
    "household_group": "VARCHAR",
    "territory_label": "VARCHAR",
    "territory": "VARCHAR",
    "period_label": "VARCHAR",
    "period": "VARCHAR",
    "value": "DOUBLE",
    "unit_label": "VARCHAR",
    "unit_symbol": "VARCHAR",
}
# Facade output: the read columns plus two ODD-derived columns.
FACADE_COLUMNS = [
    "indicator_label", "indicator_type", "index_type_name", "index_type",
    "coicop_division_label", "coicop_division", "coicop_division_en",
    "coicop_group_label", "coicop_group", "household_group_label", "household_group",
    "territory_label", "territory", "period_label", "period", "period_type",
    "value", "unit_label", "unit_symbol",
]
INDEX_TYPES = ("IZ2025", "IZ2015", "IV202512", "IR", "IM", "KP", "TR", "PR")
DIVISIONS_EN = {
    "0": "All items",
    "01": "Food and non-alcoholic beverages",
    "02": "Alcoholic beverages, tobacco and narcotics",
    "03": "Clothing and footwear",
    "04": "Housing, water, electricity, gas and other fuels",
    "05": "Furnishings, household equipment and routine household maintenance",
    "06": "Health",
    "07": "Transport",
    "08": "Information and communication",
    "09": "Recreation, sport and culture",
    "10": "Education services",
    "11": "Restaurants and accommodation services",
    "12": "Insurance and financial services",
    "13": "Personal care, social protection and miscellaneous goods and services",
}
PERIOD_TYPES = ("month", "cumulative", "quarter", "year", "moving_average")


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _sample_csv(tmp_path: Path) -> Path:
    # Quoted comma CSV with CRLF endings as ČSÚ publishes it: label/code pairs, an empty
    # group code on division-level rows, a non-breaking space in a class label, every
    # period family, and the codes the sniffer would turn into BIGINT (6134, 0, 14, 01).
    header = ",".join(f'"{column}"' for column in UPSTREAM_HEADERS)
    rows = [
        '"Index spotřebitelských cen (životních nákladů)","6134","Bazický index (2025 = 100)","IZ2025","Úhrn","0","","","Domácnosti celkem","0","Česko","CZ","leden 2015","2015-01","64.2","procento","%"',
        '"Index spotřebitelských cen (životních nákladů)","6134","Bazický index (2025 = 100)","IZ2025","Úhrn","0","","","Domácnosti celkem","0","Česko","CZ","leden 2015","2015-01K","64.2","procento","%"',
        '"Index spotřebitelských cen (životních nákladů)","6134","Meziroční index","IR","Úhrn","0","","","Domácnosti celkem","0","Česko","CZ","listopad 2026","2026-11","102.4","procento","%"',
        '"Index spotřebitelských cen (životních nákladů)","6134","Míra inflace","PR","Úhrn","0","","","Domácnosti celkem","0","Česko","CZ","2025","2025","2.5","procento","%"',
        '"Index spotřebitelských cen (životních nákladů)","6134","Meziroční index","IR","Potraviny a nealkoholické nápoje","01","","","Domácnosti celkem","0","Česko","CZ","3. čtvrtletí 2026","2026-Q3","96.4","procento","%"',
        '"Index spotřebitelských cen (životních nákladů)","6134","Bazický index (2015 = 100)","IZ2015","Potraviny a nealkoholické nápoje","01","Obiloviny a výrobky z\u00a0obilovin","0111","Důchodci celkem","14","Česko","CZ","listopad 2026","2026-11","149.9","procento","%"',
        '"Index spotřebitelských cen (životních nákladů)","6134","Podíl klouzavých průměrů","KP","Doprava","07","Pohonné hmoty a maziva pro osobní dopravní prostředky","0722","Domácnosti celkem","0","Praha","554782","listopad 2026","2026-12M11","118.3","procento","%"',
    ]
    csv_path = tmp_path / "CEN0101E.csv"
    csv_path.write_bytes(("\r\n".join([header, *rows]) + "\r\n").encode("utf-8"))
    return csv_path


def _facade_sql_for(csv_path: Path) -> str:
    path = _discovery_row()[2]
    assert f"read_csv('{CSV_URL}'" in path
    return path.replace(f"read_csv('{CSV_URL}'", f"read_csv('{csv_path.as_posix()}'")


def test_czso_cpi_is_a_keyless_cc_by_csu_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    assert "Czech Statistical Office" in source["authority"]
    assert "ČSÚ" in source["authority"]
    assert "CEN0101E" in source["authority"]
    assert source["attribution"].startswith("Source: Czech Statistical Office (ČSÚ)")
    assert "CEN0101E" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-csu-opendata-csv", "url": CSV_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_czso_cpi_is_classified_as_developed_national_statistics() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify)[1] == "developed-national"


def test_czso_cpi_table_contract() -> None:
    table = _table()

    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert list(table["columns_hint"]) == FACADE_COLUMNS
    index_hint = table["columns_hint"]["index_type"]
    for index_type in INDEX_TYPES:
        assert f"'{index_type}'" in index_hint
    assert "never aggregate across index types" in index_hint.casefold()
    assert "leading zero" in table["columns_hint"]["coicop_division"].casefold()
    assert "null" in table["columns_hint"]["coicop_group"].casefold()
    assert "'14'" in table["columns_hint"]["household_group"]
    assert "'554782'" in table["columns_hint"]["territory"]
    for period_type in PERIOD_TYPES:
        assert f"'{period_type}'" in table["columns_hint"]["period_type"]
    assert "percent" in table["columns_hint"]["value"].casefold()
    assert len(table["ask_for"]) == 4


def test_czso_cpi_warnings_cover_index_types_period_families_and_levels() -> None:
    warnings = "\n".join(_table()["warnings"])
    folded = warnings.casefold()

    assert "always filter index_type" in folded
    for index_type in INDEX_TYPES:
        assert f"'{index_type}'" in warnings
    assert "always filter one period family" in folded
    assert "'2026-11K'" in warnings and "'2026-12M11'" in warnings and "'2026-Q3'" in warnings
    assert "do not sum across coicop levels" in folded
    assert "coicop_group is null" in folded
    assert "czech only" in folded
    assert "pensioner" in folded and "prague" in folded
    assert "not the eu-harmonised hicp" in folded
    assert "CEN0101A" in warnings and "CEN0101B" in warnings
    assert "eurostat.dissemination-api" in warnings
    assert "refreshed in place" in folded
    assert "api/katalog/v1/sady/CEN0101E" in warnings
    assert "create table as" in folded
    assert "explicit columns schema" in folded
    assert "czso.trade" in warnings and "csu.volby_ps" in warnings
    assert "smoke sample on 2026-12-22" in folded
    assert "265,207 rows" in warnings


def test_czso_cpi_validation_pair_matches_the_issue_query() -> None:
    table = _table()
    [validation] = table["validations"]
    expected_periods = "IN ('2026-10', '2026-11')"
    expected_types = "IN ('IZ2025', 'IR', 'IM', 'PR')"

    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["period", "index_type"]
    assert validation["limit"] == 10
    direct_sql = validation["direct_sql"]
    assert f"read_csv('{CSV_URL}', header = true, all_varchar = true)" in direct_sql
    assert 'CASMKMQRM12 AS period, TYPUDAJE4A AS index_type, "Typ indexu" AS index_type_name, CAST(Hodnota AS DOUBLE) AS value' in direct_sql
    assert "WHERE UZ02P = 'CZ' AND \"CZCOICOP2.CZCOP1\" = '0' AND EKAKTIOCDS = '0'" in direct_sql
    assert f"AND CASMKMQRM12 {expected_periods} AND TYPUDAJE4A {expected_types}" in direct_sql
    odd_sql = validation["odd_sql"]
    assert f"FROM {REF}" in odd_sql
    assert "read_csv" not in odd_sql
    assert "SELECT period, index_type, index_type_name, value" in odd_sql
    assert "WHERE territory = 'CZ' AND coicop_division = '0' AND household_group = '0'" in odd_sql
    assert f"AND period {expected_periods} AND index_type {expected_types}" in odd_sql
    for sql in (direct_sql, odd_sql):
        assert "ORDER BY period, index_type" in sql
        assert "LIMIT 10" in sql


def test_czso_cpi_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    # Native source SQL validation rejects any semicolon except the trailing one.
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == (TABLE_ID, "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    assert f"FROM read_csv('{CSV_URL}', header = true, quote = '\"', escape = '\"', columns = {{" in path
    for column, duck_type in READ_COLUMNS.items():
        assert f"'{column}': '{duck_type}'" in path, column
    for code, name_en in DIVISIONS_EN.items():
        assert f"WHEN '{code}' THEN '{name_en}'" in path, code
    assert " AS coicop_division_en" in path
    assert " AS period_type" in path


def test_czso_cpi_facade_pins_codes_as_text_and_derives_division_and_period_type(tmp_path: Path) -> None:
    local_sql = _facade_sql_for(_sample_csv(tmp_path))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()
    assert [row[0] for row in described] == FACADE_COLUMNS
    types = {row[0]: row[1] for row in described}
    assert types["value"] == "DOUBLE"
    assert all(types[column] == "VARCHAR" for column in FACADE_COLUMNS if column != "value")

    rows = con.execute(
        "SELECT period, period_type, index_type, coicop_division, coicop_division_en, coicop_group, coicop_group_label,"
        " household_group, territory, indicator_type, value, unit_symbol"
        f" FROM ({local_sql}) ORDER BY period, index_type, coicop_division, coalesce(coicop_group, '')"
    ).fetchall()
    assert rows == [
        ("2015-01", "month", "IZ2025", "0", "All items", None, None, "0", "CZ", "6134", 64.2, "%"),
        ("2015-01K", "cumulative", "IZ2025", "0", "All items", None, None, "0", "CZ", "6134", 64.2, "%"),
        ("2025", "year", "PR", "0", "All items", None, None, "0", "CZ", "6134", 2.5, "%"),
        ("2026-11", "month", "IR", "0", "All items", None, None, "0", "CZ", "6134", 102.4, "%"),
        ("2026-11", "month", "IZ2015", "01", "Food and non-alcoholic beverages", "0111", "Obiloviny a výrobky z\u00a0obilovin", "14", "CZ", "6134", 149.9, "%"),
        ("2026-12M11", "moving_average", "KP", "07", "Transport", "0722", "Pohonné hmoty a maziva pro osobní dopravní prostředky", "0", "554782", "6134", 118.3, "%"),
        ("2026-Q3", "quarter", "IR", "01", "Food and non-alcoholic beverages", None, None, "0", "CZ", "6134", 96.4, "%"),
    ]


def test_czso_cpi_period_type_classifies_every_published_code_shape() -> None:
    path = _discovery_row()[2]
    case_expr = path[path.index("CASE WHEN period LIKE") : path.index(" AS period_type")]
    rows = duckdb.connect().execute(
        f"SELECT period, {case_expr} FROM (VALUES ('2015-01'), ('2026-11'), ('2015-01K'), ('2026-11K'), ('2015-Q1'),"
        " ('2026-Q3'), ('2015'), ('2025'), ('2015-12M01'), ('2026-12M11'), ('2015-12M12')) AS t(period)"
    ).fetchall()
    assert rows == [
        ("2015-01", "month"), ("2026-11", "month"),
        ("2015-01K", "cumulative"), ("2026-11K", "cumulative"),
        ("2015-Q1", "quarter"), ("2026-Q3", "quarter"),
        ("2015", "year"), ("2025", "year"),
        ("2015-12M01", "moving_average"), ("2026-12M11", "moving_average"), ("2015-12M12", "moving_average"),
    ]
