from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hmlr.ukhpi"
REF = "odd.hmlr_ukhpi.latest.full_file"
FILE_TEMPLATE = (
    "https://publicdata.landregistry.gov.uk/market-trend-data/house-price-index-data/UK-HPI-full-file-{release}.csv"
)
COLLECTION_URL = "https://www.gov.uk/government/collections/uk-house-price-index-reports"
SELECTED = 'SELECT "Date", RegionName, AreaCode, AveragePrice, "Index", "12m%Change", DetachedPrice, FlatPrice'
FILTER = "WHERE AreaCode = 'E09000033' AND \"Date\" BETWEEN DATE '2026-08-01' AND DATE '2026-10-01'"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_hmlr_ukhpi_declares_monthly_full_file_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "open-government-licence/version/3" in source["license_url"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Crown copyright" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.hmlr_ukhpi.latest"
    assert [t["id"] for t in source["tables"]] == ["full_file"]
    assert table["ref"] == REF
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2026-10"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Date"]
    assert validation["limit"] == 3
    assert f"read_csv('{FILE_TEMPLATE.format(release='2026-10')}', header = true)" in validation["direct_sql"]
    assert f"FROM {REF}" in validation["odd_sql"]
    assert "read_csv(" not in validation["odd_sql"]
    assert "SET VARIABLE hmlr_ukhpi_release = '2026-10';" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED in sql
        assert FILTER in sql
        assert 'ORDER BY "Date" DESC' in sql
        assert "LIMIT 3" in sql


def test_hmlr_ukhpi_release_resolves_from_gov_uk_collection() -> None:
    release = _source()["release"]
    assert release["latest"]["url"] == COLLECTION_URL
    assert f"read_text('{COLLECTION_URL}')" in release["latest"]["resolve_sql"]
    assert release["pinned"] == {"duckdb_setting": "hmlr_ukhpi_release", "example": "2026-10"}


def test_hmlr_ukhpi_resolver_turns_download_page_slugs_into_yyyy_mm() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"].rstrip().rstrip(";")
    html = (
        '<a href="/government/statistical-data-sets/uk-house-price-index-data-downloads-september-2026">'
        '<a href="/government/statistical-data-sets/uk-house-price-index-data-downloads-october-2026">'
        '<a href="/government/statistical-data-sets/uk-house-price-index-data-downloads-december-2025">'
    )
    offline_sql = resolve_sql.replace(f"read_text('{COLLECTION_URL}')", "(SELECT ? AS content)")
    assert offline_sql != resolve_sql
    assert duckdb.connect().execute(offline_sql, [html]).fetchall() == [("2026-10",)]


def test_hmlr_ukhpi_discovery_reads_release_templated_csv() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().rstrip(";")
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert rows == [("full_file", "read_csv", FILE_TEMPLATE, None, '{"header":true}')]
    assert json.loads(rows[0][4]) == {"header": True}


def test_hmlr_ukhpi_metadata_covers_caveats() -> None:
    table = _source()["tables"][0]
    warnings = "\n".join(table["warnings"])
    hints = table["columns_hint"]
    for column in ("Date", "AreaCode", "AveragePrice", "Index", "IndexSA", "1m%Change", "12m%Change", "SalesVolume"):
        assert column in hints
    assert "TRY_CAST(IndexSA AS DOUBLE)" in hints["IndexSA"]
    for fragment in ("Areas overlap", "double-quote", "1968-04", "Revisions-", "January 2023 = 100", "hmlr_ukhpi_release"):
        assert fragment in warnings
    for item in table["warnings"] + table["ask_for"]:
        assert isinstance(item, str)
