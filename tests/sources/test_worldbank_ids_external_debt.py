from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "worldbank.ids.external-debt"
ARCHIVE_URL = "https://datacatalogfiles.worldbank.org/ddh-published/0038015/DR0096042/IDS_CSV_long.zip"
MEMBER_PATH = f"zip://{ARCHIVE_URL}/IDS_CSV_long.csv"
TABLE_REF = "odd.worldbank_ids.latest.external_debt"
# Mirrors the native ValidateSourceControlledSql blocklist (alphanumeric tokenizer).
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_worldbank_ids_declares_zipfs_external_debt_facade() -> None:
    source = _source()
    [table] = source["tables"]
    [validation] = table["validations"]

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://datacatalog.worldbank.org/public-licenses?fragment=cc"
    assert "CC BY 4.0" in source["attribution"]
    assert "endorsement" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == ARCHIVE_URL
    assert source["discovery"]["namespace"] == "odd.worldbank_ids.latest"

    assert table["id"] == "external_debt"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Year"]
    assert validation["limit"] == 5
    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert f"read_csv('{MEMBER_PATH}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "zip://" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "trim(CountryCode) = 'KEN'" in sql

    for column in ["CountryCode", "Year", "DT_DOD_DECT_CD", "DT_TDS_DECT_CD", "DT_INT_DECT_CD"]:
        assert column in table["columns_hint"]

    warnings = "\n".join(table["warnings"]).casefold()
    for fragment in ["right-padded", "trim(countrycode)", "582 columns", "projected", "zipfs", "counterpart"]:
        assert fragment in warnings


def test_worldbank_ids_discover_sql_passes_native_sandbox() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[a-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert rows == [("external_debt", "read_csv", MEMBER_PATH, None, '{"header":true}')]


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live World Bank IDS archive through community zipfs",
)
def test_worldbank_ids_live_file_exposes_documented_columns() -> None:
    table = _source()["tables"][0]
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    relation = connection.execute(f"SELECT * FROM read_csv('{MEMBER_PATH}', header = true) LIMIT 0")
    observed = {column[0] for column in relation.description}
    assert set(table["columns_hint"]) <= observed
