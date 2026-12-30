from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "defra.farming.agricultural-price-index"
NAMESPACE = "odd.defra.latest"
TABLE_ID = "agricultural_price_index"
REF = f"{NAMESPACE}.{TABLE_ID}"
CONTENT_API = "https://www.gov.uk/api/content/government/statistics/agricultural-price-indices"
MEDIA_BASE = "https://assets.publishing.service.gov.uk/media/"
LATEST_RELEASE = "6b1fcf2678006c37f8f0c8df/API_20261217"
CSV_HREF_PATTERN = "'media/[0-9a-f]+/API_[0-9]{8}\\.csv'"
COLUMNS = ["type", "category", "date", "price_index"]
# Mirrors the native ValidateSourceControlledSql token blocklist for source-controlled SQL.
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _assert_source_controlled_sql(sql: str) -> None:
    stripped = sql.strip().rstrip(";")
    assert ";" not in stripped
    tokens = set(re.findall(r"[A-Za-z0-9_]+", stripped.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_defra_api_is_an_ogl_keyless_monthly_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Defra" in source["authority"]
    assert "Agricultural Price Index" in source["authority"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Crown copyright" in source["attribution"]
    assert "price_index" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert "http" not in source
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]


def test_defra_api_latest_is_resolved_from_the_govuk_content_api_by_date_stamp() -> None:
    """The CSV moves to a new random media id every month, so `latest` is the
    API_<yyyymmdd>.csv attachment with the largest date stamp on the GOV.UK Content API
    page, and the release is the media path without the .csv extension."""
    release = _source()["release"]
    latest = release["latest"]

    assert latest["method"] == "html-listing"
    assert latest["url"] == CONTENT_API
    assert f"FROM read_text('{CONTENT_API}')" in latest["resolve_sql"]
    assert f"regexp_extract_all(content, {CSV_HREF_PATTERN})" in latest["resolve_sql"]
    # arg_max by the yyyymmdd stamp, not max() over the random hex media id.
    assert "arg_max(regexp_extract(m, 'media/([0-9a-f]+/API_[0-9]{8})\\.csv', 1), regexp_extract(m, 'API_([0-9]{8})\\.csv', 1)) AS release" in latest["resolve_sql"]
    _assert_source_controlled_sql(latest["resolve_sql"])

    assert release["pinned"] == {"duckdb_setting": "defra_api_release", "example": LATEST_RELEASE}
    assert isinstance(release["pinned"]["example"], str)


def test_defra_api_resolve_sql_picks_the_newest_stamp_over_the_largest_media_id() -> None:
    """Offline proof of the arg_max shape: a newer file with a lexically smaller media id must win."""
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    fake_content = (
        '{"details":{"attachments":['
        f'{{"url":"{MEDIA_BASE}ffffffffffffffffffffffff/API_20261126.csv"}},'
        f'{{"url":"{MEDIA_BASE}6b1fcf15b13e8be19e32d149/API-monthlydataset_20261217.ods"}},'
        f'{{"url":"{MEDIA_BASE}6b1fcf2678006c37f8f0c8df/API_20261217.csv"}}'
        "]}}"
    )
    offline_sql = resolve_sql.replace(
        f"FROM read_text('{CONTENT_API}')",
        "FROM (SELECT $content AS content)",
    )
    [(release,)] = duckdb.connect().execute(offline_sql, {"content": fake_content}).fetchall()
    assert release == LATEST_RELEASE


def test_defra_api_discovery_renames_index_through_the_sql_reader() -> None:
    discovery = _source()["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    assert discover_sql.count("'sql' AS reader") == 1
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")
    assert "http://" not in discover_sql
    _assert_source_controlled_sql(discover_sql)

    assert f"SELECT '{TABLE_ID}' AS name" in discover_sql
    assert f"read_csv(''{MEDIA_BASE}{{release}}.csv'', header = true)" in discover_sql
    assert "SELECT type, category, date, index AS price_index" in discover_sql

    # The nested path is itself SQL: it must parse once the release is substituted.
    [(name, reader, path, _layer, _options)] = duckdb.connect().execute(
        discover_sql.replace("{release}", LATEST_RELEASE)
    ).fetchall()
    assert (name, reader) == (TABLE_ID, "sql")
    assert path.startswith("SELECT type, category, date, index AS price_index")
    assert f"read_csv('{MEDIA_BASE}{LATEST_RELEASE}.csv', header = true)" in path


def test_defra_api_columns_hint_match_facade_columns() -> None:
    table = _table()

    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS
    assert table["columns_hint"]["type"].startswith("VARCHAR ")
    assert "'output'" in table["columns_hint"]["type"] and "'input'" in table["columns_hint"]["type"]
    assert table["columns_hint"]["category"].startswith("VARCHAR ")
    assert "hierarchical" in table["columns_hint"]["category"]
    assert table["columns_hint"]["date"].startswith("DATE ")
    assert "2014-01-01" in table["columns_hint"]["date"]
    assert table["columns_hint"]["price_index"].startswith("DOUBLE ")
    assert "2020" in table["columns_hint"]["price_index"]
    assert "reserved word" in table["columns_hint"]["price_index"]
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert "57 categories" in table["description"] and "49 categories" in table["description"]


def test_defra_api_validation_pair_resolves_the_same_latest_url_as_discovery() -> None:
    table = _table()
    [validation] = table["validations"]

    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert "source_release" not in validation
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["category", "date"]
    assert validation["limit"] == 10

    direct_sql = validation["direct_sql"]
    assert "INSTALL httpfs;\nLOAD httpfs;" in direct_sql
    assert f"FROM read_text('{CONTENT_API}')" in direct_sql
    assert f"regexp_extract_all(content, {CSV_HREF_PATTERN})" in direct_sql
    assert "arg_max(m, regexp_extract(m, 'API_([0-9]{8})\\.csv', 1))" in direct_sql
    assert "read_csv(getvariable('defra_api_csv_url'), header = true)" in direct_sql
    assert "round(index, 2) AS price_index" in direct_sql

    odd_sql = validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in odd_sql
    assert f"FROM {REF}" in odd_sql
    assert "read_csv" not in odd_sql and "read_text" not in odd_sql
    assert "round(price_index, 2) AS price_index" in odd_sql

    where = "WHERE category IN ('wheat', 'milk', 'compound_fertilisers')\n  AND date BETWEEN DATE '2026-07-01' AND DATE '2026-09-01'"
    for sql in (direct_sql, odd_sql):
        assert where in sql
        assert "ORDER BY category, date" in sql
        assert "LIMIT 10" in sql


def test_defra_api_warns_about_index_levels_hierarchy_revisions_and_release_pinning() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])

    assert "2020 = 100" in warnings and "not prices in pounds" in warnings
    assert "hierarchical" in warnings and "never sum across categories" in warnings
    assert "provisional" in warnings and "revised" in warnings
    assert "301" in warnings
    assert CONTENT_API in warnings
    assert f"SET VARIABLE defra_api_release = '{LATEST_RELEASE}'" in warnings
    assert f'odd.defra."{LATEST_RELEASE}".agricultural_price_index' in warnings
    assert "beans_green" in warnings and "strawberries" in warnings
    assert "before January 2014" in warnings and "not exposed" in warnings
    assert "ec_agridata.cereal_prices" in warnings and "usda.nass.quickstats" in warnings
    assert "Smoke sample on 2026-12-22" in warnings and "16,132 rows" in warnings
    assert any("pin" in item for item in table["ask_for"])
    assert any("output" in item and "input" in item for item in table["ask_for"])


def test_defra_api_namespace_and_validation_ids_are_unique() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespace_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == NAMESPACE
        for table in source["tables"]
        if table.get("ref")
    ]
    assert namespace_refs.count(REF) == 1

    validation_ids = [
        validation["id"]
        for source in registry["sources"]
        if source["id"] == SOURCE_ID
        for table in source["tables"]
        for validation in table.get("validations", [])
    ]
    assert validation_ids == [REF]
