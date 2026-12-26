from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dbt.uk-tariff"
NAMESPACE = "odd.dbt.latest"
VERSIONS_URL = "https://data.api.trade.gov.uk/v1/datasets/uk-tariff-2021-01-01/versions"
PINNED = "v4.0.1695"
UPSTREAM_TABLES = {
    "measures_on_declarable_commodities": "measures-on-declarable-commodities",
    "commodities_report": "commodities-report",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", PINNED)
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _parquet_url(table_id: str) -> str:
    return f"{VERSIONS_URL}/{PINNED}/tables/{UPSTREAM_TABLES[table_id]}/data?format=parquet"


def test_uk_tariff_is_an_ogl_keyless_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["pinned"] == {"duckdb_setting": "dbt_uk_tariff_version", "example": PINNED}


def test_uk_tariff_source_controlled_sql_is_safe() -> None:
    source = _source()
    for sql in (source["release"]["latest"]["resolve_sql"], source["discovery"]["discover_sql"]):
        assert not _tokens(sql) & BLOCKED_TOKENS
        assert sql.count(";") == 1

    paths = _paths()
    assert list(paths) == list(UPSTREAM_TABLES)
    for table_id, path in paths.items():
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert f"read_parquet('{_parquet_url(table_id)}')" in path


def test_uk_tariff_resolves_the_newest_version_by_number(tmp_path: Path) -> None:
    listing = tmp_path / "versions.json"
    ids = ["v4.0.999", "v4.0.1695", "v3.0.2000", "v4.0.1694"]
    listing.write_text(json.dumps({"versions": [{"id": version} for version in ids]}))
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    assert f"{VERSIONS_URL}?format=json" in resolve_sql

    local_sql = resolve_sql.replace(f"{VERSIONS_URL}?format=json", listing.as_posix())
    assert duckdb.connect().execute(local_sql).fetchall() == [("v4.0.1695",)]


@pytest.mark.parametrize("end_date", ["'2029-07-31'", "NULL"])
def test_uk_tariff_facades_type_dates_and_all_null_columns(tmp_path: Path, end_date: str) -> None:
    # Upstream writes dates as text, and a column with no values as Parquet NULL type.
    values = {
        "commodity__indent": "'2'",
        "measure__effective_start_date": "'2021-01-01'",
        "measure__effective_end_date": end_date,
        "measure__reduction_indicator": "NULL",
        "commodity__validity_start": "'1972-01-01'",
        "commodity__validity_end": end_date,
        "parent__sid": "31704.0::DOUBLE",
    }
    expected = {
        "commodity__indent": "INTEGER",
        "measure__effective_start_date": "DATE",
        "measure__effective_end_date": "DATE",
        "measure__reduction_indicator": "VARCHAR",
        "commodity__validity_start": "DATE",
        "commodity__validity_end": "DATE",
        "parent__sid": "BIGINT",
    }
    con = duckdb.connect()
    for table_id, path in _paths().items():
        columns = list(_tables()[table_id]["columns_hint"])
        sample = tmp_path / f"{table_id}.parquet"
        select = ", ".join(f"{values.get(column, repr('x'))} AS {column}" for column in columns)
        con.execute(f"COPY (SELECT {select}) TO '{sample.as_posix()}' (FORMAT parquet)")

        local_sql = path.replace(_parquet_url(table_id), sample.as_posix())
        described = {row[0]: row[1] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()}
        assert list(described) == columns
        for column, column_type in expected.items():
            assert described.get(column, column_type) == column_type
        assert len(con.execute(local_sql).fetchall()) == 1


def test_uk_tariff_validations_pin_the_same_version() -> None:
    for table_id, table in _tables().items():
        (validation,) = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["source_release"] == PINNED
        assert validation["compare"] == "exact"
        assert _parquet_url(table_id) in validation["direct_sql"]
        assert f"SET VARIABLE dbt_uk_tariff_version = '{PINNED}'" in validation["odd_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
