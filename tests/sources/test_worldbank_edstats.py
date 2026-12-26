from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "worldbank.edstats"
NAMESPACE = "odd.worldbank_edstats.x2023"
ARCHIVE_URL = "https://databankfiles.worldbank.org/public/ddpext_download/EdStats_CSV.zip"
MEMBERS = {
    "indicators": "EdStatsData.csv",
    "series": "EdStatsSeries.csv",
    "country": "EdStatsCountry.csv",
}
# indicators is unpivoted from the wide 1970-2100 year columns through the sql
# reader; series and country are small lookup members read directly.
TABLES = {
    "indicators": ("sql", ["country_code", "country_name", "indicator_code", "indicator_name", "year", "value"]),
    "series": ("read_csv", ["Series Code", "Topic", "Indicator Name", "Short definition", "Long definition", "Unit of measure", "Periodicity", "Aggregation method", "Source", "License Type"]),
    "country": ("read_csv", ["Country Code", "Short Name", "Long Name", "2-alpha code", "Region", "Income Group", "Lending category", "Currency Unit"]),
}
VALIDATION_SHAPES = {
    "indicators": (["country_code", "year"], 8, "WHERE indicator_code = 'SE.PRM.ENRR' AND country_code IN ('BRA', 'FRA', 'IND', 'NGA')"),
    "series": (["Series Code"], 2, "WHERE \"Series Code\" IN ('SE.PRM.ENRR', 'LO.PISA.MAT')"),
    "country": (["Country Code"], 2, "WHERE \"Country Code\" IN ('BRA', 'WLD')"),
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


def test_worldbank_edstats_is_a_frozen_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["education"]
    assert source["geography"] == [{"level": "global"}]
    assert source["license_url"] == "https://datacatalog.worldbank.org/public-licenses?fragment=cc"
    assert "CC BY 4.0" in source["attribution"]
    assert "endorsement" in source["attribution"]
    assert "terms-conditions/datasets" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == ARCHIVE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)

    # Frozen snapshot: the release is pinned, not floating.
    assert duckdb.connect().execute(source["release"]["latest"]["resolve_sql"]).fetchall() == [("2023",)]


def test_worldbank_edstats_discover_sql_unpivots_only_indicators() -> None:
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
    assert paths["series"] == f"zip://{ARCHIVE_URL}/EdStatsSeries.csv"
    assert paths["country"] == f"zip://{ARCHIVE_URL}/EdStatsCountry.csv"

    # The nested table SQL is itself source-controlled SQL: single statement, no blocked tokens.
    indicators_sql = paths["indicators"]
    assert ";" not in indicators_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", indicators_sql.lower())) & NATIVE_BLOCKED_TOKENS
    assert f"read_csv('zip://{ARCHIVE_URL}/EdStatsData.csv', header = true, all_varchar = true)" in indicators_sql
    assert "SELECT * EXCLUDE (column69)" in indicators_sql
    assert "UNPIVOT" in indicators_sql
    assert "ON COLUMNS('^[0-9][0-9][0-9][0-9]$')" in indicators_sql
    assert "INTO NAME year VALUE value" in indicators_sql
    assert "CAST(year AS INTEGER) AS year" in indicators_sql
    assert "CAST(value AS DOUBLE) AS value" in indicators_sql
    for alias in ("country_code", "country_name", "indicator_code", "indicator_name"):
        assert f"AS {alias}" in indicators_sql


def test_worldbank_edstats_columns_hint_match_facade_columns() -> None:
    for table_id, (_, columns) in TABLES.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == columns
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert ROW_DATE.fullmatch(table["rows_as_of"])

    indicators = _table("indicators")
    assert indicators["columns_hint"]["year"].startswith("INTEGER ")
    assert indicators["columns_hint"]["value"].startswith("DOUBLE ")


def test_worldbank_edstats_validation_pairs_pin_the_2023_snapshot() -> None:
    for table_id, (order_by, limit, where) in VALIDATION_SHAPES.items():
        table = _table(table_id)
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "x2023"
        assert validation["source_release"] == "2023-01-18"
        assert "source_release_floats" not in validation
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert f"read_csv('zip://{ARCHIVE_URL}/{MEMBERS[table_id]}', header = true" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "zip://" not in validation["odd_sql"]
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert where in validation[sql_field]
            assert f"LIMIT {limit}" in validation[sql_field]

    # Only the direct side carries the UNPIVOT; the facade already exposes long rows.
    [indicators_validation] = _table("indicators")["validations"]
    assert "UNPIVOT" in indicators_validation["direct_sql"]
    assert "all_varchar = true" in indicators_validation["direct_sql"]
    assert "column69" in indicators_validation["direct_sql"]
    assert "UNPIVOT" not in indicators_validation["odd_sql"]
    assert "year IN ('2010', '2014', '2015')" in indicators_validation["direct_sql"]
    assert "year IN (2010, 2014, 2015)" in indicators_validation["odd_sql"]


def test_worldbank_edstats_warns_about_scale_freeze_and_projections() -> None:
    indicators = _table("indicators")
    warnings = "\n".join(indicators["warnings"])
    for fragment in ["5,082,201", "always filter indicator_code and country_code", "Frozen snapshot", "2023-01-18",
                     "unesco_uis.sdg", "worldbank.wdi.indicators", "projection", "Region IS NOT NULL",
                     "no published value, not zero", "39 MB", "zipfs", "all_varchar"]:
        assert fragment in warnings
    ask_for = " ".join(indicators["ask_for"])
    assert "projection" in ask_for
    assert "aggregates" in ask_for

    series = _table("series")
    assert "Source" in series["columns_hint"]
    assert "2023-01-18" in "\n".join(series["warnings"])

    country = _table("country")
    assert "27 are aggregates" in "\n".join(country["warnings"])


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live World Bank EdStats archive through community zipfs",
)
def test_worldbank_edstats_live_members_expose_documented_columns() -> None:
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

    # The frozen snapshot keeps the smoke values from the issue.
    rows = connection.execute(
        f"SELECT country_code, year, round(value, 2) FROM ({discovered['indicators']}) "
        "WHERE indicator_code = 'SE.PRM.ENRR' AND country_code IN ('BRA', 'FRA', 'IND', 'NGA') AND year IN (2010, 2014, 2015) "
        "ORDER BY country_code, year"
    ).fetchall()
    assert rows == [
        ("BRA", 2014, 111.06), ("BRA", 2015, 115.34),
        ("FRA", 2010, 108.26), ("FRA", 2014, 105.36),
        ("IND", 2010, 109.18), ("IND", 2014, 107.92), ("IND", 2015, 108.6),
        ("NGA", 2010, 84.72),
    ]
