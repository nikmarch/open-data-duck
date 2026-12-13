from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "usda.nass.quickstats"
NAMESPACE = "odd.nass_quickstats.latest"
SECTORS = ["animals_products", "crops", "demographics", "economics", "environmental"]
DATASETS_BASE = "https://www.nass.usda.gov/sites/default/files/datasets/"
QUICKSTATS_COLUMNS = {
    "SOURCE_DESC", "SECTOR_DESC", "GROUP_DESC", "COMMODITY_DESC", "CLASS_DESC", "PRODN_PRACTICE_DESC",
    "UTIL_PRACTICE_DESC", "STATISTICCAT_DESC", "UNIT_DESC", "SHORT_DESC", "DOMAIN_DESC", "DOMAINCAT_DESC",
    "AGG_LEVEL_DESC", "STATE_ANSI", "STATE_FIPS_CODE", "STATE_ALPHA", "STATE_NAME", "ASD_CODE", "ASD_DESC",
    "COUNTY_ANSI", "COUNTY_CODE", "COUNTY_NAME", "REGION_DESC", "ZIP_5", "WATERSHED_CODE", "WATERSHED_DESC",
    "CONGR_DISTRICT_CODE", "COUNTRY_CODE", "COUNTRY_NAME", "LOCATION_DESC", "YEAR", "FREQ_DESC", "BEGIN_CODE",
    "END_CODE", "REFERENCE_PERIOD_DESC", "WEEK_ENDING", "LOAD_TIME", "VALUE", "CV_%",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_nass_quickstats_declares_five_sector_tables_with_validations() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["pinned"] == {"duckdb_setting": "nass_quickstats_release", "example": "20261212"}
    assert sorted(table["id"] for table in source["tables"]) == SECTORS

    for table in source["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        assert table["ref"] == ref
        assert set(table["columns_hint"]) <= QUICKSTATS_COLUMNS
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert f"FROM {ref}" in validation["odd_sql"]
        assert f"qs.{table['id']}_' || getvariable('nass_quickstats_build')" in validation["direct_sql"]
        assert "encoding = 'latin-1'" in validation["direct_sql"]
        assert "all_varchar = true" in validation["direct_sql"]


def test_nass_quickstats_warnings_cover_size_value_codes_and_rolling_builds() -> None:
    tables = {table["id"]: table for table in _source()["tables"]}
    crops_warnings = "\n".join(tables["crops"]["warnings"])
    assert "1.1 GB" in crops_warnings
    assert "(D)" in crops_warnings
    assert "TRY_CAST" in crops_warnings
    assert "latin-1" in crops_warnings
    assert "API needs a key" in crops_warnings
    for table in tables.values():
        assert any("deleted" in warning or "deletes" in warning for warning in table["warnings"])


def test_nass_quickstats_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    source = _source()
    for sql in [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]]:
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
        assert ";" not in sql


def test_nass_quickstats_discovery_emits_one_tsv_gz_per_sector() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"].replace("{release}", "20261212")

    with duckdb.connect() as connection:
        rows = connection.execute(discover_sql).fetchall()

    assert [row[0] for row in rows] == SECTORS
    for name, reader, path, layer, reader_options in rows:
        assert reader == "read_csv"
        assert path == f"{DATASETS_BASE}qs.{name}_20261212.txt.gz"
        assert layer is None
        assert json.loads(reader_options) == {
            "delim": "\t",
            "header": True,
            "all_varchar": True,
            "encoding": "latin-1",
        }


def test_nass_quickstats_resolver_picks_newest_complete_build() -> None:
    """The resolver must only pick a build date for which all five sector files are listed."""
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    listing = " ".join(
        [f"qs.{sector}_20261211.txt.gz" for sector in SECTORS]
        + [f"qs.{sector}_20261212.txt.gz" for sector in SECTORS[:3]]
    )
    offline_sql = resolve_sql.replace(
        "read_text('https://www.nass.usda.gov/datasets')",
        f"(SELECT '{listing}' AS content)",
    )
    assert offline_sql != resolve_sql

    with duckdb.connect() as connection:
        assert connection.execute(offline_sql).fetchone() == ("20261211",)
