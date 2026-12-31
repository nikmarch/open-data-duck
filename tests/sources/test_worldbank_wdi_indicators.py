from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "worldbank.wdi.indicators"
NAMESPACE = "odd.worldbank_wdi.latest"
ARCHIVE_URL = "https://databankfiles.worldbank.org/public/ddpext_download/WDI_CSV.zip"
MEMBERS = {
    "indicators": "WDICSV.csv",
    "series": "WDISeries.csv",
    "country": "WDICountry.csv",
}
# indicators is unpivoted from the wide 1960-2025 year columns through the sql
# reader; series and country are small lookup members read directly.
TABLES = {
    "indicators": ("sql", ["country_code", "country_name", "indicator_code", "indicator_name", "year", "value"]),
    "series": ("read_csv", ["Series Code", "Topic", "Indicator Name", "Long definition", "Unit of measure", "Aggregation method", "Source", "License Type"]),
    "country": ("read_csv", ["Country Code", "Short Name", "Long Name", "2-alpha code", "Region", "Income Group", "Lending category", "Currency Unit"]),
}
VALIDATION_SHAPES = {
    "indicators": (["country_code"], 5, "WHERE indicator_code = 'NY.GDP.MKTP.CD' AND country_code IN ('USA', 'DEU', 'JPN', 'IND', 'KEN')"),
    "series": (["Series Code"], 2, "WHERE \"Series Code\" IN ('NY.GDP.MKTP.CD', 'SP.POP.TOTL')"),
    "country": (["Country Code"], 4, "WHERE \"Country Code\" IN ('USA', 'KEN', 'WLD', 'HIC')"),
}
# Mirrors the native ValidateSourceControlledSql blocklist (alphanumeric tokenizer).
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_worldbank_wdi_is_a_queryable_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://datacatalog.worldbank.org/public-licenses?fragment=cc"
    assert "CC BY 4.0" in source["attribution"]
    assert "endorsement" in source["attribution"]
    assert "terms-conditions/datasets" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == ARCHIVE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_worldbank_wdi_discover_sql_unpivots_only_indicators() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    assert "http://" not in discover_sql

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1], row[3], row[4]) for row in rows] == [
        ("country", "read_csv", None, '{"header":true}'),
        ("indicators", "sql", None, None),
        ("series", "read_csv", None, '{"header":true}'),
    ]
    paths = {row[0]: row[2] for row in rows}
    assert paths["series"] == f"zip://{ARCHIVE_URL}/WDISeries.csv"
    assert paths["country"] == f"zip://{ARCHIVE_URL}/WDICountry.csv"

    # The nested table SQL is itself source-controlled SQL: single statement, no blocked tokens.
    indicators_sql = paths["indicators"]
    assert ";" not in indicators_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", indicators_sql.lower())) & NATIVE_BLOCKED_TOKENS
    assert f"read_csv('zip://{ARCHIVE_URL}/WDICSV.csv', header = true)" in indicators_sql
    assert "UNPIVOT" in indicators_sql
    assert "ON COLUMNS('^[0-9][0-9][0-9][0-9]$')" in indicators_sql
    assert "INTO NAME year VALUE value" in indicators_sql
    assert "CAST(year AS INTEGER) AS year" in indicators_sql
    for alias in ("country_code", "country_name", "indicator_code", "indicator_name"):
        assert f"AS {alias}" in indicators_sql


def test_worldbank_wdi_columns_hint_match_facade_columns() -> None:
    for table_id, (_, columns) in TABLES.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == columns
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert ROW_DATE.fullmatch(table["rows_as_of"])

    indicators = _table("indicators")
    assert indicators["rows_estimate"] > 0
    assert indicators["columns_hint"]["year"].startswith("INTEGER ")
    assert indicators["columns_hint"]["value"].startswith("DOUBLE ")
    assert _table("series")["rows_estimate"] > 0
    assert _table("country")["rows_estimate"] > 0


def test_worldbank_wdi_validation_pairs_match_issue() -> None:
    for table_id, (order_by, limit, where) in VALIDATION_SHAPES.items():
        table = _table(table_id)
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert f"read_csv('zip://{ARCHIVE_URL}/{MEMBERS[table_id]}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "zip://" not in validation["odd_sql"]
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert where in validation[sql_field]
            assert f"LIMIT {limit}" in validation[sql_field]

    # Only the direct side carries the UNPIVOT; the facade already exposes long rows.
    [indicators_validation] = _table("indicators")["validations"]
    assert "UNPIVOT" in indicators_validation["direct_sql"]
    assert "UNPIVOT" not in indicators_validation["odd_sql"]
    assert "year = '2023'" in indicators_validation["direct_sql"]
    assert "year = 2023" in indicators_validation["odd_sql"]


def test_worldbank_wdi_warns_about_scale_aggregates_and_sipri_series() -> None:
    indicators = _table("indicators")
    warnings = "\n".join(indicators["warnings"])
    for fragment in ["9,128,583", "always filter indicator_code and country_code", "Region IS NOT NULL",
                     "no published value, not zero", "284 MB", "zipfs", "in place", "SIPRI"]:
        assert fragment in warnings
    assert "aggregates" in " ".join(indicators["ask_for"])

    series = _table("series")
    assert "License Type" in series["columns_hint"]
    assert "SIPRI" in series["columns_hint"]["License Type"]

    country = _table("country")
    assert "48 are aggregates" in "\n".join(country["warnings"])


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live World Bank WDI archive through community zipfs",
)
def test_worldbank_wdi_live_members_expose_documented_columns() -> None:
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    discovered = {row[0]: row[2] for row in connection.execute(_source()["discovery"]["discover_sql"]).fetchall()}
    for table_id, (reader, _) in TABLES.items():
        table = _table(table_id)
        if reader == "sql":
            relation = connection.execute(f"SELECT * FROM ({discovered[table_id]}) LIMIT 0")
        else:
            relation = connection.execute(f"SELECT * FROM read_csv('{discovered[table_id]}', header = true) LIMIT 0")
        observed = {column[0] for column in relation.description}
        assert set(table["columns_hint"]) <= observed


def test_worldbank_wdi_indicators_description_names_common_topics() -> None:
    # Search reads the description, not the 1,497 indicator names in the data.
    description = _table("indicators")["description"].lower()

    for topic in ("births per woman", "life expectancy", "remittances", "poverty", "unemployment"):
        assert topic in description
