from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "epa.sdwa"
NAMESPACE = "odd.epa_sdwa.latest"
ARCHIVE_URL = "https://echo.epa.gov/files/echodownloads/SDWA_latest_downloads.zip"
MEMBERS = {
    "public_water_systems": f"zip://{ARCHIVE_URL}/SDWA_PUB_WATER_SYSTEMS.csv",
    "ref_code_values": f"zip://{ARCHIVE_URL}/SDWA_REF_CODE_VALUES.csv",
}
READER_OPTIONS = '{"header":true,"all_varchar":true}'
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
CONTACT_COLUMNS = ["ADMIN_NAME", "EMAIL_ADDR", "PHONE_NUMBER", "ADDRESS_LINE1"]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_epa_sdwa_declares_zipfs_facades() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://edg.epa.gov/EPA_Data_License.html"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == ARCHIVE_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [t["id"] for t in source["tables"]] == list(MEMBERS)

    for table in source["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        validation = table["validations"][0]
        assert table["ref"] == ref
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert f"read_csv('{MEMBERS[table['id']]}', header = true, all_varchar = true)" in validation["direct_sql"]
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "zip://" not in validation["odd_sql"]


def test_epa_sdwa_public_water_systems_validation_uses_stable_columns() -> None:
    validation = _table("public_water_systems")["validations"][0]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE PWSID = 'NY7003493'" in sql
        # Population served moves every quarter; keep it out of the exact compare.
        assert "POPULATION_SERVED_COUNT" not in sql
        for column in CONTACT_COLUMNS:
            assert column not in sql
    assert validation["order_by"] == ["PWSID"]
    assert validation["limit"] == 1


def test_epa_sdwa_discovery_reads_members_as_varchar() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    with duckdb.connect() as connection:
        rows = connection.execute(discover_sql).fetchall()
    assert rows == [(name, "read_csv_auto", path, None, READER_OPTIONS) for name, path in MEMBERS.items()]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert ";" not in discover_sql.strip().rstrip(";")


def test_epa_sdwa_metadata_carries_reviewer_caveats() -> None:
    systems = _table("public_water_systems")
    for column in [
        "PWSID",
        "PWS_NAME",
        "PWS_TYPE_CODE",
        "PWS_ACTIVITY_CODE",
        "POPULATION_SERVED_COUNT",
        "PRIMARY_SOURCE_CODE",
        "STATE_CODE",
        "SUBMISSIONYEARQUARTER",
    ]:
        assert column in systems["columns_hint"]
    for column in CONTACT_COLUMNS:
        assert column not in systems["columns_hint"]

    warnings = "\n".join(systems["warnings"]).casefold()
    for fragment in ["all_varchar", "try_cast", "pws_activity_code", "email_addr", "violations", "quarterly", "public domain"]:
        assert fragment in warnings

    ref_warnings = "\n".join(_table("ref_code_values")["warnings"]).casefold()
    assert "value_type" in ref_warnings

    for table in _source()["tables"]:
        for column in table["columns_hint"]:
            assert re.fullmatch(r"[A-Z0-9_]+", column)


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live 558 MB SDWA archive through community zipfs",
)
def test_epa_sdwa_live_members_expose_documented_columns() -> None:
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    for table_id, path in MEMBERS.items():
        relation = connection.execute(f"SELECT * FROM read_csv('{path}', header = true, all_varchar = true) LIMIT 0")
        observed = {column[0] for column in relation.description}
        assert set(_table(table_id)["columns_hint"]) <= observed
