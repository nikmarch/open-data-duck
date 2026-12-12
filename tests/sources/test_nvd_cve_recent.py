from __future__ import annotations

import os
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
FEED_URL = "https://nvd.nist.gov/feeds/json/cve/2.0/nvdcve-2.0-recent.json.gz"
SELECTED_COLUMNS = [
    "cve_id",
    "published",
    "last_modified",
    "vuln_status",
    "source_identifier",
    "cvss_v31_base_score",
    "cvss_v31_base_severity",
    "description_en",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "nvd.cve-recent")


def test_nvd_cve_recent_declares_bounded_flattened_feed_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://nvd.nist.gov/developers/terms-of-use"
    assert "not endorsed or certified by the NVD" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-nvd-recent-feed", "url": FEED_URL}
    assert source["discovery"]["namespace"] == "odd.nvd.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json_auto(''{FEED_URL}'', maximum_object_size = 1073741824)" in source["discovery"]["discover_sql"]
    assert "unnest(vulnerabilities)" in source["discovery"]["discover_sql"]
    assert "lambda d: d.lang = ''en''" in source["discovery"]["discover_sql"]
    assert ";" not in source["discovery"]["discover_sql"].rstrip().rstrip(";")

    assert table["id"] == "cve_recent"
    assert table["ref"] == "odd.nvd.latest.cve_recent"
    assert any("published or last_modified" in item for item in table["ask_for"])
    assert any("CVSS" in item for item in table["ask_for"])
    assert any("maximum_object_size" in item for item in table["warnings"])
    assert any("rolls daily" in item for item in table["warnings"])
    assert any("8,516 CVE records" in item for item in table["warnings"])
    assert table["columns_hint"]["cve_id"].startswith("CVE identifier")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["cve_id"]
    assert validation["limit"] == 5
    assert f"read_json_auto('{FEED_URL}', maximum_object_size = 1073741824)" in validation["direct_sql"]
    assert "FROM odd.nvd.latest.cve_recent" in validation["odd_sql"]
    assert ", ".join(SELECTED_COLUMNS) in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY cve_id" in sql
        assert "LIMIT 5" in sql

    for fragment in [
        "national vulnerability database",
        "nist",
        "public domain",
        "cvssmetricv31",
        "recent feed rolls daily",
        "cisa kev",
    ]:
        assert fragment in metadata


def test_nvd_cve_recent_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS


def test_nvd_cve_recent_direct_sql_selects_facade_columns() -> None:
    source = _load_source()
    direct_sql = source["tables"][0]["validations"][0]["direct_sql"]
    for column in SELECTED_COLUMNS:
        assert f" AS {column}" in direct_sql


def _discover_path() -> str:
    source = _load_source()
    connection = duckdb.connect(":memory:")
    try:
        rows = connection.execute(source["discovery"]["discover_sql"]).fetchall()
    finally:
        connection.close()
    assert len(rows) == 1
    name, reader, path = rows[0]
    assert (name, reader) == ("cve_recent", "sql")
    return path


def test_nvd_cve_recent_discover_sql_returns_single_statement_facade_sql() -> None:
    path = _discover_path()
    assert ";" not in path
    assert path.lstrip().upper().startswith("WITH RAW AS")
    assert f"read_json_auto('{FEED_URL}', maximum_object_size = 1073741824)" in path
    assert "lambda d: d.lang = 'en'" in path
    for column in SELECTED_COLUMNS:
        assert f" AS {column}" in path


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to bind the NVD recent feed facade SQL over httpfs",
)
def test_nvd_cve_recent_facade_sql_binds_over_httpfs() -> None:
    path = _discover_path()
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("INSTALL httpfs; LOAD httpfs;")
        cursor = connection.execute(f"EXPLAIN {path}")
        assert cursor.fetchall()
        columns = [column[0] for column in connection.execute(f"SELECT * FROM ({path}) LIMIT 0").description]
    finally:
        connection.close()
    assert columns == SELECTED_COLUMNS
