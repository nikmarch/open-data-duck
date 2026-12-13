from __future__ import annotations

import json
import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nih.exporter.projects"
NAMESPACE = "odd.nih_exporter.x2024"
TABLE_REF = f"{NAMESPACE}.projects"
ZIP_PATH = "zip://https://reporter.nih.gov/exporter/projects/download/2024?format=.zip/RePORTER_PRJ_C_FY2024.csv"
# Mirrors ValidateSourceControlledSql in src/open_data_duck_extension.cpp, which
# tokenizes discover_sql without respecting string literals.
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update",
    "delete", "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum",
    "checkpoint", "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_nih_exporter_projects_is_a_pinned_fy2024_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == "https://reporter.nih.gov/exporter/projects/download/2024"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["projects"]
    assert "do not imply NIH endorsement" in source["attribution"]


def test_nih_exporter_projects_validation_pair_matches_issue() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["awards DESC", "ADMINISTERING_IC"]
    assert validation["limit"] == 5
    assert f"read_csv('{ZIP_PATH}', header = true, all_varchar = true)" in validation["direct_sql"]
    # The gate only auto-installs declared requirements (zipfs), so the control
    # query must install httpfs itself before loading it on a fresh runner.
    assert "INSTALL httpfs;\nLOAD httpfs;" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "reporter.nih.gov" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE ORG_STATE = 'AK'" in validation[sql_field]
        assert "SUM(TRY_CAST(TOTAL_COST AS BIGINT)) AS total_cost" in validation[sql_field]
        assert "ORDER BY awards DESC, ADMINISTERING_IC" in validation[sql_field]


def test_nih_exporter_projects_discovery_pins_zip_member_and_reader_options() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'projects' AS name" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{ZIP_PATH}' AS path" in discover_sql
    assert "docservice" not in discover_sql
    assert set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())).isdisjoint(NATIVE_BLOCKED_TOKENS)

    options_match = re.search(r"'(\{.*\})' AS reader_options", discover_sql)
    assert options_match is not None
    assert json.loads(options_match.group(1)) == {"header": True, "all_varchar": True}


def test_nih_exporter_projects_hints_and_warnings_cover_known_traps() -> None:
    [table] = _source()["tables"]

    for column in ["APPLICATION_ID", "CORE_PROJECT_NUM", "ADMINISTERING_IC", "ORG_STATE", "PI_NAMEs", "SUBPROJECT_ID", "TOTAL_COST", "TOTAL_COST_SUB_PROJECT"]:
        assert column in table["columns_hint"]

    warnings = "\n".join(table["warnings"]).casefold()
    for fragment in ["?format=.zip", "tokenized", "all_varchar", "subproject_id is null", "opportunity number", "83,314"]:
        assert fragment in warnings


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live NIH ExPORTER FY2024 ZIP",
)
def test_nih_exporter_projects_live_zip_has_hinted_columns() -> None:
    [table] = _source()["tables"]
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    relation = connection.execute(f"SELECT * FROM read_csv('{ZIP_PATH}', header = true, all_varchar = true) LIMIT 0")
    columns = [column[0] for column in relation.description]

    assert "OPPORTUNITY NUMBER" in columns
    assert set(table["columns_hint"]) <= set(columns)
