from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "epa.echo.facilities"
TABLE_REF = "odd.epa_echo.latest.facilities"
ARCHIVE_URL = "https://echo.epa.gov/files/echodownloads/echo_exporter.zip"
MEMBER_PATH = f"zip://{ARCHIVE_URL}/ECHO_EXPORTER.csv"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_epa_echo_declares_zipfs_exporter_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://edg.epa.gov/EPA_Data_License.html"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == ARCHIVE_URL
    assert source["discovery"]["namespace"] == "odd.epa_echo.latest"

    assert [t["id"] for t in source["tables"]] == ["facilities"]
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["REGISTRY_ID"]
    assert validation["limit"] == 1
    assert f"read_csv('{MEMBER_PATH}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "zip://" not in validation["odd_sql"]
    assert "WHERE REGISTRY_ID = '110055421244'" in validation["direct_sql"]
    assert "WHERE REGISTRY_ID = '110055421244'" in validation["odd_sql"]


def test_epa_echo_validation_pair_downloads_whole_files_without_a_user_set() -> None:
    """Ranged zipfs reads of the ~450 MB archive took 27 minutes for one row;
    a full GET download takes about a minute, so both sides opt in and the
    warning tells users to do the same."""
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert _source()["discovery"]["force_download"] is True
    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]
    warnings = "\n".join(table["warnings"])
    assert "force_download" not in warnings
    assert "downloads the whole" in warnings


def test_epa_echo_discovery_reads_member_as_varchar() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    with duckdb.connect() as connection:
        rows = connection.execute(discover_sql).fetchall()
    assert rows == [
        ("facilities", "read_csv_auto", MEMBER_PATH, None, '{"header":true,"all_varchar":true}'),
    ]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert ";" not in discover_sql.strip().rstrip(";")


def test_epa_echo_metadata_carries_reviewer_caveats() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]
    for column in [
        "REGISTRY_ID",
        "FAC_NAME",
        "FAC_STATE",
        "FAC_FIPS_CODE",
        "FAC_LAT",
        "FAC_LONG",
        "FAC_ACTIVE_FLAG",
        "FAC_TOTAL_PENALTIES",
        "FAC_COMPLIANCE_STATUS",
        "AIR_FLAG",
        "NPDES_FLAG",
        "RCRA_FLAG",
        "GHG_CO2_RELEASES",
        "DFR_URL",
    ]:
        assert column in hints
    for column in hints:
        assert re.fullmatch(r"[A-Z0-9_]+", column)

    warnings = "\n".join(table["warnings"]).casefold()
    for fragment in ["all_varchar", "fac_active_flag", "already includes", "weekly", "public domain", "create table"]:
        assert fragment in warnings


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live ~450 MB ECHO Exporter archive through community zipfs",
)
def test_epa_echo_live_member_exposes_documented_columns() -> None:
    table = _source()["tables"][0]
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    connection.execute("SET force_download = true;")
    relation = connection.execute(f"SELECT * FROM read_csv('{MEMBER_PATH}', header = true, all_varchar = true) LIMIT 0")
    observed = {column[0] for column in relation.description}
    assert set(table["columns_hint"]) <= observed
