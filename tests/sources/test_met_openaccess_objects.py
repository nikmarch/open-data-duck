from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "met.openaccess.objects"
NAMESPACE = "odd.met_openaccess.latest"
CSV_URL = "https://media.githubusercontent.com/media/metmuseum/openaccess/master/MetObjects.csv"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_met_openaccess_is_a_cc0_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/legalcode"
    assert "Metropolitan Museum of Art" in source["authority"]
    assert "MetObjects.csv" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["objects"]


def test_met_openaccess_reads_lfs_media_host_not_pointer() -> None:
    source = _source()
    serialized = str(source)

    # raw.githubusercontent.com serves only the Git LFS pointer file.
    assert "raw.githubusercontent.com" not in serialized
    assert CSV_URL in source["discovery"]["discover_sql"]


def test_met_openaccess_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.objects"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Object ID"]
    assert validation["limit"] == 5
    assert f"read_csv('{CSV_URL}', header = true, sample_size = 20000" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "\"Department\" = 'Egyptian Art'" in sql
        assert "BETWEEN -1400 AND -1350" in sql
        assert 'ORDER BY "Object ID"' in sql
        assert "LIMIT 5" in sql


def test_met_openaccess_discovery_pins_constituent_id_to_varchar() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'sql' AS reader" in discover_sql
    assert "types = {''Constituent ID'': ''VARCHAR''}" in discover_sql
    assert discover_sql.count(";") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_met_openaccess_table_hints_and_warnings() -> None:
    table = _source()["tables"][0]

    for column in ["Object ID", "Object Number", "Department", "Constituent ID", "Object Begin Date", "Is Public Domain"]:
        assert column in table["columns_hint"]
    warnings = "\n".join(table["warnings"]).casefold()
    assert "341 mb" in warnings
    assert "double-quoted" in warnings
    assert "503,588" in warnings
