from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "wikimedia.clickstream"
TABLE_REF = "odd.wikimedia.latest.clickstream"
SAMPLE_DUMP = "ptwiki-2026-10"
SAMPLE_URL = "https://dumps.wikimedia.org/other/clickstream/2026-10/clickstream-ptwiki-2026-10.tsv.gz"
COLUMNS = {"prev": "VARCHAR", "curr": "VARCHAR", "type": "VARCHAR", "n": "BIGINT"}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_row(release: str) -> tuple:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.sql(discover_sql).fetchall()
    assert len(rows) == 1
    return rows[0]


def test_wikimedia_clickstream_declares_fixed_monthly_tsv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://dumps.wikimedia.org/other/clickstream/readme.html"
    assert "CC0" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-monthly-wiki-sample"
    assert source["release"]["latest"]["resolve_sql"] == f"SELECT '{SAMPLE_DUMP}' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "wikimedia_clickstream_dump", "example": "enwiki-2026-10"}
    # Shares the odd.wikimedia.latest namespace with wikimedia.pageviews.
    assert source["discovery"]["namespace"] == "odd.wikimedia.latest"

    assert table["id"] == "clickstream"
    assert table["ref"] == TABLE_REF
    assert set(table["columns_hint"]) == set(COLUMNS)
    assert any("wiki code" in item for item in table["ask_for"])
    assert any("month as YYYY-MM" in item for item in table["ask_for"])
    assert any("wikimedia_clickstream_dump" in warning for warning in table["warnings"])
    assert any("429" in warning for warning in table["warnings"])
    assert any("1,237,992 rows" in warning for warning in table["warnings"])

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == SAMPLE_DUMP
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["n", "prev", "curr"]
    assert validation["limit"] == 5
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "quote = ''" in validation["direct_sql"]
    assert "header = false" in validation["direct_sql"]
    assert f"SET VARIABLE wikimedia_clickstream_dump = '{SAMPLE_DUMP}';" in validation["odd_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT prev, curr, type, n" in sql
        assert "ORDER BY n DESC, prev, curr" in sql


def test_wikimedia_clickstream_discovery_builds_dump_url_from_release() -> None:
    """The pinned release is `<wiki>-<YYYY-MM>`; discovery must derive the monthly
    directory from its last seven characters and bind header-less TSV options
    with quoting disabled, matching the direct control SQL."""
    name, reader, path, layer, reader_options = _discovered_row(SAMPLE_DUMP)
    assert name == "clickstream"
    assert reader == "read_csv"
    assert path == SAMPLE_URL
    assert layer is None
    assert json.loads(reader_options) == {
        "delim": "\t",
        "header": False,
        "quote": "",
        "columns": COLUMNS,
    }

    _, _, enwiki_path, _, _ = _discovered_row("enwiki-2026-11")
    assert enwiki_path == "https://dumps.wikimedia.org/other/clickstream/2026-11/clickstream-enwiki-2026-11.tsv.gz"


def test_wikimedia_clickstream_direct_sql_matches_discovery_options() -> None:
    source = _source()
    direct_sql = source["tables"][0]["validations"][0]["direct_sql"]
    assert "delim = '\\t'" in direct_sql
    assert "columns = {'prev': 'VARCHAR', 'curr': 'VARCHAR', 'type': 'VARCHAR', 'n': 'BIGINT'}" in direct_sql
