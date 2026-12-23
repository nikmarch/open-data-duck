from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "reliefweb.disasters"
NAMESPACE = "odd.reliefweb.latest"
URL = (
    "https://data.humdata.org/dataset/7117aece-abc5-47b8-b5a1-6308db53e7f8/resource/"
    "7303ffbd-c0a9-47f7-9664-2d728a25288b/download/reliefweb-disasters-list.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Upstream CSV header order (hyphenated, no HXL row). The two api.reliefweb.int
# href columns exist upstream but are intentionally not exposed by the facade.
UPSTREAM_COLUMNS = [
    "id", "name", "description", "status", "glide",
    "primary_country-href", "primary_country-id", "primary_country-name", "primary_country-shortname",
    "primary_country-iso3", "primary_country-location-lat", "primary_country-location-lon",
    "primary_type-id", "primary_type-name", "primary_type-code",
    "country-href", "country-id", "country-name", "country-shortname", "country-iso3",
    "country-location-lat", "country-location-lon",
    "type-id", "type-name", "type-code",
    "url", "url_alias", "date-changed", "date-created", "date-event",
]
# Facade column order (snake_case).
FACADE_COLUMNS = [
    "id", "name", "description", "status", "glide",
    "primary_country_iso3", "primary_country_name", "primary_country_shortname", "primary_country_id",
    "primary_country_lat", "primary_country_lon",
    "primary_type_code", "primary_type_name", "primary_type_id",
    "country_iso3", "country_name", "country_shortname", "country_id", "country_lat", "country_lon",
    "type_code", "type_name", "type_id",
    "url", "url_alias", "date_event", "date_created", "date_changed",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _local_sql(path: str, values: str) -> str:
    columns = ", ".join(f'"{column}"' for column in UPSTREAM_COLUMNS)
    return path[: path.index("FROM read_csv(")] + f"FROM (VALUES {values}) AS t({columns})"


def test_reliefweb_disasters_is_a_keyless_cc_by_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("UN OCHA ReliefWeb")
    assert "Humanitarian Data Exchange" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/legalcode"
    assert "CC BY 4.0" in source["attribution"]
    assert "data.humdata.org/dataset/reliefweb-disasters-list" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-url", "url": URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["disasters"]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_reliefweb_disasters_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == "disasters"
    assert reader == "sql"
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{URL}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path
    # Only the CC BY HDX export is used; the appname-gated ReliefWeb API stays out.
    assert "api.reliefweb.int" not in path
    assert "-href" not in path
    for column in UPSTREAM_COLUMNS:
        if column.endswith("-href"):
            continue
        assert f'"{column}"' in path or re.search(rf"\b{column}\b", path), column
    # Every hyphenated upstream column is renamed, so the facade needs no quoting.
    projection = path[: path.index("FROM read_csv(")]
    aliases = re.findall(r" AS ([a-z_0-9]+)", projection)
    assert aliases == [column for column in FACADE_COLUMNS if column not in {"name", "description", "status", "glide", "url", "url_alias"}]
    assert duckdb.connect().execute(f"EXPLAIN {path}") is not None


def test_reliefweb_disasters_facade_renames_and_casts_columns() -> None:
    path = _discovery_row()[2]
    values = (
        "('52091', 'Typhoon Gaemi - Jul 2024', 'Typhoon Gaemi ... [text]', 'past', 'TC-2024-000127-CHN',"
        " 'https://api.reliefweb.int/v2/countries/58', '58', 'China', 'China', 'chn', '36.54', '104.08',"
        " '4618', 'Tropical Cyclone', 'TC',"
        " 'https://api.reliefweb.int/v2/countries/58, https://api.reliefweb.int/v2/countries/188',"
        " '58, 188', 'China, Philippines', 'China, Philippines', 'chn, phl', '36.54, 11.75', '104.08, 122.88',"
        " '4618, 4611', 'Tropical Cyclone, Flood', 'TC, FL',"
        " 'https://reliefweb.int/taxonomy/term/52091', 'https://reliefweb.int/disaster/tc-2024-000127-chn',"
        " '2024-08-20T09:12:33+00:00', '2024-07-24T00:00:00+00:00', '2024-07-24T00:00:00+00:00'),"
        " ('5457', 'World: Avian Flu - 2003', NULL, 'past', NULL,"
        " 'https://api.reliefweb.int/v2/countries/254', '254', 'World', 'World', 'wld', NULL, NULL,"
        " '4642', 'Epidemic', 'EP', 'https://api.reliefweb.int/v2/countries/254', '254', 'World', 'World', 'wld',"
        " NULL, NULL, '4642', 'Epidemic', 'EP', 'https://reliefweb.int/taxonomy/term/5457',"
        " 'https://reliefweb.int/disaster/ep-2003-000001-wld',"
        " '2010-01-01T00:00:00+00:00', '2003-12-01T00:00:00+00:00', '2003-12-01T00:00:00+00:00')"
    )
    con = duckdb.connect()
    local_sql = _local_sql(path, values)
    rows = con.execute(
        "SELECT id, glide, primary_country_iso3, primary_country_id, primary_country_lat, primary_type_code,"
        " primary_type_id, country_iso3, type_code, date_event, date_changed::VARCHAR"
        f" FROM ({local_sql}) ORDER BY id"
    ).fetchall()
    assert rows == [
        (5457, None, "wld", 254, None, "EP", 4642, "wld", "EP", datetime.datetime(2003, 12, 1), "2010-01-01 00:00:00"),
        (52091, "TC-2024-000127-CHN", "chn", 58, 36.54, "TC", 4618, "chn, phl", "TC, FL",
         datetime.datetime(2024, 7, 24), "2024-08-20 09:12:33"),
    ]
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE ({local_sql})").fetchall()}
    assert list(types) == FACADE_COLUMNS
    assert types["id"] == "BIGINT"
    assert types["primary_country_id"] == types["primary_type_id"] == "INTEGER"
    assert types["primary_country_lat"] == types["primary_country_lon"] == "DOUBLE"
    for column in ("date_event", "date_created", "date_changed"):
        assert types[column] == "TIMESTAMP"
    # The multi-valued list columns stay VARCHAR so a comma-separated cell cannot fail a cast.
    for column in ("country_iso3", "country_id", "country_lat", "country_lon", "type_code", "type_id"):
        assert types[column] == "VARCHAR"
    # The documented recipe for "any affected country" works on the facade.
    hits = con.execute(
        f"SELECT count(*) FROM ({local_sql}) WHERE list_contains(string_split(country_iso3, ', '), 'phl')"
    ).fetchall()
    assert hits == [(1,)]


def test_reliefweb_disasters_table_has_matching_validation_pair() -> None:
    table = _table()
    ref = f"{NAMESPACE}.disasters"
    assert table["ref"] == ref
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 3000
    assert list(table["columns_hint"]) == FACADE_COLUMNS
    assert all(isinstance(value, str) and len(value) > 10 for value in table["columns_hint"].values())
    for key in ("ask_for", "warnings"):
        assert all(isinstance(item, str) and len(item) > 10 for item in table[key]), key

    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["event_date DESC", "id"]
    assert validation["limit"] == 10

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{URL}', header = true, all_varchar = true)" in direct_sql
    assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
    assert f"FROM {ref}\n" in odd_sql
    assert "read_csv" not in odd_sql
    # Direct side applies the same casts the facade applies; both filter the same window.
    assert 'CAST(id AS BIGINT) AS id' in direct_sql
    assert 'CAST(CAST("date-event" AS TIMESTAMP) AS DATE) AS event_date' in direct_sql
    assert "CAST(date_event AS DATE) AS event_date" in odd_sql
    assert "\"primary_country-iso3\" = 'phl'" in direct_sql
    assert "primary_country_iso3 = 'phl'" in odd_sql
    for sql in (direct_sql, odd_sql):
        assert "TIMESTAMP '2024-01-01 00:00:00'" in sql
        assert "TIMESTAMP '2025-01-01 00:00:00'" in sql
    tail = lambda sql: sql[sql.index("ORDER BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_reliefweb_disasters_warnings_cover_data_quality_quirks() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "LOWERCASE" in warnings
    assert "list_contains(string_split(country_iso3, ', '), 'phl')" in warnings
    assert "not a complete hazard catalog" in warnings
    assert "glide is NULL" in warnings
    assert "description is long markdown" in warnings
    assert "country centroids" in warnings
    assert "regenerated weekly" in warnings
    assert "short-lived signed S3 URL" in warnings
    assert "api.reliefweb.int" in warnings
    assert "idmc.gidd" in warnings and "noaa.ibtracs" in warnings
    hints = table["columns_hint"]
    assert "LOWERCASE" in hints["primary_country_iso3"]
    assert "comma-separated" in hints["country_iso3"]
    assert "comma-separated" in hints["type_code"]
    assert "GLIDE" in hints["glide"]
    assert "not the event location" in hints["primary_country_lat"]
    ask_for = "\n".join(table["ask_for"])
    assert "primary country only" in ask_for and "any affected country" in ask_for


def test_reliefweb_disasters_is_classified_as_global_conflict_humanitarian() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("conflict-humanitarian", "global")
