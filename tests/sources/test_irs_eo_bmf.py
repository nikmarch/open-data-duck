from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "irs.eo-bmf"
TABLE_REF = "odd.irs_eo_bmf.latest.exempt_organizations_region1"
EO1_URL = "https://www.irs.gov/pub/irs-soi/eo1.csv"

# Header row of eo1.csv as published by the IRS (28 columns).
EO_BMF_COLUMNS = [
    "EIN",
    "NAME",
    "ICO",
    "STREET",
    "CITY",
    "STATE",
    "ZIP",
    "GROUP",
    "SUBSECTION",
    "AFFILIATION",
    "CLASSIFICATION",
    "RULING",
    "DEDUCTIBILITY",
    "FOUNDATION",
    "ACTIVITY",
    "ORGANIZATION",
    "STATUS",
    "TAX_PERIOD",
    "ASSET_CD",
    "INCOME_CD",
    "FILING_REQ_CD",
    "PF_FILING_REQ_CD",
    "ACCT_PD",
    "ASSET_AMT",
    "INCOME_AMT",
    "REVENUE_AMT",
    "NTEE_CD",
    "SORT_NAME",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_irs_eo_bmf_declares_fixed_region1_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == EO1_URL
    assert "pinned" not in source["release"], "monthly extract has no stable version id to pin"
    assert source["discovery"]["namespace"] == "odd.irs_eo_bmf.latest"

    assert table["id"] == "exempt_organizations_region1"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert "source_release" not in validation
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["ein"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{EO1_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "EIN AS ein" in sql
        assert "ORDER BY ein" in sql
        assert "LIMIT 5" in sql


def test_irs_eo_bmf_discovery_reads_all_varchar_header_csv() -> None:
    """EIN keeps leading zeros and the amount columns are nullable numeric
    strings, so the facade must bind the same `header` / `all_varchar` reader
    options as the direct control SQL."""
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'exempt_organizations_region1' AS name" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{EO1_URL}' AS path" in discover_sql

    sql_literal = "'{\"header\":true,\"all_varchar\":true}' AS reader_options"
    assert sql_literal in discover_sql
    assert json.loads('{"header":true,"all_varchar":true}') == {"header": True, "all_varchar": True}


def test_irs_eo_bmf_columns_hint_matches_published_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real EO BMF header token."""
    source = _source()
    table = source["tables"][0]
    hints = table["columns_hint"]

    assert set(hints) == set(EO_BMF_COLUMNS)
    assert all(column == column.upper() for column in hints)

    warnings = "\n".join(table["warnings"]).casefold()
    assert "eo1.csv" in warnings
    assert "all_varchar" in warnings
    assert "leading zeros" in warnings
    assert "monthly" in warnings
    assert "public domain" in warnings
    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "subsection" in ask_for
    assert "ntee" in ask_for


def test_irs_eo_bmf_validation_pair_downloads_whole_files_without_a_user_set() -> None:
    """www.irs.gov answers range requests with the full file, so httpfs needs force_download.
    The direct control sets it; the facade gets it from discovery.force_download (#1434)."""
    assert _source()["discovery"]["force_download"] is True
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]
    assert "force_download" not in "\n".join(table["warnings"])
